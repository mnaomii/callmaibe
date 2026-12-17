"""The call-in menu, end to end on the fake line: PIN, briefing, messages, refusals."""

import threading
import time
from types import SimpleNamespace

import pytest

from callmaibe import pin
from callmaibe.agents import Registry
from callmaibe.config import Config
from callmaibe.conversation import CallManager
from callmaibe.harnesses import Event
from callmaibe.lobby import Lobby, ago, briefing, detail, short
from callmaibe.policy import Policy
from callmaibe.telephony.base import CallState, EndReason
from callmaibe.telephony.fake import FakeTelephony
from tests.test_conversation import FakeDetector, FakeSTT, FakeTTS, speech

PIN = "482915"
SPEED = 20


class RecordingTTS(FakeTTS):
    def __init__(self):
        self.texts: list[str] = []

    def synthesize(self, text):
        self.texts.append(text)
        yield from super().synthesize(text)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    cfg = Config()
    cfg.account.uri = "sip:agent@example.org"
    cfg.callee.uri = "sip:me@example.org"
    cfg.conversation.listen_timeout_s = 20
    cfg.conversation.thinking_cue = False
    cfg.conversation.fillers = False
    monkeypatch.setenv(cfg.inbound.pin_env, pin.hash_pin(PIN))
    policy = Policy(cfg.policy)
    policy.set_inbound(True)
    reg = Registry()
    tel = FakeTelephony(speed=SPEED)
    tts = RecordingTTS()
    stt = FakeSTT()
    mgr = CallManager(tel, tts, stt, cfg, detector_factory=FakeDetector)
    lobby = Lobby(tel, mgr, reg, policy, cfg)
    lobby.start()
    yield SimpleNamespace(cfg=cfg, policy=policy, reg=reg, tel=tel, tts=tts, stt=stt, mgr=mgr,
                          lobby=lobby)
    lobby.stop()
    mgr.close()


def until(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return False


class Caller:
    """The human: waits for each prompt to finish, then answers it."""

    def __init__(self, call, tts, stt):
        self.call, self.tts, self.stt = call, tts, stt

    def after(self, n_prompts: int, reply: str | None = None, keys: str = "") -> None:
        assert until(lambda: len(self.tts.texts) >= n_prompts and not self.call.playing()), \
            f"prompt {n_prompts} never finished: {self.tts.texts}"
        if keys:
            self.call.press(keys)
        if reply is not None:
            self.stt.replies.append(reply)
            with self.call._cv:
                self.call._incoming += speech(0.4)


def agents(reg):
    reg.on_event(Event("claude", "prompt", "a", cwd="/w/api", prompt="Add tests for the API"),
                 "Claude Code")
    reg.on_event(Event("claude", "waiting", "b", cwd="/w/thesis", needs_you=True,
                       message="Claude needs your permission to use Bash"), "Claude Code")


def test_pin_briefing_message_and_bye(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Message for one: run the tests again.")
    me.after(3, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[0] == "Hi. Enter your PIN, then press hash."
    brief = w.tts.texts[1]
    assert brief.startswith("Two agents are running.")
    assert brief.index("Two, thesis, needs you") < brief.index("One, api, is working")
    assert ("Got it, for api: run the tests again. It gets it when it finishes what it's doing."
            in w.tts.texts[2])
    assert w.tts.texts[-1] == "Bye."
    assert call.end_reason is EndReason.LOCAL_HANGUP
    text = w.reg.on_event(Event("claude", "stop", "a"), "Claude Code")
    assert '"run the tests again"' in text


def test_message_for_a_listening_agent_goes_right_away(world):
    w = world
    agents(w.reg)
    got = []
    t = threading.Thread(target=lambda: got.append(w.reg.listen("claude:a", timeout=10)))
    t.start()
    assert until(lambda: w.reg.listening("claude:a"))
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Message for one: run the tests again.")
    me.after(3, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert "Got it, for api: run the tests again. It gets it right away." in w.tts.texts[2]
    t.join(5)
    assert '"run the tests again"' in got[0]


def test_pick_then_message_for_a_waiting_agent(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Two.")
    me.after(3, "Yes.")
    me.after(4, "Approve it, it's fine.")
    me.after(5, "That's all.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2].startswith("Two, thesis, Claude Code. It needs you")
    assert w.tts.texts[3] == "What's your message?"
    assert "answer there" in w.tts.texts[4]
    assert [m["text"] for m in w.reg.snapshot()[0].inbox] == ["Approve it, it's fine."]


def test_single_agent_takes_the_message_directly(world):
    w = world
    w.reg.on_event(Event("claude", "stop", "a", cwd="/w/thesis", last_message="Chart done."),
                 "Claude Code")
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Now write the summary section.")
    me.after(3, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[1].startswith("One agent is running. One, thesis, Claude Code. It finished")
    assert "It said: Chart done." in w.tts.texts[1]
    assert "the next time you type there" in w.tts.texts[2]
    assert w.reg.snapshot()[0].inbox[0]["text"] == "Now write the summary section."


def test_three_wrong_pins_lock_calling_in(world):
    w = world
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    for n in (1, 2, 3):
        me.after(n, keys="111111#")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[1] == "That's not right. Try again, then press hash."
    assert w.tts.texts[-1] == "That's not right. Goodbye."
    assert w.policy.inbound_locked_until() is not None
    again = w.tel.ring("sip:me@example.org")
    assert again.refused_with == 403
    w.policy.unlock_inbound()
    last = w.tel.ring("sip:me@example.org")
    assert last.refused_with is None
    last.remote_hangup()


def test_no_keys_hangs_up(world, monkeypatch):
    from callmaibe import lobby as lobby_mod

    monkeypatch.setattr(lobby_mod, "PIN_FIRST_KEY_S", 0.5)
    w = world
    call = w.tel.ring("sip:me@example.org")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[-1] == "I didn't get any keys. Goodbye."
    assert w.policy.inbound_locked_until() is None


def test_no_agents(world):
    w = world
    call = w.tel.ring("sip:me@example.org")
    Caller(call, w.tts, w.stt).after(1, keys=PIN + "#")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[-1] == "No agents are running right now. Bye."


def test_refusals_before_ringing(world):
    w = world
    assert w.tel.ring("sip:stranger@example.org").refused_with == 403
    w.policy.set_inbound(False)
    assert w.tel.ring("sip:me@example.org").refused_with == 403
    assert w.lobby.ready() == (False, "calling in is off (callmaibe inbound on)")


def test_no_pin_set_means_not_ready(world, monkeypatch):
    w = world
    monkeypatch.delenv(w.cfg.inbound.pin_env)
    monkeypatch.setattr(pin.credentials, "get", lambda key: "")
    assert w.lobby.ready() == (False, "no PIN is set (callmaibe pin set)")
    assert w.tel.ring("sip:me@example.org").refused_with == 403


def test_busy_line_rejects_with_486(world):
    w = world
    w.tel.script(answer="answer", incoming=[60.0])
    out = threading.Thread(target=w.mgr.start, args=("Hello from an agent.",), daemon=True)
    out.start()
    assert until(lambda: w.mgr.active() is not None and w.mgr.active()["state"] == "active")
    call = w.tel.ring("sip:me@example.org")
    assert until(lambda: call.state is CallState.ENDED)
    assert call.rejected_with == 486


def test_without_a_pin_requirement_it_says_hi(world):
    w = world
    w.cfg.inbound.require_pin = False
    call = w.tel.ring("sip:me@example.org")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts == ["Hi. No agents are running right now. Bye."]


# ---------------------------------------------------------------- the words
def test_short_strips_markup_and_cuts():
    assert short("**Fix** the `api` tests. Then lint.", 10) == "Fix the api tests."
    assert short("one two three four five", 3) == "one two three..."
    assert short("see https://x.org/a and ```code``` here", 10) == "see and here"


def test_short_says_paths_by_their_last_name():
    assert short(r"open C:\Users\nao\Desktop\etc\callmaibe now", 10) == "open callmaibe now"
    assert short("edit src/callmaibe/lobby.py and /home/me/x", 10) == "edit lobby.py and x"
    assert short("yes/no and/or C:\\Users", 10) == "yes/no and/or Users"


def test_ago():
    assert [ago(s) for s in (10, 60, 150, 3600, 7300, 90000, 200000)] == [
        "just now", "1 minute ago", "2 minutes ago", "an hour ago", "2 hours ago",
        "yesterday", "2 days ago"]


def test_briefing_and_detail_words(tmp_path):
    reg = Registry(tmp_path / "a.json", clock=lambda: 1000.0)
    reg.on_event(Event("claude", "prompt", "a", cwd="/w/api", prompt="Add tests"), "Claude Code")
    reg.leave(1, "hi")
    [a] = reg.snapshot()
    assert briefing([a], 1000.0 + 300) == "One agent is running. One, api, is working on: Add tests."
    assert detail(a, 1300.0) == ("One, api, Claude Code. It's been working since 5 minutes ago, "
                                 "on: Add tests. It hasn't read your message yet.")
    assert briefing([], 0) == "No agents are running right now."
