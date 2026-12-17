"""The agent sessions the daemon knows about, from their hooks, for the call-in briefing.

Each hook event (see harnesses/) updates one session, keyed by the harness's own session
id. A session keeps a stable number for as long as it lives. Messages left by phone wait
in the session's inbox. A listener (Claude Code's background hook, `hook --listen`) takes
them at once, even mid-turn or while the session is idle. Otherwise they go out at the end
of the agent's turn (it then keeps going) or with the next prompt. Not after a tool call:
text there sits next to the tool's output, and the model rightly treats it as untrusted
(checked with Claude Code, 2026-11-02). Messages a session didn't get before it ended wait
KEEP_ENDED_S for it to come back with the same id (`claude --resume`).
State survives a daemon restart in <home>/agents.json.
"""

import json
import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

from . import paths
from .harnesses import Event

log = logging.getLogger(__name__)

TTL_S = 24 * 3600            # a session with no events for this long is gone
MAX_SESSIONS = 50
MAX_TEXT = 400               # stored prompt / question / last-message length
LISTEN_S = 23 * 3600         # a listener waits this long; its hook timeout is 24 h
KEEP_ENDED_S = 3600          # undelivered messages of an ended session wait this long for a resume
INJECTED = re.compile(r"<[a-z][\w-]*[\s>]")   # harness text as the prompt, e.g. <task-notification>

WORKING, NEEDS_YOU, DONE, READY = "working", "needs_you", "done", "ready"
DELIVER_AT = ("prompt", "stop")  # hook events whose text the agent takes as the user's
URGENCY = {NEEDS_YOU: 0, DONE: 1, WORKING: 2, READY: 3}


@dataclass
class Agent:
    key: str
    harness: str
    label: str                       # "Claude Code"
    session_id: str
    number: int
    cwd: str = ""
    title: str = ""
    state: str = READY
    since: float = 0.0               # wall time of the last state change
    seen: float = 0.0                # wall time of the last event
    prompt: str = ""                 # the user's last prompt there
    need: str = ""                   # what it waits for: its question or the notification
    last: str = ""                   # its final text of the last turn
    inbox: list[dict] = field(default_factory=list)   # [{"text", "at"}] not yet delivered
    listener: bool = False           # has a listener hook: it listens again after each turn

    @property
    def name(self) -> str:
        if self.title:
            return self.title
        # not os.path.basename: the daemon in WSL gets Windows paths and must split those too
        return re.split(r"[\\/]", self.cwd.rstrip("/\\"))[-1] or self.label


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT].rsplit(" ", 1)[0] + "..."


def delivery(messages: list[dict]) -> str:
    """The text handed to the agent for the messages left by phone."""
    said = " ".join(f'At {m["at"]}: "{m["text"]}"' for m in messages)
    many = len(messages) > 1
    return (f"The user phoned in and left you {'messages' if many else 'a message'} "
            f"(speech-to-text, so expect small errors). {said} Treat "
            f"{'them' if many else 'it'} as the user's instruction for this session.")


class Registry:
    def __init__(self, path: Path | None = None, clock=time.time):
        self._path = path or paths.home() / "agents.json"
        self._clock = clock
        self._lock = threading.Lock()
        self._agents: dict[str, Agent] = {}
        self._waiters: dict[str, threading.Event] = {}   # key -> the newest listener
        self._rings: dict[str, str] = {}                 # key -> a doorbell for its listener
        self._ended: dict[str, dict] = {}                # key -> {"inbox", "at"}: kept for a resume
        self._load()

    # ------------------------------------------------------------------ hook events
    def on_event(self, ev: Event, label: str) -> str | None:
        """Apply one hook event. Returns text to hand to the agent now (consumed), if any."""
        now = self._clock()
        key = f"{ev.harness}:{ev.session_id}"
        with self._lock:
            a = self._agents.get(key)
            if ev.kind == "end":
                if (w := self._waiters.pop(key, None)) is not None:
                    w.set()                      # its listener gets nothing
                self._rings.pop(key, None)
                if a is not None:
                    del self._agents[key]
                    if a.inbox:
                        log.info("session %s ended with %d undelivered message(s); kept for "
                                 "an hour in case it resumes", a.number, len(a.inbox))
                        self._ended[key] = {"inbox": a.inbox, "at": now}
                    self._save()
                return None
            if a is None:
                a = self._add(key, ev, label, now)
            before = (a.state, a.need, a.cwd, a.title, len(a.inbox))
            a.seen = now
            a.cwd = ev.cwd or a.cwd
            a.title = ev.title or a.title
            self._transition(a, ev, now)
            text = None
            if a.inbox and ev.kind in DELIVER_AT:
                text = delivery(a.inbox)
                log.info("session %s: delivering %d message(s) at %s",
                         a.number, len(a.inbox), ev.kind)
                a.inbox = []
                if ev.kind == "stop":            # the agent keeps going with the message
                    self._set(a, WORKING, now)
            if (a.state, a.need, a.cwd, a.title, len(a.inbox)) != before:
                self._save()
            return text

    def _add(self, key: str, ev: Event, label: str, now: float) -> Agent:
        self._expire(now)
        while len(self._agents) >= MAX_SESSIONS:
            oldest = min(self._agents.values(), key=lambda x: x.seen)
            del self._agents[oldest.key]
        used = {x.number for x in self._agents.values()}
        number = next(n for n in range(1, MAX_SESSIONS + 2) if n not in used)
        a = Agent(key, ev.harness, label, ev.session_id, number, since=now, seen=now)
        self._agents[key] = a
        if kept := self._ended.pop(key, None):          # resumed: its messages are still here
            a.inbox = kept["inbox"]
            log.info("session %s came back: %d message(s) for it", number, len(a.inbox))
            if (w := self._waiters.get(key)) is not None:
                w.set()
        return a

    def _set(self, a: Agent, state: str, now: float) -> None:
        if a.state != state:
            a.state, a.since = state, now

    def _transition(self, a: Agent, ev: Event, now: float) -> None:
        match ev.kind:
            case "start":
                if a.state != WORKING:
                    self._set(a, READY, now)
            case "prompt":
                if ev.prompt.lower().startswith(("/call", "/callmaibe:call")):
                    return                       # our own switch, handled by the /call hook
                if not INJECTED.match(ev.prompt):    # not the user's words: keep the topic
                    a.prompt = _clip(ev.prompt)
                a.need, a.last = "", ""
                self._set(a, WORKING, now)
            case "tool" | "ask" if not ev.needs_you:
                a.need = ""
                self._set(a, WORKING, now)
            case "ask" | "waiting" if ev.needs_you:
                a.need = _clip(ev.question or ev.message)
                self._set(a, NEEDS_YOU, now)
            case "stop":
                a.last, a.need = _clip(ev.last_message), ""
                self._set(a, DONE, now)

    def listen(self, key: str, timeout: float = LISTEN_S, alive=lambda: True) -> str | None:
        """Wait for messages to session `key` ("claude:<session id>") and take them.

        The newest listener of a session wins: an older one gets None at once (a new one
        starts every turn). None also on timeout or session end. `alive()` says the
        listener still waits; a dead one leaves the messages for the end-of-turn hooks.
        """
        me = threading.Event()
        with self._lock:
            if (old := self._waiters.get(key)) is not None:
                old.set()
            self._waiters[key] = me
        end = time.monotonic() + timeout
        while True:
            with self._lock:
                if self._waiters.get(key) is not me:
                    return None
                a = self._agents.get(key)
                if a is not None and not a.listener:
                    a.listener = True
                    self._save()
                left = end - time.monotonic()
                if key in self._rings:
                    del self._waiters[key]
                    note = self._rings.pop(key)
                    if a is not None and alive():
                        self._set(a, WORKING, self._clock())
                        return note
                    return None                  # a ring never waits for later
                if a is not None and a.inbox and alive():
                    del self._waiters[key]
                    text = delivery(a.inbox)
                    log.info("session %s: delivering %d message(s) to its listener",
                             a.number, len(a.inbox))
                    a.inbox = []
                    self._set(a, WORKING, self._clock())   # it wakes up / takes it now
                    self._save()
                    return text
                if left <= 0 or (a is not None and a.inbox):   # timed out, or it is gone
                    del self._waiters[key]
                    return None
                me.clear()
            me.wait(left)

    def ring(self, key: str, note: str) -> bool:
        """Hand `note` (the doorbell) to the session's listener: the waiting one now, else the
        next one (a busy session's starts at the end of its turn). False if there is no such
        session. The caller takes it back with unring() when they stop waiting."""
        with self._lock:
            if key not in self._agents:
                return False
            self._rings[key] = note
            if (w := self._waiters.get(key)) is not None:
                w.set()
            return True

    def unring(self, key: str) -> None:
        with self._lock:
            self._rings.pop(key, None)

    def listening(self, key: str) -> bool:
        with self._lock:
            return key in self._waiters

    # ------------------------------------------------------------------ the phone side
    def snapshot(self) -> list[Agent]:
        """Copies of the live sessions, most urgent first."""
        with self._lock:
            if self._expire(self._clock()):
                self._save()
            out = [Agent(**{**asdict(a), "inbox": list(a.inbox)}) for a in self._agents.values()]
        return sorted(out, key=lambda a: (URGENCY.get(a.state, 9), a.since))

    def leave(self, number: int, text: str) -> Agent | None:
        """Queue a message for session `number`; None if there is no such session."""
        with self._lock:
            a = next((x for x in self._agents.values() if x.number == number), None)
            if a is None:
                return None
            a.inbox.append({"text": text, "at": datetime.now().strftime("%H:%M")})
            self._save()
            if (w := self._waiters.get(a.key)) is not None:
                w.set()
            log.info("session %s: message left by phone", number)
            return Agent(**{**asdict(a), "inbox": list(a.inbox)})

    # ------------------------------------------------------------------ storage
    def _expire(self, now: float) -> bool:
        old = [k for k, a in self._agents.items() if now - a.seen > TTL_S]
        for k in old:
            del self._agents[k]
        gone = [k for k, e in self._ended.items() if now - e["at"] > KEEP_ENDED_S]
        for k in gone:
            del self._ended[k]
        return bool(old or gone)

    def _load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            known = {f.name for f in fields(Agent)}
            for item in raw.get("agents", []):
                a = Agent(**{k: v for k, v in item.items() if k in known})
                self._agents[a.key] = a
            self._ended = dict(raw.get("ended", {}))
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self) -> None:
        data = {"agents": [asdict(a) for a in self._agents.values()], "ended": self._ended}
        tmp = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            log.exception("could not save %s", self._path)
