"""A robot caller phones in over real SIP with real speech, so calling in can be tested end
to end without the user. It replays the first real call (2026-12-17):

    "two" (over the briefing) -> put through to a scripted agent -> talk -> star -> reception
    (a short line) -> "list" (the whole briefing), keypad 2 over it (the agent is busy: the
    phone waits for it) -> "take me back" -> reception (a short line again) ->
    "message for two: hello there" -> bye

The robot is a second pjsua2 account in our Endpoint calling ours on 127.0.0.1 over PCMU at
8 kHz, as the Linphone app did. It keys a test PIN (never the user's), speaks with Kokoro, so
Whisper mis-hears like on a real call, and presses star. The phone side is the real lobby,
CallManager and HTTP API on a temp home and another port (not the user's daemon or SIP
account); the agent is a scripted Claude Code session that uses the hook, listener and
call_pickup endpoints over HTTP. Nothing leaves the machine.

    wsl -e bash -lc 'cd /mnt/c/.../callmaibe && \\
        CALLMAIBE_HOME=/mnt/c/Users/<you>/AppData/Local/callmaibe \\
        ~/.venvs/callmaibe/bin/python -m pytest tests/test_robot_call.py -m slow -s'

CALLMAIBE_HOME only says where the speech models are (read before the test switches to a
temp home). It prints the call transcript and how the menu read each line. Marked slow, sip
and network (the models are a download), so CI's required jobs skip it; the weekly external
job runs it.
"""

import json
import random
import re
import socket
import threading
import time
import urllib.request

import pytest

pytestmark = [pytest.mark.slow, pytest.mark.sip, pytest.mark.network]

PIN = "482915"
SAYS = ("Two.", "Please run the tests.", "List.", "Take me back.",
        "Message for two: hello there.", "Bye.")


def _until(pred, timeout, what):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if (got := pred()) is not None and got is not False:
            return got
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class Recorder:
    """The phone's TTS, keeping each line it was asked to say and whether all of it is made."""

    def __init__(self, tts):
        self.tts, self.said = tts, []                    # [[text, done], ...]

    def synthesize(self, text):
        line = [text, False]
        self.said.append(line)
        try:
            yield from self.tts.synthesize(text)
        finally:
            line[1] = True

    def stop(self):
        self.tts.stop()


def test_robot_calls_in(tmp_path, monkeypatch, caplog):
    pytest.importorskip("pjsua2")
    import pjsua2 as pj

    from callmaibe import paths, pin, stt, tts
    from callmaibe.agents import Registry
    from callmaibe.client import DaemonClient
    from callmaibe.config import Config
    from callmaibe.conversation import CallManager
    from callmaibe.daemon import make_server
    from callmaibe.fillers import Fillers
    from callmaibe.lobby import Lobby
    from callmaibe.policy import Policy
    from callmaibe.telephony.base import CallState
    from callmaibe.telephony.pjsua2 import Pjsua2Call, Pjsua2Telephony, _PjCall

    cfg = Config()
    voice, ear = tts.create(cfg.tts), stt.create(cfg.stt)    # models from the real home
    voice.warmup()
    ear.warmup()
    fillers = Fillers(voice, cfg.tts)
    fillers.render()
    robot_says = {t: b"".join(voice.synthesize(t)) for t in SAYS}

    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    monkeypatch.setenv(cfg.inbound.pin_env, pin.hash_pin(PIN))
    sip_port = random.randint(40000, 59000)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        cfg.daemon.port = s.getsockname()[1]
    cfg.account.uri = f"sip:callmaibe@127.0.0.1:{sip_port}"
    cfg.account.transport = "udp"
    cfg.account.stun = []
    cfg.callee.uri = "sip:robot@127.0.0.1"
    cfg.media.codecs = ["PCMU/8000"]                         # what the Linphone app got
    cfg.conversation.log_transcripts = True
    caplog.set_level("INFO", logger="callmaibe")

    tel = Pjsua2Telephony(cfg, port=sip_port)
    tel.start(reg_wait_s=0)
    phone = Recorder(voice)
    mgr = CallManager(tel, phone, ear, cfg, fillers=fillers)
    policy = Policy(cfg.policy)
    policy.set_inbound(True)
    reg = Registry()
    lobby = Lobby(tel, mgr, reg, policy, cfg)
    lobby.start()
    paths.token_file().write_text("robot-token")
    server = make_server(cfg, mgr, policy, registry=reg, lobby=lobby)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = DaemonClient(cfg)
    accounts, agent = [], {}

    # ------------------------------------------------------------ the scripted agent
    def hook(sid, event, cwd, **extra):
        body = json.dumps({"hook_event_name": event, "session_id": sid, "cwd": cwd, **extra})
        req = urllib.request.Request(f"{client.base}/v1/hooks/claude", data=body.encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()

    def listen():                                            # what its listener hook gets
        return client.listen("claude", {"hook_event_name": "Stop", "session_id": "garden",
                                        "cwd": "/w/garden"}).get("text", "")

    def code(note):
        assert "call_pickup" in note, note
        return re.search(r"code (\w+)", note)[1]

    def garden():
        try:
            note = listen()
            r = agent["pickup1"] = client.pickup("mcp-garden", code(note), "Hi, it's garden. "
                                                 "What's up?")
            agent["say1"] = client.say("mcp-garden", r["call_id"], "Sure, running them now. "
                                       "Anything else?")
            _until(lambda: any("It's busy" in t for t, _ in phone.said), 180, "the busy ring")
            time.sleep(2)                                    # its turn ends, the listener is back
            hook("garden", "Stop", "/w/garden", last_assistant_message="The tests pass.")
            agent["pickup2"] = client.pickup("mcp-garden", code(listen()), "Hello again. The "
                                             "tests pass.")
            hook("garden", "Stop", "/w/garden")
            agent["message"] = listen()
        except Exception as e:                               # noqa: BLE001 - checked below
            agent["error"] = repr(e)

    hook("api", "SessionStart", "/w/api")                    # one: no listener, message only
    hook("garden", "SessionStart", "/w/garden")              # two: a Claude Code session
    threading.Thread(target=garden, daemon=True).start()

    # ------------------------------------------------------------ the robot caller
    call = Pjsua2Call(tel)

    def dial():
        ac = pj.AccountConfig()
        ac.idUri = f"sip:robot@127.0.0.1:{sip_port}"
        ac.mediaConfig.srtpUse = pj.PJMEDIA_SRTP_MANDATORY
        ac.mediaConfig.srtpSecureSignaling = 0
        ac.natConfig.iceEnabled = True
        acc = pj.Account()
        acc.create(ac)
        accounts.append(acc)
        pc = _PjCall(acc, call)
        call._pj = pc
        tel._calls.add(call)
        pc.makeCall(f"sip:callmaibe@127.0.0.1:{sip_port}", pj.CallOpParam(True))

    def press(digits):
        def do():
            prm = pj.CallSendDtmfParam()
            prm.digits = digits
            call._pj.sendDtmf(prm)
        tel._exec(do)

    seen = [0]

    def heard(expect, timeout=120):
        """Wait until the phone has said all of a line with `expect` in it, then a moment."""
        def line():
            for i in range(seen[0], len(phone.said)):
                text, done = phone.said[i]
                if expect.lower() in text.lower() and done:
                    seen[0] = i + 1
                    return text
            return None
        text = _until(line, timeout, f"the phone to say {expect!r}; it said "
                      f"{[t for t, _ in phone.said[seen[0]:]]}")
        _until(lambda: (a := mgr._active) is None or not a.call.playing(), 60, "quiet")
        time.sleep(0.8)                                      # the last frames are on their way
        print(f"phone: {text}")
        return text

    def starts(expect):
        """Wait until the phone has begun a line with `expect` in it, and a moment more: the
        robot then talks (or keys) over it, past the echo grace."""
        def line():
            for i in range(seen[0], len(phone.said)):
                if expect.lower() in phone.said[i][0].lower():
                    seen[0] = i + 1
                    return phone.said[i][0]
            return None
        text = _until(line, 120, f"the phone to begin {expect!r}; it said "
                      f"{[t for t, _ in phone.said[seen[0]:]]}")
        time.sleep(1.2)
        print(f"phone: {text}")
        return text

    def say(text):
        print(f"robot: {text}")
        call.play(robot_says[text])
        _until(lambda: not call.playing(), 30, "the robot to finish")

    try:
        tel._exec(dial)
        assert call.wait_answered(10) is CallState.ACTIVE
        heard("Enter your PIN")
        press(PIN + "#")
        starts("agents are running")
        say("Two.")                                          # over the briefing
        heard("Putting you through to garden.")
        heard("Hi, it's garden.")
        say("Please run the tests.")
        heard("Sure, running them now.")
        press("*")
        back1 = heard("You're back at reception.")
        say("List.")
        starts("agents are running")
        press("2")                                           # over the briefing again
        heard("It's busy")
        heard("Hello again.")
        say("Take me back.")
        back2 = heard("You're back at reception.")
        say("Message for two: hello there.")
        assert "hello there" in heard("Got it, for garden").lower()
        say("Bye.")
        heard("Bye.")
        _until(lambda: call.state is CallState.ENDED, 15, "the hang-up")
        _until(lambda: "message" in agent or "error" in agent, 30, "the message")
    finally:
        for f in sorted(paths.transcripts_dir().glob("*.md")):
            print(f.read_text(encoding="utf-8"))
        print("\n".join(r.getMessage() for r in caplog.records if ": menu: " in r.getMessage()))
        tel._exec(lambda: ([a.shutdown() for a in accounts], accounts.clear()))
        lobby.stop()
        mgr.close()
        server.shutdown()
        server.server_close()
        tel.stop()

    assert "error" not in agent, agent
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert log.count("barge-in after") >= 1                      # "Two." cut the briefing
    assert "keyed 2" in log                                      # so did the keypad
    assert back1 == back2 == "You're back at reception. Say a number, or list."
    assert agent["pickup1"]["status"] == "in_call"
    assert "test" in agent["pickup1"]["user_said"].lower()
    assert agent["say1"]["status"] == "transferred"              # star
    assert agent["pickup2"]["status"] == "transferred"           # "take me back"
    assert "hello there" in agent["message"].lower()
