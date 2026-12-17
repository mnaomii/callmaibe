import json
import threading
import time
from pathlib import Path

import pytest

from callmaibe.agents import DONE, KEEP_ENDED_S, NEEDS_YOU, READY, TTL_S, WORKING, Registry
from callmaibe.harnesses import Event, load

FIX = Path(__file__).parent / "fixtures" / "hooks"


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def reg(tmp_path):
    clock = Clock()
    r = Registry(tmp_path / "agents.json", clock=clock)
    r.clock = clock
    return r


def ev(kind, sid="s1", **kw):
    return Event("claude", kind, sid, **kw)


def fixture_event(harness, name, **override):
    payload = json.loads((FIX / harness / f"{name}.json").read_text(encoding="utf-8"))
    payload.update(override)
    return load(harness).event(payload)


def test_numbers_are_stable_and_reused(reg):
    for sid in ("a", "b", "c"):
        reg.on_event(ev("start", sid, cwd=f"/w/{sid}"), "Claude Code")
    assert [(a.number, a.name) for a in sorted(reg.snapshot(), key=lambda a: a.number)] == \
        [(1, "a"), (2, "b"), (3, "c")]
    reg.on_event(ev("end", "b"), "Claude Code")
    reg.on_event(ev("prompt", "a", prompt="go"), "Claude Code")     # a keeps its number
    reg.on_event(ev("start", "d"), "Claude Code")
    assert {a.session_id: a.number for a in reg.snapshot()} == {"a": 1, "c": 3, "d": 2}


def test_states_from_events(reg):
    label = "Claude Code"
    reg.on_event(ev("start", cwd="/home/me/thesis"), label)
    assert reg.snapshot()[0].state == READY
    reg.on_event(ev("prompt", prompt="Make the chart  readable"), label)
    a = reg.snapshot()[0]
    assert (a.state, a.prompt, a.name) == (WORKING, "Make the chart readable", "thesis")
    reg.on_event(ev("waiting", message="Claude needs your permission to use Bash",
                    needs_you=True), label)
    assert (reg.snapshot()[0].state, reg.snapshot()[0].need) == (
        NEEDS_YOU, "Claude needs your permission to use Bash")
    reg.on_event(ev("waiting", notification_type="idle_prompt"), label)   # not a need
    assert reg.snapshot()[0].state == NEEDS_YOU
    reg.on_event(ev("tool"), label)                                        # they answered it
    assert (reg.snapshot()[0].state, reg.snapshot()[0].need) == (WORKING, "")
    reg.on_event(ev("ask", question="Log scale?", needs_you=True), label)
    assert reg.snapshot()[0].need == "Log scale?"
    reg.on_event(ev("stop", last_message="Done. Should I use log scale?"), label)
    a = reg.snapshot()[0]
    assert (a.state, a.last, a.need) == (DONE, "Done. Should I use log scale?", "")


def test_call_switch_prompt_does_not_count_as_work(reg):
    reg.on_event(ev("stop"), "Claude Code")
    reg.on_event(ev("prompt", prompt="/call on"), "Claude Code")
    assert reg.snapshot()[0].state == DONE


def test_message_goes_out_once_at_the_end_of_the_turn(reg):
    reg.on_event(ev("prompt", prompt="x"), "Claude Code")
    assert reg.leave(1, "run the tests again").inbox[0]["text"] == "run the tests again"
    assert reg.leave(9, "nobody") is None
    assert reg.on_event(ev("ask", needs_you=True), "Claude Code") is None   # can't carry text
    assert reg.on_event(ev("tool"), "Claude Code") is None    # would read as tool output
    text = reg.on_event(ev("stop"), "Claude Code")
    assert '"run the tests again"' in text and "phoned in" in text
    assert reg.on_event(ev("stop"), "Claude Code") is None
    assert reg.snapshot()[0].inbox == []


def test_message_at_stop_keeps_the_agent_working(reg):
    reg.on_event(ev("prompt", prompt="x"), "Claude Code")
    reg.leave(1, "one")
    reg.leave(1, "two")
    text = reg.on_event(ev("stop", last_message="All done."), "Claude Code")
    assert "messages" in text and '"one"' in text and '"two"' in text
    assert reg.snapshot()[0].state == WORKING


def test_message_for_an_idle_session_waits_for_the_next_prompt(reg):
    reg.on_event(ev("stop"), "Claude Code")
    reg.leave(1, "hello")
    assert reg.on_event(ev("start"), "Claude Code") is None
    assert "hello" in reg.on_event(ev("prompt", prompt="next"), "Claude Code")


def test_snapshot_puts_who_needs_you_first(reg):
    label = "Claude Code"
    reg.on_event(ev("prompt", "w", prompt="x"), label)
    reg.clock.t += 1
    reg.on_event(ev("stop", "d"), label)
    reg.clock.t += 1
    reg.on_event(ev("waiting", "n", needs_you=True, message="perm"), label)
    reg.on_event(ev("start", "r"), label)
    assert [a.session_id for a in reg.snapshot()] == ["n", "d", "w", "r"]


def test_survives_a_restart_and_expires(tmp_path):
    clock = Clock()
    r = Registry(tmp_path / "agents.json", clock=clock)
    r.on_event(ev("prompt", prompt="x", cwd="/w/thesis"), "Claude Code")
    r.leave(1, "keep me")
    r2 = Registry(tmp_path / "agents.json", clock=clock)
    a = r2.snapshot()[0]
    assert (a.number, a.name, a.state, a.inbox[0]["text"]) == (1, "thesis", WORKING, "keep me")
    clock.t += TTL_S + 1
    assert r2.snapshot() == []


def test_end_of_session_removes_it(reg):
    reg.on_event(ev("start"), "Claude Code")
    reg.on_event(ev("end"), "Claude Code")
    assert reg.snapshot() == []
    assert reg.on_event(ev("end", "never-seen"), "Claude Code") is None


@pytest.mark.parametrize("harness,name,state", [
    ("claude", "UserPromptSubmit", WORKING),
    ("claude", "Notification-permission", NEEDS_YOU),
    ("claude", "PreToolUse-AskUserQuestion", NEEDS_YOU),
    ("claude", "Stop", DONE),
    ("codex", "PermissionRequest", NEEDS_YOU),
    ("codex", "Stop", DONE),
    ("gemini", "Notification-permission", NEEDS_YOU),
    ("gemini", "AfterAgent", DONE),
])
def test_real_payloads(reg, harness, name, state):
    e = fixture_event(harness, name)
    reg.on_event(e, load(harness).label)
    a = reg.snapshot()[0]
    assert a.state == state
    if state == NEEDS_YOU:
        assert a.need or harness == "codex"      # Codex may send no description


def listener(reg, key="claude:s1", **kw):
    """Start reg.listen on a thread; returns a dict that gets the result under "text"."""
    out = {}
    t = threading.Thread(target=lambda: out.update(text=reg.listen(key, **kw)), daemon=True)
    t.start()
    out["thread"] = t
    return out


def wait_listening(reg, key="claude:s1"):
    for _ in range(200):
        if reg.listening(key):
            return
        time.sleep(0.01)
    raise AssertionError("no listener")


def test_listener_takes_the_message_at_once_and_only_once(reg):
    reg.on_event(ev("stop"), "Claude Code")                  # idle
    lst = listener(reg)
    wait_listening(reg)
    reg.leave(1, "wake up")
    lst["thread"].join(5)
    assert '"wake up"' in lst["text"]
    assert reg.snapshot()[0].state == WORKING and reg.snapshot()[0].inbox == []
    assert not reg.listening("claude:s1")
    assert reg.on_event(ev("stop"), "Claude Code") is None    # not delivered twice


def test_newest_listener_wins(reg):
    reg.on_event(ev("start"), "Claude Code")
    old = listener(reg)
    wait_listening(reg)
    new = listener(reg)
    old["thread"].join(5)
    assert old["text"] is None and not old["thread"].is_alive()
    reg.leave(1, "hi")
    new["thread"].join(5)
    assert '"hi"' in new["text"]


def test_waiting_message_goes_to_a_new_listener(reg):
    reg.on_event(ev("prompt", prompt="x"), "Claude Code")
    reg.leave(1, "queued")
    assert '"queued"' in reg.listen("claude:s1", timeout=1)


def test_dead_listener_leaves_the_message_for_the_hooks(reg):
    reg.on_event(ev("prompt", prompt="x"), "Claude Code")
    reg.leave(1, "keep me")
    assert reg.listen("claude:s1", timeout=1, alive=lambda: False) is None
    assert not reg.listening("claude:s1")
    assert '"keep me"' in reg.on_event(ev("stop"), "Claude Code")


def test_listener_times_out_and_ends_with_the_session(reg):
    reg.on_event(ev("start"), "Claude Code")
    assert reg.listen("claude:s1", timeout=0.05) is None
    lst = listener(reg)
    wait_listening(reg)
    reg.on_event(ev("end"), "Claude Code")
    lst["thread"].join(5)
    assert lst["text"] is None


def test_harness_injected_prompt_is_not_the_topic(reg):
    reg.on_event(ev("prompt", prompt="Fix the chart"), "Claude Code")
    reg.on_event(ev("stop"), "Claude Code")
    reg.on_event(ev("prompt", prompt="<task-notification> <task-id>b1z10j4so</task-id>"),
                 "Claude Code")
    a = reg.snapshot()[0]
    assert (a.prompt, a.state) == ("Fix the chart", WORKING)


def test_attribute_tags_are_not_the_topic_either(reg):
    reg.on_event(ev("prompt", prompt="Fix the chart"), "Claude Code")
    reg.on_event(ev("prompt", prompt='<agent-message from="two">done</agent-message>'), "Claude Code")
    reg.on_event(ev("prompt", prompt="<3 this chart, make it blue"), "Claude Code")
    assert reg.snapshot()[0].prompt == "<3 this chart, make it blue"
    reg.on_event(ev("prompt", prompt='<task-notification id="1">x'), "Claude Code")
    assert reg.snapshot()[0].prompt == "<3 this chart, make it blue"


@pytest.mark.parametrize("cwd", ["C:\\Users\\nao\\Desktop\\etc\\callmaibe", "C:\\w\\callmaibe\\",
                                 "/mnt/c/w/callmaibe", "/mnt/c/w/callmaibe/"])
def test_name_is_the_last_folder_whatever_the_slashes(reg, cwd):
    reg.on_event(ev("start", cwd=cwd), "Claude Code")
    assert reg.snapshot()[0].name == "callmaibe"


def test_ring_waits_for_the_next_listener_until_taken_back(reg):
    assert not reg.ring("claude:s1", "pick up")              # no such session
    reg.on_event(ev("stop"), "Claude Code")
    assert not reg.snapshot()[0].listener
    reg.leave(1, "a message")
    lst = listener(reg)
    lst["thread"].join(5)
    assert '"a message"' in lst["text"]                      # the listener is used up
    assert reg.snapshot()[0].listener and not reg.listening("claude:s1")
    assert reg.ring("claude:s1", "pick up")                  # busy: it waits for the next one
    lst = listener(reg)                                      # the end of its turn
    lst["thread"].join(5)
    assert lst["text"] == "pick up"
    assert reg.listen("claude:s1", timeout=0.05) is None     # not delivered twice
    assert reg.ring("claude:s1", "pick up")
    reg.unring("claude:s1")                                  # the caller gave up
    assert reg.listen("claude:s1", timeout=0.05) is None


def test_messages_wait_for_a_resumed_session(reg, tmp_path):
    reg.on_event(ev("prompt", prompt="x"), "Claude Code")
    reg.leave(1, "keep me")
    reg.on_event(ev("end"), "Claude Code")                   # /exit, then claude --resume
    assert reg.snapshot() == []
    again = Registry(tmp_path / "agents.json", clock=reg.clock)   # survives a daemon restart
    lst = listener(again)                                    # its SessionStart listener...
    wait_listening(again)
    again.on_event(ev("start"), "Claude Code")               # ...and the event, either order
    lst["thread"].join(5)
    assert '"keep me"' in lst["text"]
    again.leave(1, "and me")
    again.on_event(ev("end"), "Claude Code")
    reg.clock.t += KEEP_ENDED_S + 1                          # too late
    again.on_event(ev("start"), "Claude Code")
    assert again.snapshot()[0].inbox == []
