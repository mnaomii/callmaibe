"""Calling in: answer the user's call, check the PIN, brief them on the agents, take messages.

The lobby is daemon code, no LLM: it drives the call through CallManager like an agent
would (say/end), so barge-in and "can you hear me?" work the same. Agent sessions come
from their hooks (agents.Registry); a message left here reaches the agent right away when
its listener waits (Claude Code), else at its next hook event that can carry text.

Live talk: picking an agent with a listener rings it (a doorbell with a one-time code, no
content): at once when its listener waits, else when the listener comes back at the end of
its turn. The agent answers with call_pickup(code), then talks with call_say like on a
call it placed; the daemon routes those turns here (pickup(), turn()). The caller comes back
to this menu, without the PIN again, by saying "reception" or the like (voice_commands.
escape), by pressing star, when the agent calls call_end, or when the agent never picks up
(PICKUP_S) or stays quiet too long (BUSY_S). Star and those phrases work in the menu too:
they never become a message.

Call waiting: an agent that calls call_start while the user is on this call waits
(call_waiting()) instead of dialing. At the next prompt, or between its turns when talking
with another agent, the phone says "<name> wants to talk to you. Say switch, or later."
Switch puts the user through to it, and its call_start goes on as that call; later (or
silence for ring_timeout_s, or a hang-up) gives it line_busy, and the briefing mentions it
for WANTED_S.

    lobby = Lobby(tel, mgr, registry, policy, cfg)
    lobby.start()            # answers allowed callers on a background thread
    lobby.stop()
"""

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import pin as pins
from .agents import DONE, NEEDS_YOU, WORKING, Agent, Registry
from .config import Config
from .policy import Policy
from .status import Status, TurnResult
from .telephony.base import Call, CallState, Telephony, address
from .voice_commands import Command, escape, parse, takes_it

log = logging.getLogger(__name__)

PIN_FIRST_KEY_S = 15.0       # waiting for the first keypad press
PIN_NEXT_KEY_S = 5.0         # between presses
MAX_SILENCES = 2             # unanswered questions in a row before hanging up
PROMPT = "Say a number, or bye."
# Whisper's initial_prompt for menu replies: a lone "two" was heard as "Okay." or "Do it.".
# Only here, never for messages or live talk: Whisper can tack prompt words onto a transcript.
# ponytail: fixed one to five; agents past five are still heard, just without the nudge.
MENU_HINT = "One. Two. Three. Four. Five. List. Bye. Take me back."
PICKUP_S = 60.0              # waiting for the agent to pick up
MESSAGE_PAUSE_MS = 2000      # silence that ends a dictated message (other replies: end_silence_ms)
BUSY_S = 300.0               # the agent silent between turns this long: back to the menu
DOORBELL = ("The user is on the phone right now and wants to talk with you. Pick up with the "
            "call_pickup tool, code {code}, with a short hello as its message. Then talk with "
            "call_say; call_end hands them back to the phone menu.")
LEFT = "The user went back to the phone menu and may come back. Keep working."
BACK = "You're back at reception. "
REPRISE = "Say a number, or list."   # after BACK: the short line instead of the whole briefing
KEY_GAP_S = 1.5              # between the digits of an agent number (when more than one could follow)
WANTED_S = 30 * 60           # how long the briefing says an agent wanted to talk to you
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


def line(a: Agent, now: float, twin: bool = False) -> str:
    """One agent in the briefing: number, name, what it needs or does. A `twin` (another agent
    has the same name) also says its topic, unless its work already does."""
    head = f"{say_number(a.number).capitalize()}, {a.name},"
    if twin and a.prompt and a.state != WORKING:
        head += f" about: {short(a.prompt, 5)},"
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
    names = [a.name for a in agents]
    return " ".join([count, *(line(a, now, names.count(a.name) > 1) for a in agents)])


@dataclass
class _Leg:
    """The caller put through to one agent."""
    agent: Agent
    cid: str
    code: str
    session: str = ""                # the agent's MCP session, once it picked up
    busy: bool = False               # one of its turns is running
    since: float = field(default_factory=time.monotonic)   # when its last turn ended
    why: Command | str = ""          # what ended it
    done: threading.Event = field(default_factory=threading.Event)

    def end(self, why: Command | str) -> None:
        if not self.done.is_set():
            self.why = why
            self.done.set()


@dataclass
class _Wish:
    """An agent's call_start while the user is on the phone."""
    session: str
    name: str
    message: str
    answer: str = ""                 # "switch", "later" or "gone"
    leg: _Leg | None = None          # switch: the leg it talks on
    decided: threading.Event = field(default_factory=threading.Event)


def _folder(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("/\\"))[-1]


def _result(status: Status, cid: str = "", reason: str = "") -> dict:
    return TurnResult(status, call_id=cid, reason=reason).to_dict()


class Lobby:
    def __init__(self, tel: Telephony, mgr, registry: Registry, policy: Policy, cfg: Config,
                 *, clock: Callable[[], float] = time.time):
        self._tel, self._mgr, self._reg, self._policy, self._cfg = tel, mgr, registry, policy, cfg
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._leg: _Leg | None = None
        self._old: set[str] = set()      # codes and "call-id session"s of legs that ended
        self._cid: str | None = None     # the call the user made, while it lasts
        self._keyed: Command | None = None   # the agent number they keyed in; _say() hands it on
        self._wishes: list[_Wish] = []   # agents waiting to talk, oldest first
        self._wanted: dict[str, float] = {}   # name -> when it wanted to talk and couldn't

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
        with self._lock:
            self._cid = cid
        try:
            pin = self._cfg.inbound.require_pin
            if pin and not self._pin(cid, call):
                return
            threading.Thread(target=self._keypad, args=(cid, call), name="callmaibe-keypad",
                             daemon=True).start()
            self._menu(cid, call, "" if pin else "Hi. ")
        except _Gone:
            pass
        except Exception:
            log.exception("call-in menu failed")
        finally:
            with self._lock:
                self._cid = None
                left, self._wishes = self._wishes, []
            for w in left:
                self._decline(w, "gone")
            if (active := self._mgr.active()) and active["call_id"] == cid:
                self._mgr.end(cid)

    def _say(self, cid: str, text: str, reply: bool = True,
             pause_ms: int | None = None, hint: str = "") -> TurnResult:
        r = self._mgr.say(cid, text, expect_reply=reply, end_silence_ms=pause_ms, hint=hint)
        if r.status in _ENDED:
            raise _Gone
        if r.status is Status.TRANSFERRED:              # cut off by the keypad
            cmd, self._keyed = self._keyed, None
            raise _Reception(cmd)
        return r

    def _keypad(self, cid: str, call: Call) -> None:
        """Keys, anywhere after the PIN, cutting off whatever plays. Star: back to reception.
        An agent's number (digits; with more than nine agents also hash, or a pause): that agent,
        like saying its number. While an agent talks, digits are not ours."""
        keys = ""
        while self._cid == cid and call.state is not CallState.ENDED:
            d = call.read_dtmf(KEY_GAP_S if keys else 0.2)
            cmd = None
            if d == "*":
                log.info("call %s: star pressed", cid)
                keys = ""
            elif d is not None and d.isdigit():
                with self._lock:
                    if self._leg is not None:
                        continue
                keys += d
                if int(keys) * 10 <= max((a.number for a in self._reg.snapshot()), default=0):
                    continue                            # a longer number is still possible
            elif not (keys and (d is None or d == "#")):
                continue
            if keys:                                    # complete: a digit that can't grow, # or a pause
                cmd, keys = Command("pick", int(keys)), ""
                log.info("call %s: keyed %s", cid, cmd.number)
            self._keyed = cmd
            self._mgr.cut(cid)              # what plays stops; in the menu _say() raises _Reception
            with self._lock:
                leg = self._leg
            if leg is not None:
                leg.end("star")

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

    def _reachable(self, a: Agent) -> bool:
        """It can be put through: its listener waits, or comes back at the end of its turn."""
        return a.state != NEEDS_YOU and (a.listener or self._reg.listening(a.key))

    def _command(self, heard: str) -> Command:
        sessions = [(a.number, a.name) for a in self._reg.snapshot()]
        cmd = parse(heard, sessions)
        if cmd.kind == "unknown":                        # "take me back" is no message either
            cmd = escape(heard, sessions) or cmd
        if self._cfg.conversation.log_transcripts:
            log.info("call %s: menu: %r -> %s", self._cid, heard, cmd)
        return cmd

    def _overview(self, cid: str, greet: str = "",
                  back: bool = False) -> tuple[str, Agent | None]:
        """The briefing to say, and the agent it is about when there is only one. Coming `back`
        to reception with several agents, only a short line (they ask for "list")."""
        agents = self._reg.snapshot()
        now = self._clock()
        greet += BACK if back else ""
        with self._lock:
            greet += "".join(f"{name} wanted to talk to you. " for name, t in self._wanted.items()
                             if now - t < WANTED_S)
        if not agents:
            self._bye(cid, greet + "No agents are running right now. Bye.")
        if back and len(agents) > 1:
            return greet + REPRISE, None
        if len(agents) == 1:
            a = agents[0]
            ask = "Want to talk to it?" if self._reachable(a) else "Want to leave it a message?"
            return f"{greet}One agent is running. {detail(a, now)} {ask}", a
        return greet + briefing(agents, now) + " " + PROMPT, None

    def _menu(self, cid: str, call: Call, greet: str = "") -> None:
        text, target = self._overview(cid, greet)
        talk = target is not None and self._reachable(target)  # "yes" means talk, not message
        silences = 0
        cmd: Command | None = None                       # set: act on it without asking
        while True:
            try:
                if cmd is None:
                    if (w := self._take_wish()) is not None:
                        if self._asks(cid, w):
                            text, target = self._connect(cid, call, self._wish_agent(w), w)
                            talk = False
                        else:
                            text = "Okay, later. " + text
                    # after "Want to leave it a message?" they may say the message itself
                    dictation = target is not None and not talk
                    r = self._say(cid, text, pause_ms=MESSAGE_PAUSE_MS if dictation else None,
                                  hint="" if dictation else MENU_HINT)
                    heard = r.user_said.strip()
                    if not heard:
                        silences += 1
                        if silences >= MAX_SILENCES:
                            self._bye(cid)
                        text = "Still there? Say a number, or bye." if target is None else \
                            "Still there? Say yes, or bye."
                        continue
                    silences = 0
                    cmd = self._command(heard)
                agents = self._reg.snapshot()
                now = self._clock()
                by_number = {a.number: a for a in agents}
                cmd, c = None, cmd
                match c.kind:
                    case "no" if target is not None and len(agents) > 1:   # not leaving a message
                        text, target = self._overview(cid, "Okay. ", back=True)
                        talk = False
                    case "bye" | "no":
                        self._bye(cid)
                    case "repeat" | "reception":
                        text, target = self._overview(cid, back=c.kind == "reception")
                        talk = target is not None and self._reachable(target)
                    case "pick":
                        a = by_number.get(c.number or 0)
                        talk = False
                        if a is None:
                            target = None
                            text = f"There's no number {say_number(c.number or 0)}. {PROMPT}"
                        elif self._reachable(a):
                            text, target = self._connect(cid, call, a)
                        else:
                            target = a
                            text = detail(a, now) + " Want to leave it a message?"
                    case "message":
                        a = by_number.get(c.number or 0)
                        if a is None:
                            text = f"There's no number {say_number(c.number or 0)}. Who is it for?"
                        else:
                            text = self._message(cid, a, c.text)
                            target = None
                    case "yes" if target is not None and talk:
                        text, target = self._connect(cid, call, target)
                        talk = False
                    case "yes" if target is not None:
                        text = self._message(cid, target, "")
                        target = None
                    case _ if target is not None and len(heard.split()) >= 3:
                        text = self._message(cid, target, heard)      # they just said the message
                        target = None
                    case _:
                        text = "Sorry, I didn't get that. Say a number, or bye."
            except _Reception as e:
                self._mgr.live(cid, None)                # the star's cut is used up
                cmd = e.cmd

    # ------------------------------------------------------------------ live talk
    def _connect(self, cid: str, call: Call, a: Agent,
                 wish: _Wish | None = None) -> tuple[str, Agent | None]:
        """Put the caller through to `a` (rung, or the waiting `wish`) until they come back.
        Returns what to say next and the agent it is about (for a message), like _overview()."""
        while True:
            why = self._leg_run(cid, call, a, wish)
            wish = None
            if isinstance(why, _Wish):                   # they switched to a waiting agent
                a, wish = self._wish_agent(why), why
                continue
            if why == "unreachable":
                return f"{a.name} can't come to the phone right now. Want to leave it a message?", a
            if why == "no pickup":
                return (f"{a.name} didn't pick up. It may be busy, or waiting for you in the "
                        "terminal. Want to leave it a message?"), a
            if isinstance(why, Command) and why.kind == "pick":
                nxt = next((x for x in self._reg.snapshot() if x.number == why.number), None)
                if nxt is not None and self._reachable(nxt):
                    a = nxt
                    continue
                if nxt is not None:
                    return (f"{nxt.name} can't come to the phone right now. "
                            "Want to leave it a message?"), nxt
                return f"{BACK}There's no number {say_number(why.number or 0)}. {PROMPT}", None
            return self._overview(cid, f"{a.name} is still busy. " if why == "busy" else "", back=True)

    def _leg_run(self, cid: str, call: Call, a: Agent,
                 wish: _Wish | None = None) -> Command | _Wish | str:
        """Ring `a` (or take the waiting `wish`) and wait while the caller talks with it;
        returns why it ended."""
        leg = _Leg(a, cid, secrets.token_hex(3))
        waits = wish is None and not self._reg.listening(a.key)   # busy: rung when its turn ends
        try:
            self._say(cid, f"Putting you through to {a.name}."
                      + (" It's busy, so it may take a moment." if waits else ""), reply=False)
        except (_Gone, _Reception) as e:                 # star or hang-up: the wish waits no more
            if wish is not None:
                self._decline(wish, "gone" if isinstance(e, _Gone) else "later")
            raise
        with self._lock:
            self._leg = leg
            self._wanted.pop(a.name, None)
            if wish is not None:
                leg.session = wish.session
                self._old.add(f"{cid} {wish.session}")
        heard = lambda text: self._heard(leg, text)
        try:
            self._mgr.live(cid, heard, cue_only=wish is None)
            if wish is not None:                         # its call_start goes on as this call
                wish.leg, wish.answer = leg, "switch"
                wish.decided.set()
            elif not self._reg.ring(a.key, DOORBELL.format(code=leg.code)):
                leg.end("unreachable")
            else:
                log.info("call %s: ringing session %s%s", cid, a.number,
                         " (busy: when its turn ends)" if waits else "")
            start = time.monotonic()
            while not leg.done.is_set():
                if leg.session and not leg.busy and (w := self._take_wish()) is not None:
                    self._mgr.live(cid, None)            # the phone itself asks
                    if self._asks(cid, w):
                        leg.end(w)
                        break
                    self._mgr.live(cid, heard)
                if leg.done.wait(0.2):                   # star (_keypad), or a phrase (_heard)
                    break
                if call.state is CallState.ENDED:
                    leg.end("gone")
                quiet = time.monotonic() - (leg.since if leg.session else start)
                if not leg.session and quiet > PICKUP_S:
                    leg.end("no pickup")
                elif leg.session and not leg.busy and quiet > BUSY_S:
                    leg.end("busy")
        finally:
            with self._lock:
                self._leg = None
                self._old.add(leg.code)
            self._reg.unring(a.key)                      # a doorbell not taken yet is void
            self._mgr.cut(cid)                           # a turn still running ends now
        log.info("call %s: back from session %s (%s)", cid, a.number, leg.why)
        if leg.why == "gone":
            raise _Gone
        self._mgr.live(cid, None)
        return leg.why

    # ------------------------------------------------------------------ call waiting
    def call_waiting(self, session: str, message: str, cwd: str) -> dict | None:
        """call_start while the user is on this call: wait until they take it (then it is
        their call with this agent) or not. None when there is no such call: dial as usual."""
        with self._lock:
            if self._cid is None:
                return None
            w = _Wish(session, self._name_for(cwd), message)
            self._wishes.append(w)
        log.info("call %s: %s wants to talk", self._cid, w.name)
        if not w.decided.wait(self._cfg.conversation.ring_timeout_s):
            with self._lock:
                if w in self._wishes:                    # not asked yet: too late now
                    self._wishes.remove(w)
                    self._wanted[w.name] = self._clock()
                    w.answer = "later"
                    w.decided.set()
            w.decided.wait()                             # or the phone is asking right now
        if w.answer == "switch" and w.leg is not None:
            return self._agent_turn(w.leg, w.message, True, False)
        why = ("the user hung up" if w.answer == "gone" else "the user is on the phone")
        return _result(Status.LINE_BUSY, reason=f"{why} and was told you want to talk. Keep "
                       "working; they can reach you from the phone menu.")

    def _take_wish(self) -> _Wish | None:
        with self._lock:
            return self._wishes.pop(0) if self._wishes else None

    def _asks(self, cid: str, w: _Wish) -> bool:
        """Tell the caller `w` wants to talk; True if they take it."""
        with self._lock:
            more = len(self._wishes)
        also = f", and {say_number(more)} more" if more else ""
        answer = "later"
        try:
            if takes_it(self._say(cid, f"{w.name} wants to talk to you{also}. "
                                  "Say switch, or later.").user_said):
                answer = ""
                return True
            return False
        except _Gone:
            answer = "gone"
            raise
        finally:
            if answer:                                   # also on star: it doesn't wait forever
                self._decline(w, answer)

    def _decline(self, w: _Wish, answer: str) -> None:
        with self._lock:
            self._wanted[w.name] = self._clock()
        w.answer = answer
        w.decided.set()

    def _name_for(self, cwd: str) -> str:
        folder = _folder(cwd) if cwd else ""
        for a in self._reg.snapshot():
            if folder and _folder(a.cwd).lower() == folder.lower():
                return a.name
        return folder or "An agent"

    @staticmethod
    def _wish_agent(w: _Wish) -> Agent:
        return Agent(f"call:{w.session}", "", w.name, "", 0)

    def _heard(self, leg: _Leg, text: str) -> None:
        """The caller spoke while the agent works: maybe they want to leave."""
        if cmd := escape(text, [(a.number, a.name) for a in self._reg.snapshot()]):
            if self._cfg.conversation.log_transcripts:
                log.info("call %s: on the line: %r -> %s", leg.cid, text, cmd)
            leg.end(cmd)

    def pickup(self, code: str, session: str, message: str) -> dict:
        """call_pickup: the rung agent takes the caller and says `message`."""
        with self._lock:
            leg = self._leg
            if leg is None or leg.code != code or leg.done.is_set() or leg.session:
                if code in self._old:
                    return _result(Status.TRANSFERRED, reason=LEFT)
                return _result(Status.NOT_FOUND, reason="nobody is waiting on the phone for you "
                               "with this code. Keep working.")
            leg.session = session
            self._old.add(f"{leg.cid} {session}")
        log.info("call %s: session %s picked up", leg.cid, leg.agent.number)
        self._mgr.live(leg.cid, lambda text: self._heard(leg, text))
        return self._agent_turn(leg, message, True, False)

    def turn(self, cid: str, session: str, message: str | None, expect_reply: bool = True,
             ending: bool = False) -> dict | None:
        """call_say / call_end from an agent on a call it picked up; None if it isn't one."""
        with self._lock:
            leg = self._leg
            mine = (leg is not None and leg.cid == cid and leg.session == session
                    and not leg.done.is_set())
            seen = f"{cid} {session}" in self._old
        if mine:
            return self._agent_turn(leg, message, expect_reply, ending)
        if not seen:
            return None
        active = self._mgr.active()
        if active and active["call_id"] == cid:
            return _result(Status.TRANSFERRED, cid, LEFT)
        return _result(Status.ENDED, cid, "the call is over")

    def _agent_turn(self, leg: _Leg, message: str | None, expect_reply: bool,
                    ending: bool) -> dict:
        r = None
        leg.busy = True
        try:
            if message or not ending:
                r = self._mgr.say(leg.cid, message or "", expect_reply=expect_reply and not ending)
        finally:
            leg.busy, leg.since = False, time.monotonic()
        if r is not None and r.status in _ENDED:
            leg.end("gone")
            return r.to_dict()
        if r is not None and r.user_said and (cmd := escape(
                r.user_said, [(a.number, a.name) for a in self._reg.snapshot()])):
            leg.end(cmd)
        if r is not None and r.status is Status.TRANSFERRED:
            leg.end("star")                              # cut off: the star key
        if leg.done.is_set():
            return _result(Status.TRANSFERRED, leg.cid, LEFT)
        if r is None or (ending and not r.user_said):
            leg.end("handback")
            return _result(Status.ENDED, leg.cid,
                           "the user is back at the phone menu and may come back. Keep working.")
        if ending:
            return TurnResult(Status.IN_CALL, user_said=r.user_said, call_id=leg.cid,
                              reason="not handed back: they spoke over your goodbye. Answer "
                              "what they said, then call call_end again.").to_dict()
        return r.to_dict()

    def _message(self, cid: str, a: Agent, text: str) -> str:
        """Take a message for `a` (asking for it if `text` is empty); returns what to say next."""
        tries = 0
        while not text:
            r = self._say(cid, "What's your message?" if tries == 0 else
                          "I didn't hear a message. What should I tell it? Or say cancel.",
                          pause_ms=MESSAGE_PAUSE_MS)
            heard = r.user_said.strip()
            if heard.lower().strip(" .!?") in _CANCEL:
                return "Okay, no message. Anything else? Say a number, or bye."
            if parse(heard, []).kind == "bye":
                self._bye(cid)
            if cmd := escape(heard, [(x.number, x.name) for x in self._reg.snapshot()]):
                raise _Reception(cmd)                    # "take me back" is not the message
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


class _Reception(Exception):
    """Back to reception from the menu: the star key, or an escape phrase where a message was
    expected. `cmd` is what to do there: Command("reception"), or a pick ("switch to three")."""

    def __init__(self, cmd: Command | None = None):
        super().__init__()
        self.cmd = cmd or Command("reception")
