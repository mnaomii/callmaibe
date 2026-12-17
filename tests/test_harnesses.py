import json
from pathlib import Path

import pytest

from callmaibe.harnesses import load, names

FIX = Path(__file__).parent / "fixtures" / "hooks"

# fixture -> (expected kind, needs_you)
EXPECT = {
    "claude": {
        "SessionStart": ("start", False), "UserPromptSubmit": ("prompt", False),
        "PreToolUse-AskUserQuestion": ("ask", True), "PostToolUse": ("tool", False),
        "Notification-permission": ("waiting", True), "Notification-idle": ("waiting", False),
        "Stop": ("stop", False), "SessionEnd": ("end", False)},
    "codex": {
        "SessionStart": ("start", False), "UserPromptSubmit": ("prompt", False),
        "PostToolUse": ("tool", False), "PermissionRequest": ("waiting", True),
        "Stop": ("stop", False), "SessionEnd": ("end", False)},
    "gemini": {
        "SessionStart": ("start", False), "BeforeAgent": ("prompt", False),
        "AfterTool": ("tool", False), "Notification-permission": ("waiting", True),
        "AfterAgent": ("stop", False), "SessionEnd": ("end", False)},
}
CASES = [(h, n, *v) for h, d in EXPECT.items() for n, v in d.items()]


def payload(harness: str, name: str) -> dict:
    return json.loads((FIX / harness / f"{name}.json").read_text("utf-8"))


@pytest.mark.parametrize(("harness", "name", "kind", "needs"), CASES)
def test_fixture(harness, name, kind, needs):
    ev = load(harness).event(payload(harness, name))
    assert ev is not None
    assert (ev.kind, ev.needs_you) == (kind, needs)
    assert ev.session_id
    assert ev.harness == harness


def test_every_fixture_is_listed():
    on_disk = {(p.parent.name, p.stem) for p in FIX.glob("*/*.json")}
    assert on_disk == {(h, n) for h, n, *_ in CASES}


def test_fields_extracted():
    ask = load("claude").event(payload("claude", "PreToolUse-AskUserQuestion"))
    assert (ask.tool_name, ask.question) == ("AskUserQuestion", "Which framework?")
    assert load("claude").event(payload("claude", "Stop")).last_message.startswith("Fixed")
    assert load("gemini").event(payload("gemini", "AfterAgent")).last_message.startswith("Fixed")
    perm = load("codex").event(payload("codex", "PermissionRequest"))
    assert perm.message == "Delete the build folder"


@pytest.mark.parametrize("harness", ["claude", "codex", "gemini"])
@pytest.mark.parametrize("kind", ["prompt", "tool", "stop"])
def test_render(harness, kind):
    text = 'hi "there"'
    out = load(harness).render(kind, text)
    assert isinstance(out, dict)
    assert json.loads(json.dumps(out)) == out
    assert text in json.dumps(out).replace('\\"', '"')


def test_render_unknown_kind_is_none():
    assert load("claude").render("start", "x") is None


def test_unknown_event_is_none():
    assert load("claude").event({"hook_event_name": "Nope", "session_id": "x"}) is None


def test_names_and_unknown():
    assert {"claude", "codex", "gemini"} <= set(names())
    with pytest.raises(ValueError):
        load("nope")
