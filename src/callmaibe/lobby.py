"""Calling in: answer the user's call, check the PIN, brief them on the agents, take messages.

The lobby is daemon code, no LLM: it drives the call through CallManager like an agent
would (say/end), so barge-in and "can you hear me?" work the same. Agent sessions come
from their hooks (agents.Registry); a message left here reaches the agent right away when
its listener waits (Claude Code), else at its next hook event that can carry text. Talking to an agent live comes later (M2).

    lobby = Lobby(tel, mgr, registry, policy, cfg)
    lobby.start()            # answers allowed callers on a background thread
    lobby.stop()
"""

import logging
import re
import threading
import time
from collections.abc import Callable

from . import pin as pins
from .agents import DONE, NEEDS_YOU, WORKING, Agent, Registry
from .config import Config
from .policy import Policy
from .status import Status, TurnResult
from .telephony.base import Call, CallState, Telephony, address
from .voice_commands import parse

log = logging.getLogger(__name__)

PIN_FIRST_KEY_S = 15.0       # waiting for the first keypad press
PIN_NEXT_KEY_S = 5.0         # between presses
MAX_SILENCES = 2             # unanswered questions in a row before hanging up
PROMPT = "Say a number, or bye."
_ENDED = {Status.ENDED, Status.ENDED_BY_USER, Status.ERROR, Status.NOT_FOUND}
_CANCEL = {"cancel", "back", "go back", "never mind", "nevermind", "no", "nothing", "undo",
           "take it back", "delete it", "forget it"}
_WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "  # noqa: SIM905
          "fourteen fifteen sixteen seventeen eighteen nineteen twenty").split()


_PATH = re.compile(r"\b[A-Za-z]:(?:[\\/][\w.~-]*)+|[\w.~-]*(?:[\\/][\w.~-]*){2,}")


def say_number(n: int) -> str:
    return _WORDS[n] if 0 <= n < len(_WORDS) else str(n)


def ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 1:
        return "just now"
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''} ago"
    h = m // 60
    if h < 24:
        return "an hour ago" if h == 1 else f"{h} hours ago"
    return "yesterday" if h < 48 else f"{h // 24} days ago"


def short(text: str, words: int) -> str:
    """The first sentence of `text`, at most `words` words, without markdown or code."""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+|[`*_#>|\[\]]", " ", text)
    text = _PATH.sub(lambda m: re.split(r"[\\/]", m.group().rstrip("\\/"))[-1], text)  # said by name
    text = " ".join(text.split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    cut = first.split()
    return " ".join(cut[:words]) + ("..." if len(cut) > words else "")


def full_stop(text: str) -> str:
    text = text.rstrip()
    return text if not text or text[-1] in ".!?" else text + "."


def line(a: Agent, now: float) -> str:
    """One agent in the briefing: number, name, what it needs or does."""
    head = f"{say_number(a.number).capitalize()}, {a.name},"
    if a.state == NEEDS_YOU:
        return f"{head} needs you: " + full_stop(short(a.need, 12) or "it is waiting for you")
    if a.state == DONE:
        return f"{head} finished {ago(now - a.since)}."
    if a.state == WORKING:
        return full_stop(f"{head} is working" + (f" on: {short(a.prompt, 8)}" if a.prompt else ""))
    return f"{head} is idle."


def detail(a: Agent, now: float) -> str:
    """Everything worth saying about one agent."""
    head = f"{say_number(a.number).capitalize()}, {a.name}, {a.label}."
    if a.state == NEEDS_YOU:
        body = full_stop(f"It needs you, since {ago(now - a.since)}: {short(a.need, 30)}")
    elif a.state == DONE:
        body = f"It finished {ago(now - a.since)}."
        if a.last:
            body += " It said: " + full_stop(short(a.last, 30))
    elif a.state == WORKING:
        body = full_stop(f"It's been working since {ago(now - a.since)}"
                         + (f", on: {short(a.prompt, 20)}" if a.prompt else ""))
    else:
        body = "It's idle, waiting for a task."
    if a.inbox:
        body += f" It hasn't read your {'messages' if len(a.inbox) > 1 else 'message'} yet."
    return f"{head} {body}"


def when_delivered(a: Agent, listening: bool = False) -> str:
    if a.state == NEEDS_YOU:
        return "It's waiting for you in the terminal, so it gets it after you answer there."
    if listening:
        return "It gets it right away."
    if a.state == WORKING:
        return "It gets it when it finishes what it's doing."
    return "It gets it the next time you type there."


def briefing(agents: list[Agent], now: float) -> str:
    if not agents:
        return "No agents are running right now."
    n = len(agents)
    count = ("One agent is running." if n == 1
             else f"{say_number(n).capitalize()} agents are running.")
    return " ".join([count, *(line(a, now) for a in agents)])


class Lobby:
    def __init__(self, tel: Telephony, mgr, registry: Registry, policy: Policy, cfg: Config,
                 *, clock: Callable[[], float] = time.time):
        self._tel, self._mgr, self._reg, self._policy, self._cfg = tel, mgr, registry, policy, cfg
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ who may call
    def allowed(self) -> set[str]:
        uris = self._cfg.inbound.allow or [self._cfg.callee.uri]
        return {address(u) for u in uris if u}

    def ready(self) -> tuple[bool, str]:
        """Whether a call would be answered now, and why not."""
        if not self._policy.inbound_on():
            return False, "calling in is off (callmaibe inbound on)"
        if until := self._policy.inbound_locked_until():
            return False, f"locked after wrong PINs until {until:%H:%M}"
        if self._cfg.inbound.require_pin and not pins.stored(self._cfg):
            return False, "no PIN is set (callmaibe pin set)"
        if not self.allowed():
            return False, "nobody may call in: set callee.uri or inbound.allow"
        return True, "ok"

    def _allow(self, who: str) -> bool:                  # telephony thread, per ringing call
        ok, why = self.ready()
        if ok and who not in self.allowed():
            ok, why = False, "not on the allowlist"
        if not ok:
            log.info("inbound call from %s refused: %s", who, why)
        return ok

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._tel.set_inbound(self._allow)
        self._thread = threading.Thread(target=self._run, name="callmaibe-lobby", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._tel.set_inbound(None)
        if self._thread is not None:
            self._thread.join(5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                call = self._tel.wait_incoming(0.5)
            except Exception:
                log.exception("waiting for calls failed")
                self._stop.wait(1.0)
                continue
            if call is not None:
                threading.Thread(target=self.handle, args=(call,), name="callmaibe-call-in",
                                 daemon=True).start()

    # ------------------------------------------------------------------ one call
    def handle(self, call: Call) -> None:
        cid = self._mgr.accept(call)
        if cid is None:
            if call.state is not CallState.ENDED:
                call.reject(486)                         # we are on another call
            log.info("inbound call from %s: line busy", call.caller)
            return
        try:
            pin = self._cfg.inbound.require_pin
            if pin and not self._pin(cid, call):
                return
            self._menu(cid, "" if pin else "Hi. ")
        except _Gone:
            pass
        except Exception:
            log.exception("call-in menu failed")
        finally:
            if (active := self._mgr.active()) and active["call_id"] == cid:
                self._mgr.end(cid)

    def _say(self, cid: str, text: str, reply: bool = True) -> TurnResult:
        r = self._mgr.say(cid, text, expect_reply=reply)
        if r.status in _ENDED:
            raise _Gone
        return r

    def _bye(self, cid: str, text: str = "Bye.") -> None:
        self._mgr.end(cid, text)
        raise _Gone

    def _pin(self, cid: str, call: Call) -> bool:
        stored = pins.stored(self._cfg)
        tries = self._cfg.inbound.pin_tries
        prompt = "Hi. Enter your PIN, then press hash."
        for attempt in range(1, tries + 1):
            self._say(cid, prompt, reply=False)
            digits = self._keys(call)
            if digits is None:
                self._bye(cid, "I didn't get any keys. Goodbye.")
            if stored and pins.verify(digits, stored):
                log.info("call-in: PIN ok")
                return True
            log.warning("call-in: wrong PIN (%d of %d)", attempt, tries)
            prompt = "That's not right. Try again, then press hash."
        self._policy.lock_inbound(self._cfg.inbound.lockout_min)
        log.warning("call-in: locked for %g min after %d wrong PINs",
                    self._cfg.inbound.lockout_min, tries)
        self._bye(cid, "That's not right. Goodbye.")
        return False

    def _keys(self, call: Call) -> str | None:
        """Keypad digits up to # (or a pause); None if no key came at all."""
        digits = ""
        wait = PIN_FIRST_KEY_S
        while len(digits) < pins.MAX_LEN + 1:
            d = call.read_dtmf(wait)
            if d is None:
                if call.state is CallState.ENDED:
                    raise _Gone
                break
            if d == "#":
                break
            if d == "*":
                digits = ""
            else:
                digits += d
            wait = PIN_NEXT_KEY_S
        return digits or None

    def _menu(self, cid: str, greet: str = "") -> None:
        agents = self._reg.snapshot()
        now = self._clock()
        if not agents:
            self._bye(cid, greet + "No agents are running right now. Bye.")
        if len(agents) == 1:
            target: Agent | None = agents[0]
            text = f"{greet}One agent is running. {detail(agents[0], now)} "                    "Want to leave it a message?"
        else:
            target = None
            text = greet + briefing(agents, now) + " " + PROMPT
        silences = 0
        while True:
            r = self._say(cid, text)
            heard = r.user_said.strip()
            if not heard:
                silences += 1
                if silences >= MAX_SILENCES:
                    self._bye(cid)
                text = "Still there? Say a number, or bye." if target is None else \
                    "Still there? Say yes to leave a message, or bye."
                continue
            silences = 0
            agents = self._reg.snapshot()
            now = self._clock()
            cmd = parse(heard, [(a.number, a.name) for a in agents])
            by_number = {a.number: a for a in agents}
            match cmd.kind:
                case "bye" | "no":
                    self._bye(cid)
                case "repeat":
                    target = None
                    text = briefing(agents, now) + " " + PROMPT
                case "pick":
                    a = by_number.get(cmd.number or 0)
                    if a is None:
                        text = f"There's no number {say_number(cmd.number or 0)}. {PROMPT}"
                    else:
                        target = a
                        text = detail(a, now) + " Want to leave it a message?"
                case "message":
                    a = by_number.get(cmd.number or 0)
                    if a is None:
                        text = f"There's no number {say_number(cmd.number or 0)}. Who is it for?"
                    else:
                        text = self._message(cid, a, cmd.text)
                        target = None
                case "yes" if target is not None:
                    text = self._message(cid, target, "")
                    target = None
                case _ if target is not None and len(heard.split()) >= 3:
                    text = self._message(cid, target, heard)      # they just said the message
                    target = None
                case _:
                    text = "Sorry, I didn't get that. Say a number, or bye."

    def _message(self, cid: str, a: Agent, text: str) -> str:
        """Take a message for `a` (asking for it if `text` is empty); returns what to say next."""
        tries = 0
        while not text:
            r = self._say(cid, "What's your message?" if tries == 0 else
                          "I didn't hear a message. What should I tell it? Or say cancel.")
            heard = r.user_said.strip()
            if heard.lower().strip(" .!?") in _CANCEL:
                return "Okay, no message. Anything else? Say a number, or bye."
            if parse(heard, []).kind == "bye":
                self._bye(cid)
            text = heard
            tries += 1
            if not text and tries >= MAX_SILENCES:
                return "Okay, no message. Say a number, or bye."
        listening = self._reg.listening(a.key)
        left = self._reg.leave(a.number, text)
        if left is None:
            return f"{a.name} has just ended, so I couldn't leave it. Say a number, or bye."
        return (f"Got it, for {a.name}: {full_stop(text)} {when_delivered(left, listening)} "
                "Anything else? Say a number, or bye.")


class _Gone(Exception):
    """The call is over (they hung up, or we said goodbye)."""
