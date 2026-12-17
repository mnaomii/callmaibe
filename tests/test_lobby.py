"""The call-in menu, end to end on the fake line: PIN, briefing, messages, refusals."""

import re
import threading
import time
from types import SimpleNamespace

import pytest

from callmaibe import pin
from callmaibe.agents import Registry
from callmaibe.config import Config
from callmaibe.conversation import CallManager
from callmaibe.harnesses import Event
from callmaibe.lobby import MENU_HINT, Lobby, ago, briefing, detail, short
from callmaibe.policy import Policy
from callmaibe.telephony.base import CallState, EndReason
from callmaibe.telephony.fake import FakeTelephony, silence
from tests.test_conversation import FakeDetector, FakeSTT, FakeTTS, speech

PIN = "482915"
SPEED = 20


class RecordingTTS(FakeTTS):
    def __init__(self):
        self.texts: list[str] = []
        self.made = 0                    # prompts whose audio is all queued on the call

    def synthesize(self, text):
        self.texts.append(text)
        try:
            yield from super().synthesize(text)
        finally:
            self.made += 1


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
        # all of prompt n queued, then played: speech before that would fall in its barge-in
        # grace and be lost
        assert until(lambda: self.tts.made >= n_prompts and not self.call.playing()), \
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


# ---------------------------------------------------------------- live talk
class Agent:
    """Plays a Claude Code session: its listener hears the doorbell, then it picks up."""

    def __init__(self, w, key="claude:a", session="mcp-a"):
        self.w, self.key, self.session, self.got, self.cid = w, key, session, [], ""
        threading.Thread(target=lambda: self.got.append(w.reg.listen(key, timeout=30)),
                         daemon=True).start()
        assert until(lambda: w.reg.listening(key))

    def code(self) -> str:
        assert until(lambda: self.got), "never rang"
        assert "call_pickup" in self.got[0]
        return re.search(r"code (\w+)", self.got[0])[1]

    def background(self, fn, *args, **kw) -> list:
        out = []
        threading.Thread(target=lambda: out.append(fn(*args, **kw)), daemon=True).start()
        return out

    def pickup(self, message="Hi, it's api.") -> list:
        return self.background(self.w.lobby.pickup, self.code(), self.session, message)

    def say(self, message, **kw) -> list:
        return self.background(self.w.lobby.turn, self.cid, self.session, message, **kw)


def connected(w, reply="Go back to the previous version."):
    """PIN, pick one, the agent picks up, the caller answers it."""
    agents(w.reg)
    ag = Agent(w)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "One.")
    res = ag.pickup()
    me.after(4, reply)
    assert until(lambda: res)
    assert res[0]["status"] == "in_call" and res[0]["user_said"] == reply
    ag.cid = res[0]["call_id"]
    return ag, call, me


def test_live_talk_then_back_to_reception_by_voice(world):
    w = world
    ag, call, me = connected(w)
    assert w.tts.texts[2:4] == ["Putting you through to api.", "Hi, it's api."]
    r = ag.say("Okay, reverting. Anything else?")
    me.after(5, "Back to reception, please.")
    assert until(lambda: r) and r[0]["status"] == "transferred"
    me.after(6, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[5] == "You're back at reception. Say a number, or list."
    assert until(lambda: w.mgr.active() is None)
    assert w.lobby.turn(ag.cid, ag.session, "Still there?")["status"] == "ended"
    assert w.lobby.turn(ag.cid, "someone-else", "hi") is None


def test_star_while_the_agent_works_and_while_it_talks(world):
    w = world
    ag, call, me = connected(w)
    call.press("*")                                   # the agent is busy: no turn running
    assert until(lambda: len(w.tts.texts) >= 5)
    assert w.tts.texts[4].startswith("You're back at reception.")
    assert w.lobby.turn(ag.cid, ag.session, "Done.")["status"] == "transferred"
    me.after(5, "One.")                               # again, no PIN
    ag2 = Agent(w)
    res = ag2.pickup("Back again.")
    me.after(7, "Hello.")
    assert until(lambda: res) and res[0]["status"] == "in_call"
    ag2.cid = res[0]["call_id"]
    r = ag2.say("This is a long update. " * 40)
    assert until(lambda: len(w.tts.texts) >= 8)
    call.press("*")                                   # mid-sentence
    assert until(lambda: r, timeout=5) and r[0]["status"] == "transferred"
    assert call.stop_count >= 1                       # cut off, not played to the end
    assert until(lambda: len(w.tts.texts) >= 9)
    assert w.tts.texts[8].startswith("You're back at reception.")
    call.remote_hangup()


def test_the_agent_hands_the_caller_back(world):
    w = world
    ag, call, me = connected(w)
    r = ag.say("Okay, I'll do that. Talk later.", ending=True)
    assert until(lambda: r) and r[0]["status"] == "ended" and "phone menu" in r[0]["reason"]
    me.after(6, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[5].startswith("You're back at reception.")


def test_no_pickup_offers_a_message_and_a_late_pickup_is_told(world, monkeypatch):
    from callmaibe import lobby as lobby_mod

    monkeypatch.setattr(lobby_mod, "PICKUP_S", 0.3)
    w = world
    agents(w.reg)
    ag = Agent(w)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "One.")
    code = ag.code()
    me.after(4, "Yes.")
    me.after(5, "Call me when the tests pass.")
    me.after(6, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[3].startswith("api didn't pick up.")
    assert w.lobby.pickup(code, "mcp-a", "Hi.")["status"] == "transferred"
    assert w.lobby.pickup("nope", "mcp-a", "Hi.")["status"] == "not_found"
    assert [m["text"] for m in w.reg.snapshot()[1].inbox] == ["Call me when the tests pass."]


def test_quiet_agent_keeps_the_line_then_hands_back(world, monkeypatch):
    from callmaibe import lobby as lobby_mod

    monkeypatch.setattr(lobby_mod, "BUSY_S", 1.0)
    w = world
    ag, call, _me = connected(w)
    w.cfg.conversation.idle_hangup_s = 0.2            # the outbound idle hang-up must not fire
    assert until(lambda: len(w.tts.texts) >= 5, timeout=5)
    assert call.state is CallState.ACTIVE
    assert w.tts.texts[4] == "api is still busy. You're back at reception. Say a number, or list."
    assert w.lobby.turn(ag.cid, ag.session, "Done.")["status"] == "transferred"
    call.remote_hangup()


def test_switch_to_another_agent_by_voice(world):
    w = world
    _ag, call, _me = connected(w)
    with call._cv:                                    # said while the agent works
        w.stt.replies.append("Switch to two.")
        call._incoming += speech(0.4)
    assert until(lambda: len(w.tts.texts) >= 5)
    assert w.tts.texts[4] == "thesis can't come to the phone right now. Want to leave it a message?"
    call.remote_hangup()


def test_hang_up_while_talking(world):
    w = world
    ag, call, me = connected(w)
    r = ag.say("Shall I go on?")
    me.after(5)
    call.remote_hangup()
    assert until(lambda: r) and r[0]["status"] == "ended_by_user"
    assert until(lambda: w.mgr.active() is None)


# ---------------------------------------------------------------- call waiting
def wish(w, session, message, cwd) -> list:
    out = []
    threading.Thread(target=lambda: out.append(w.lobby.call_waiting(session, message, cwd)),
                     daemon=True).start()
    assert until(lambda: w.lobby._wishes or out)
    return out


def test_an_agent_calling_while_you_are_at_reception(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1)
    res = wish(w, "mcp-c", "Hi, the build is green. Merge it?", "C:\\w\\api")
    call.press(PIN + "#")
    me.after(2, "Switch.")
    me.after(4, "Yes, merge it.")
    assert until(lambda: res) and res[0]["status"] == "in_call"
    assert res[0]["user_said"] == "Yes, merge it."
    assert w.tts.texts[1:4] == ["api wants to talk to you. Say switch, or later.",
                                "Putting you through to api.", "Hi, the build is green. Merge it?"]
    r = w.lobby.turn(res[0]["call_id"], "mcp-c", "Merging now. Bye.", ending=True)
    assert r["status"] == "ended"
    me.after(6, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[5] == "You're back at reception. Say a number, or list."


def test_later_and_the_briefing_mentions_it(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1)
    res = wish(w, "mcp-c", "Can we talk?", "/w/thesis")
    call.press(PIN + "#")
    me.after(2, "Later.")
    assert until(lambda: res) and res[0]["status"] == "line_busy"
    assert "was told you want to talk" in res[0]["reason"]
    me.after(3, "Who else?")
    me.after(4, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2].startswith("Okay, later. Two agents are running.")
    assert w.tts.texts[3].startswith("thesis wanted to talk to you. Two agents are running.")


def test_an_agent_calling_while_you_talk_to_another(world):
    w = world
    ag, call, me = connected(w)
    res = wish(w, "mcp-b", "Thesis here. The chart is ready.", "/w/thesis")
    me.after(5, "Switch.")
    assert w.tts.texts[4] == "thesis wants to talk to you. Say switch, or later."
    me.after(7, "Looks good.")
    assert until(lambda: res) and res[0]["user_said"] == "Looks good."
    assert w.tts.texts[5:7] == ["Putting you through to thesis.", "Thesis here. The chart is ready."]
    assert w.lobby.turn(ag.cid, ag.session, "Still there?")["status"] == "transferred"
    call.remote_hangup()


def test_unanswered_and_hung_up_wishes_get_line_busy(world):
    w = world
    w.cfg.conversation.ring_timeout_s = 0.2
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1)                                      # still at the PIN
    res = wish(w, "mcp-c", "Hi.", "/w/api")
    assert until(lambda: res) and "on the phone" in res[0]["reason"]
    w.cfg.conversation.ring_timeout_s = 30
    res = wish(w, "mcp-c", "Hi.", "/w/api")
    call.remote_hangup()
    assert until(lambda: res) and res[0]["status"] == "line_busy"
    assert "hung up" in res[0]["reason"]
    assert w.lobby.call_waiting("mcp-c", "Hi.", "/w/api") is None    # no call: dial as usual


# ---------------------------------------------------------------- by ear (real-call bugs)
def garden(w, listener=True):
    """api (1, can't be put through) and garden (2, a Claude Code session with a listener)."""
    w.reg.on_event(Event("claude", "prompt", "a", cwd="/w/api", prompt="Add tests"), "Claude Code")
    w.reg.on_event(Event("claude", "stop", "g", cwd="/w/garden"), "Claude Code")
    return Agent(w, key="claude:g", session="mcp-g") if listener else None


@pytest.mark.parametrize("said", ["To.", "Too.", "Two.", "I want to talk to two.",
                                  "Put me through to two."])
def test_two_by_ear_puts_you_through(world, said):
    w = world
    ag = garden(w)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, said)
    res = ag.pickup("Hi, it's garden.")
    me.after(4, "Hello.")
    assert until(lambda: res) and res[0]["status"] == "in_call"
    assert w.tts.texts[2] == "Putting you through to garden."
    call.remote_hangup()


def test_take_me_back_is_never_a_message(world):
    w = world
    agents(w.reg)                                     # two (thesis) waits for you: message only
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Two.")
    me.after(3, "Take me back.")                      # at "Want to leave it a message?"
    me.after(4, "Message for two.")
    me.after(5, "Take me back.")                      # at "What's your message?"
    me.after(6, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2].endswith("Want to leave it a message?")
    assert w.tts.texts[3] == "You're back at reception. Say a number, or list."
    assert w.tts.texts[4] == "What's your message?"
    assert w.tts.texts[5] == "You're back at reception. Say a number, or list."
    assert all(not a.inbox for a in w.reg.snapshot())


def test_star_in_the_menu_goes_back_to_reception(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, keys="*")                             # the briefing's question
    me.after(3, "Message for one.")
    me.after(4, keys="*")                             # "What's your message?"
    me.after(5, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2] == "You're back at reception. Say a number, or list."
    assert w.tts.texts[3] == "What's your message?"
    assert w.tts.texts[4].startswith("You're back at reception.")
    assert all(not a.inbox for a in w.reg.snapshot())


def test_star_while_a_prompt_plays_cuts_it_off(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    assert until(lambda: len(w.tts.texts) >= 2)
    call.press("*")
    me.after(3, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2].startswith("You're back at reception.")


def test_busy_agent_is_put_through_when_its_turn_ends(world):
    w = world
    garden(w, listener=False)
    assert w.reg.listen("claude:g", timeout=0.01) is None     # it has a listener hook...
    w.reg.on_event(Event("claude", "prompt", "g", prompt="Fix the fence"), "Claude Code")
    assert not w.reg.listening("claude:g")                    # ...used up: it is busy
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Talk to two.")
    assert until(lambda: len(w.tts.texts) >= 3)
    assert w.tts.texts[2] == "Putting you through to garden. It's busy, so it may take a moment."
    time.sleep(0.3)                                           # its turn ends: a new listener
    w.reg.on_event(Event("claude", "stop", "g"), "Claude Code")
    got = w.reg.listen("claude:g", timeout=5)
    assert "call_pickup" in got
    res = w.lobby.pickup(re.search(r"code (\w+)", got)[1], "mcp-g", "Hi, done with the fence.")
    assert res["status"] in ("in_call", "no_reply")
    call.remote_hangup()


def test_no_pickup_takes_the_doorbell_back(world, monkeypatch):
    from callmaibe import lobby as lobby_mod

    monkeypatch.setattr(lobby_mod, "PICKUP_S", 0.3)
    w = world
    garden(w, listener=False)
    w.reg.listen("claude:g", timeout=0.01)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Two.")
    me.after(4, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[3].startswith("garden didn't pick up.")
    assert w.reg.listen("claude:g", timeout=0.05) is None     # no stale doorbell later


def test_dictated_message_is_not_cut_at_a_short_pause(world):
    w = world
    agents(w.reg)
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Message for one.")
    me.after(3)                                       # "What's your message?" played
    w.stt.replies += ["Just", "another test."]
    with call._cv:                                    # a breath longer than end_silence_ms
        call._incoming += speech(0.4) + silence(0.6) + speech(0.4)
    me.after(4, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert "Got it, for api: Just another test." in w.tts.texts[3]
    assert [m["text"] for m in w.reg.snapshot()[1].inbox] == ["Just another test."]


def test_same_names_say_their_topic(tmp_path):
    reg = Registry(tmp_path / "a.json", clock=lambda: 1000.0)
    for sid in ("a", "b", "c"):
        reg.on_event(Event("claude", "start", sid, cwd="C:\\w\\callmaibe"), "Claude Code")
    reg.on_event(Event("claude", "prompt", "a", prompt="Fix the lobby tests. Then push."),
                 "Claude Code")
    reg.on_event(Event("claude", "stop", "a"), "Claude Code")
    reg.on_event(Event("claude", "prompt", "b", prompt="Write the docs"), "Claude Code")
    text = briefing(reg.snapshot(), 1000.0)
    assert "One, callmaibe, about: Fix the lobby tests., finished just now." in text
    assert "Two, callmaibe, is working on: Write the docs." in text
    assert "Three, callmaibe, is idle." in text
    reg.on_event(Event("claude", "start", "d", cwd="/w/api"), "Claude Code")
    assert "Four, api, is idle." in briefing(reg.snapshot(), 1000.0)


@pytest.mark.parametrize("on", [False, True])
def test_transcript_logging_is_opt_in(world, caplog, on):
    w = world
    assert not Config().conversation.log_transcripts            # off unless asked for
    w.cfg.conversation.log_transcripts = on
    agents(w.reg)
    caplog.set_level("INFO", logger="callmaibe")
    call = w.tel.ring("sip:me@example.org")
    me = Caller(call, w.tts, w.stt)
    me.after(1, keys=PIN + "#")
    me.after(2, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert ("You: Bye." in caplog.text) is on
    assert ("menu: 'Bye.' -> Command(kind='bye'" in caplog.text) is on


# ---------------------------------------------------------------- interrupting reception
def ring_in(w):
    call = w.tel.ring("sip:me@example.org")
    return call, Caller(call, w.tts, w.stt)


def test_a_digit_during_the_briefing_stops_it_and_picks_that_agent(world):
    w = world
    ag = garden(w)
    call, me = ring_in(w)
    me.after(1, keys=PIN + "#")
    assert until(lambda: len(w.tts.texts) >= 2 and call.playing())     # the briefing plays
    call.press("2")
    res = ag.pickup("Hi, it's garden.")
    me.after(4, "Hello.")
    assert until(lambda: res) and res[0]["status"] == "in_call"
    assert call.stop_count >= 1
    assert w.tts.texts[2] == "Putting you through to garden."
    call.remote_hangup()


def test_a_digit_for_an_agent_that_cannot_come_offers_a_message(world):
    w = world
    garden(w, listener=False)
    call, me = ring_in(w)
    me.after(1, keys=PIN + "#")
    assert until(lambda: len(w.tts.texts) >= 2 and call.playing())
    call.press("1")                                   # api: working, no listener
    me.after(3, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2].startswith("One, api, Claude Code.")
    assert w.tts.texts[2].endswith("Want to leave it a message?")


def test_keyed_numbers_past_nine_end_with_hash_or_a_pause(world):
    w = world
    for i in range(11):
        w.reg.on_event(Event("claude", "start", f"s{i}", cwd=f"/w/p{i}"), "Claude Code")
    call, me = ring_in(w)
    me.after(1, keys=PIN + "#")
    assert until(lambda: len(w.tts.texts) >= 2 and call.playing())
    call.press("11")                                  # two digits: no wait for a third
    me.after(3, keys="1#")
    me.after(4, keys="1")                             # then a pause ends it
    me.after(5, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert [t.split(",")[0] for t in w.tts.texts[2:5]] == ["Eleven", "One", "One"]


def test_a_short_word_interrupts_the_briefing(world):
    w = world
    ag = garden(w)
    call, me = ring_in(w)
    me.after(1, keys=PIN + "#")
    assert until(lambda: len(w.tts.texts) >= 2)
    w.stt.replies.append("Two.")
    with call._cv:                                    # past the echo grace, then a lone 0.4 s "two"
        call._incoming += silence(0.5) + speech(0.4)
    res = ag.pickup("Hi, it's garden.")
    me.after(4, "Hello.")
    assert until(lambda: res) and res[0]["status"] == "in_call"
    assert call.stop_count >= 1
    assert w.tts.texts[2] == "Putting you through to garden."
    call.remote_hangup()


def test_coming_back_says_a_short_line_and_list_reads_it_all(world):
    w = world
    agents(w.reg)
    call, me = ring_in(w)
    me.after(1, keys=PIN + "#")
    me.after(2, "Take me back.")
    me.after(3, "The agents.")
    me.after(4, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[1].startswith("Two agents are running.")
    assert w.tts.texts[2] == "You're back at reception. Say a number, or list."
    assert w.tts.texts[3].startswith("Two agents are running.")


def test_the_short_line_keeps_the_notice_that_an_agent_wanted_you(world):
    w = world
    agents(w.reg)
    call, me = ring_in(w)
    me.after(1)
    res = wish(w, "mcp-c", "Can we talk?", "/w/thesis")
    call.press(PIN + "#")
    me.after(2, "Later.")
    assert until(lambda: res)
    me.after(3, "Take me back.")
    me.after(4, "Bye.")
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[3] == ("You're back at reception. thesis wanted to talk to you. "
                              "Say a number, or list.")


def test_no_to_a_message_goes_back_to_the_menu_and_bye_hangs_up(world):
    w = world
    agents(w.reg)
    call, me = ring_in(w)
    me.after(1, keys=PIN + "#")
    me.after(2, "Two.")
    me.after(3, "No.")                                # at "Want to leave it a message?"
    me.after(4, "No.")                                # at the menu: nothing more
    assert until(lambda: call.state is CallState.ENDED)
    assert w.tts.texts[2].endswith("Want to leave it a message?")
    assert w.tts.texts[3] == "Okay. You're back at reception. Say a number, or list."
    assert w.tts.texts[-1] == "Bye."


def test_menu_replies_get_the_stt_hint_messages_and_live_talk_do_not(world):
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
    assert w.stt.hints == [MENU_HINT, "", "", MENU_HINT]   # pick, yes-to-message, message, bye


def test_live_talk_gets_no_stt_hint(world):
    connected(world)
    assert world.stt.hints == [MENU_HINT, ""]      # "One." picks; the agent's caller is heard plain
