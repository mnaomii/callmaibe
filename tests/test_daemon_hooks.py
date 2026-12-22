"""The daemon's hook endpoint and session list, as harness HTTP hooks and `callmaibe hook` use them."""

import io
import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from callmaibe import cli, paths
from callmaibe.agents import Registry
from callmaibe.config import Config
from callmaibe.daemon import make_server
from callmaibe.policy import Policy
from tests.test_daemon import TOKEN, FakeManager

FIX = Path(__file__).parent / "fixtures" / "hooks"


def payload(harness, name):
    return json.loads((FIX / harness / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    paths.token_file().write_text(TOKEN)
    cfg = Config()
    reg = Registry()
    server = make_server(cfg, FakeManager(), Policy(cfg.policy), "127.0.0.1", 0, registry=reg)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    def post(path, body, headers=None, raw=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        data = raw if raw is not None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST",
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    cfg.daemon.port = port
    yield post, reg, cfg, port
    server.shutdown()
    server.server_close()


def test_hook_without_token_records_the_session(daemon):
    post, reg, _, _ = daemon
    code, body = post("/v1/hooks/claude", payload("claude", "UserPromptSubmit"))
    assert (code, body) == (200, b"")
    [a] = reg.snapshot()
    assert a.state == "working" and a.label == "Claude Code"


def test_hook_hands_over_a_waiting_message(daemon):
    post, reg, _, _ = daemon
    post("/v1/hooks/claude", payload("claude", "UserPromptSubmit"))
    reg.leave(1, "run the tests again")
    assert post("/v1/hooks/claude", payload("claude", "PostToolUse")) == (200, b"")
    code, body = post("/v1/hooks/claude", payload("claude", "Stop"))
    out = json.loads(body)
    assert code == 200
    assert out["decision"] == "block" and "run the tests again" in out["reason"]
    code, body = post("/v1/hooks/claude", payload("claude", "Stop"))
    assert (code, body) == (200, b"")                    # delivered once


def test_stop_hook_reply_keeps_gemini_going(daemon):
    post, reg, _, _ = daemon
    post("/v1/hooks/gemini", payload("gemini", "BeforeAgent"))
    reg.leave(1, "also update the docs")
    _, body = post("/v1/hooks/gemini", payload("gemini", "AfterAgent"))
    out = json.loads(body)
    assert out["decision"] == "deny" and "also update the docs" in out["reason"]


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Content-Type": "text/plain"},
    {"Host": "evil.example:47823"},
])
def test_browser_like_requests_need_the_token(daemon, headers):
    post, reg, _, _ = daemon
    code, _ = post("/v1/hooks/claude", payload("claude", "UserPromptSubmit"), headers)
    assert code == 401
    assert reg.snapshot() == []
    code, _ = post("/v1/hooks/claude", payload("claude", "UserPromptSubmit"),
                   {**headers, "Authorization": f"Bearer {TOKEN}"})
    assert code == 200


def test_unknown_harness_and_bad_payloads(daemon):
    post, reg, _, _ = daemon
    assert post("/v1/hooks/nope", {"x": 1})[0] == 404
    assert post("/v1/hooks/claude", {"hook_event_name": "Unrelated", "session_id": "s"}) == (200, b"")
    assert post("/v1/hooks/claude", None, raw=b"[1, 2]")[0] == 400
    assert reg.snapshot() == []


def test_sessions_list_needs_the_token(daemon):
    post, _, _, port = daemon
    post("/v1/hooks/claude", payload("claude", "Notification-permission"))
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/sessions")
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(req, timeout=5)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    with urllib.request.urlopen(req, timeout=5) as r:
        data = json.loads(r.read())
    [s] = data["sessions"]
    assert s["number"] == 1 and s["state"] == "needs_you" and s["need"]
    assert data["inbound"] == {"ready": False, "reason": "not supported here"}


def test_hook_command_forwards_and_prints_the_reply(daemon, monkeypatch, capsys):
    post, reg, cfg, _ = daemon
    post("/v1/hooks/codex", payload("codex", "UserPromptSubmit"))
    reg.leave(1, "check the logs")
    raw = json.dumps(payload("codex", "Stop")).encode()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert cli.cmd_hook_harness(cfg, "codex") == 0
    out = json.loads(capsys.readouterr().out)
    assert "check the logs" in json.dumps(out)


def test_hook_command_is_silent_when_the_daemon_is_down(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    cfg = Config()
    cfg.daemon.port = 9                                  # nothing listens there
    raw = json.dumps(payload("claude", "PostToolUse")).encode()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert cli.cmd_hook_harness(cfg, "claude") == 0
    assert capsys.readouterr().out == ""
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"not json")))
    assert cli.cmd_hook_harness(cfg, "claude") == 0


def test_listen_endpoint_and_command(daemon, monkeypatch, capsys):
    post, reg, cfg, _ = daemon
    post("/v1/hooks/claude", payload("claude", "Stop"))
    reg.leave(1, "check the build")
    raw = json.dumps(payload("claude", "Stop")).encode()
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert cli.cmd_hook_listen(cfg, "claude") == 2
    err = capsys.readouterr().err
    assert "left by phone through callmaibe" in err and '"check the build"' in err
    assert post("/v1/hooks/claude", payload("claude", "Stop")) == (200, b"")   # once
    assert post("/v1/listen/claude", payload("claude", "Stop"),
                {"Origin": "https://evil.example"})[0] == 401
    got = []
    t = threading.Thread(target=lambda: got.append(post("/v1/listen/claude",
                                                        payload("claude", "Stop"))))
    t.start()
    key = "claude:" + payload("claude", "Stop")["session_id"]
    while not reg.listening(key):
        time.sleep(0.01)
    post("/v1/hooks/claude", payload("claude", "SessionEnd"))     # the listener gets nothing
    t.join(5)
    assert got == [(200, b"{}")]


def test_listener_waits_out_a_daemon_restart(daemon, monkeypatch, capsys):
    post, reg, cfg, _ = daemon
    post("/v1/hooks/claude", payload("claude", "Stop"))
    reg.leave(1, "check the build")
    real, tries, waits = cli.DaemonClient.listen, [], []

    def restarting(self, harness, data):
        tries.append(1)
        if len(tries) <= 5:                                      # the daemon is away
            raise cli.DaemonError("daemon unreachable") from ConnectionRefusedError()
        return real(self, harness, data)
    monkeypatch.setattr(cli.DaemonClient, "listen", restarting)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(
        json.dumps(payload("claude", "Stop")).encode())))
    assert cli.cmd_hook_listen(cfg, "claude", sleep=waits.append) == 2
    assert waits == [1, 2, 4, 8, 10]
    assert '"check the build"' in capsys.readouterr().err


def test_listener_gives_up_when_refused_or_out_of_time(daemon, monkeypatch, capsys):
    _, _, cfg, _ = daemon
    stdin = json.dumps(payload("claude", "Stop")).encode()
    waits = []
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin)))
    assert cli.cmd_hook_listen(cfg, "nope", sleep=waits.append) == 0     # HTTP 404: no retry
    assert waits == []
    cfg.daemon.port = 9                                          # never comes back
    monkeypatch.setattr(cli, "LISTEN_TIMEOUT_S", 30)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin)))
    assert cli.cmd_hook_listen(cfg, "claude", sleep=waits.append) == 0
    assert waits == [1, 2, 4, 8, 10]
    assert capsys.readouterr().err == ""


def test_session_start_starts_a_missing_daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    cfg = Config()
    cfg.daemon.port = 9
    spawned = []
    monkeypatch.setattr(cli.DaemonClient, "spawn", lambda self: spawned.append(1))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(
        json.dumps(payload("claude", "SessionStart")).encode())))
    assert cli.cmd_hook_harness(cfg, "claude") == 0
    assert spawned == [1]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows creation flags")
def test_spawn_keeps_the_daemon_windowless(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    cfg = Config()
    cfg.daemon.runner = "native"    # no WSL command, no keyring read
    calls = []
    monkeypatch.setattr("callmaibe.client.subprocess.Popen",
                        lambda *a, **kw: calls.append(kw))
    cli.DaemonClient(cfg).spawn()
    flags = calls[0]["creationflags"]
    assert flags & subprocess.CREATE_NO_WINDOW
    assert not flags & subprocess.DETACHED_PROCESS
