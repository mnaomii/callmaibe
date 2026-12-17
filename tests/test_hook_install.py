import json

import pytest

from callmaibe import hook_install as hi

SETTINGS = {"claude": ".claude/settings.json", "codex": ".codex/hooks.json",
            "gemini": ".gemini/settings.json"}


def read(home, h):
    return json.loads((home / SETTINGS[h]).read_text("utf-8"))


@pytest.mark.parametrize("h", SETTINGS)
def test_install_empty_and_idempotent(tmp_path, h):
    assert not hi.installed(h, home=tmp_path)
    hi.install(h, home=tmp_path)
    assert hi.installed(h, home=tmp_path)
    before = (tmp_path / SETTINGS[h]).read_text()
    assert "already up to date" in hi.install(h, home=tmp_path)[0]
    assert (tmp_path / SETTINGS[h]).read_text() == before
    assert not list((tmp_path / SETTINGS[h]).parent.glob("*.bak-*"))


def test_claude_shape(tmp_path):
    hi.install("claude", home=tmp_path, port=1234, exe="cm")
    hooks = read(tmp_path, "claude")["hooks"]
    listen = {"type": "command", "command": "cm hook --harness claude --listen",
              "async": True, "asyncRewake": True, "timeout": 86400}
    assert hooks["SessionStart"] == [{"hooks": [
        {"type": "command", "command": "cm hook --harness claude", "timeout": 10}, listen]}]
    assert hooks["Stop"] == [{"hooks": [
        {"type": "http", "url": "http://127.0.0.1:1234/v1/hooks/claude", "timeout": 5}, listen]}]
    assert hooks["PreToolUse"][0]["matcher"] == "AskUserQuestion"
    assert set(hooks) == {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                          "Notification", "Stop", "SessionEnd"}


def test_gemini_timeout_is_ms(tmp_path):
    hi.install("gemini", home=tmp_path)
    assert read(tmp_path, "gemini")["hooks"]["AfterAgent"][0]["hooks"][0]["timeout"] == 10000


def test_merge_keeps_user_settings_and_remove_restores(tmp_path):
    p = tmp_path / SETTINGS["claude"]
    p.parent.mkdir(parents=True)
    mine = {"type": "command", "command": "echo hi"}
    orig = {"model": "opus", "hooks": {
        "Stop": [{"hooks": [mine]}], "PreToolUse": [{"matcher": "Bash", "hooks": [mine]}]}}
    p.write_text(json.dumps(orig))
    hi.install("claude", home=tmp_path)
    data = read(tmp_path, "claude")
    assert data["model"] == "opus"
    assert data["hooks"]["Stop"][0] == {"hooks": [mine]}
    assert len(data["hooks"]["Stop"]) == 2
    assert len(list(p.parent.glob("settings.json.bak-*"))) == 1
    hi.remove("claude", home=tmp_path)
    assert read(tmp_path, "claude") == orig
    assert not hi.installed("claude", home=tmp_path)


def test_changed_port_updates_in_place(tmp_path):
    hi.install("claude", home=tmp_path, port=1)
    hi.install("claude", home=tmp_path, port=2)
    stop = read(tmp_path, "claude")["hooks"]["Stop"]
    assert len(stop) == 1 and ":2/v1/hooks/claude" in stop[0]["hooks"][0]["url"]


def test_remove_keeps_user_hook_sharing_a_group(tmp_path):
    p = tmp_path / SETTINGS["gemini"]
    p.parent.mkdir(parents=True)
    mine = {"type": "command", "command": "echo hi"}
    ours = {"type": "command", "command": "callmaibe hook --harness gemini"}
    p.write_text(json.dumps({"hooks": {"AfterAgent": [{"hooks": [mine, ours]}]}}))
    hi.remove("gemini", home=tmp_path)
    assert read(tmp_path, "gemini") == {"hooks": {"AfterAgent": [{"hooks": [mine]}]}}


def test_remove_deletes_file_we_created(tmp_path):
    hi.install("codex", home=tmp_path)
    hi.remove("codex", home=tmp_path)
    assert not (tmp_path / SETTINGS["codex"]).exists()


def test_dry_run_writes_nothing(tmp_path):
    lines = hi.install("claude", home=tmp_path, dry=True)
    assert "would change" in lines[0]
    assert not (tmp_path / ".claude").exists()
    hi.install("claude", home=tmp_path)
    before = (tmp_path / SETTINGS["claude"]).read_text()
    hi.remove("claude", home=tmp_path, dry=True)
    assert (tmp_path / SETTINGS["claude"]).read_text() == before


def test_bad_json_left_alone(tmp_path):
    p = tmp_path / SETTINGS["claude"]
    p.parent.mkdir(parents=True)
    p.write_text("{nope")
    assert hi.install("claude", home=tmp_path)[0].startswith("!")
    assert p.read_text() == "{nope"


def test_unknown_harness(tmp_path):
    with pytest.raises(ValueError):
        hi.install("nope", home=tmp_path)


def test_reinstall_adds_the_listener_to_an_older_install(tmp_path):
    p = tmp_path / SETTINGS["claude"]
    p.parent.mkdir(parents=True)
    mine = {"type": "command", "command": "echo hi"}
    old = {"type": "http", "url": "http://127.0.0.1:47823/v1/hooks/claude", "timeout": 5}
    p.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [old, mine]}]}}))
    assert "updated Stop" in hi.install("claude", home=tmp_path)
    stop = read(tmp_path, "claude")["hooks"]["Stop"][0]["hooks"]
    assert stop[0] == old and stop[1]["command"].endswith("--listen") and stop[2] == mine
