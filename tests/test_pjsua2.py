"""pjsua2 backend on Linux/WSL. Run with: pytest -m sip tests/test_pjsua2.py

Needs the pjsua2-python wheel. The test marked `network` also needs sip.linphone.org.
"""

import math
import socket
import struct
import time
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.sip
pytest.importorskip("pjsua2")

from callmaibe import paths
from callmaibe.audio import FRAME_BYTES, SAMPLE_RATE
from callmaibe.config import Config
from callmaibe.telephony import create
from callmaibe.telephony import pjsua2 as backend
from callmaibe.telephony.pjsua2 import Pjsua2Call, Pjsua2Telephony, _ca_file


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    return tmp_path


def offline_cfg() -> Config:
    cfg = Config()
    cfg.account.uri = ""
    cfg.account.transport = "udp"
    cfg.account.stun = []
    return cfg


def test_start_stop_twice_without_account(home):
    for _ in range(2):                       # the Endpoint singleton must be re-creatable
        tel = create(offline_cfg())
        assert isinstance(tel, Pjsua2Telephony)
        tel.start()
        assert not tel.registered
        with pytest.raises(RuntimeError, match="no SIP account"):
            tel.dial("sip:someone@example.org")
        tel.stop()
        tel.stop()                           # idempotent
    assert (paths.logs_dir() / "pjsip.log").exists()


def test_ca_file_uses_the_configured_bundle(tmp_path):
    ca = tmp_path / "ca.pem"
    ca.write_text("pem")
    assert _ca_file(str(ca)) == str(ca)


def test_ca_file_missing_configured_bundle_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        _ca_file(str(tmp_path / "missing.pem"))


def test_ca_file_falls_back_to_a_known_system_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle.crt"
    bundle.write_text("pem")
    monkeypatch.setattr(backend.ssl, "get_default_verify_paths",
                        lambda: SimpleNamespace(openssl_cafile=str(tmp_path / "absent.pem")))
    monkeypatch.setattr(backend, "_CA_FILES", (str(tmp_path / "also-absent.crt"), str(bundle)))
    assert _ca_file("") == str(bundle)


def test_tls_without_a_ca_bundle_fails_closed(home, monkeypatch):
    monkeypatch.setattr(backend.ssl, "get_default_verify_paths",
                        lambda: SimpleNamespace(openssl_cafile=""))
    monkeypatch.setattr(backend, "_CA_FILES", ())
    cfg = offline_cfg()
    cfg.account.transport = "tls"
    tel = Pjsua2Telephony(cfg)
    with pytest.raises(ValueError, match="no CA bundle"):
        tel.start()
    cfg.account.tls_verify = False                 # the explicit opt-out still starts
    tel = Pjsua2Telephony(cfg)
    tel.start()
    tel.stop()


@pytest.mark.network
def test_tls_rejects_a_certificate_issued_for_another_name(home, monkeypatch):
    # Same server, reached by IP: the certificate is valid but names sip.linphone.org,
    # so a name check must refuse it before any REGISTER answer can arrive.
    monkeypatch.setenv("CALLMAIBE_SIP_PASSWORD", "definitely-wrong")
    cfg = Config()
    cfg.account.uri = f"sip:callmaibe-nonexistent-test-user@{socket.gethostbyname('sip.linphone.org')}"
    cfg.account.transport = "tls"
    tel = Pjsua2Telephony(cfg)
    tel.start(reg_wait_s=0)
    try:
        code = tel.wait_registration(30)
        assert code is not None, "no REGISTER outcome within 30 s"
        assert "ECERTVERIF" in tel.last_reg_reason, (code, tel.last_reg_reason)
        assert not tel.registered
    finally:
        tel.stop()


@pytest.mark.network
def test_tls_registration_with_fake_credentials_is_rejected(home, monkeypatch):
    # Runs with certificate checking on (the default), so a 4xx also proves the check passes.
    monkeypatch.setenv("CALLMAIBE_SIP_PASSWORD", "definitely-wrong")
    cfg = Config()
    cfg.account.uri = "sip:callmaibe-nonexistent-test-user@sip.linphone.org"
    cfg.account.transport = "tls"
    tel = Pjsua2Telephony(cfg)
    tel.start(reg_wait_s=0)
    try:
        code = tel.wait_registration(30)
        # 4xx from the server proves the TLS handshake worked; pjsip's own
        # transport/timeout failures show up as 408/5xx instead.
        assert code is not None, "no REGISTER answer within 30 s"
        assert 400 <= code < 500 and code != 408, (code, tel.last_reg_reason)
        assert not tel.registered
    finally:
        tel.stop()
    log = (paths.logs_dir() / "pjsip.log").read_text(errors="replace")
    assert "REGISTER sip:sip.linphone.org;transport=tls" in log


def rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    return math.sqrt(sum(s * s for s in struct.unpack(f"<{n}h", pcm[:n * 2])) / max(n, 1))


def sine(seconds: float, hz: float = 440) -> bytes:
    n = int(SAMPLE_RATE * seconds)
    return struct.pack(f"<{n}h", *(int(8000 * math.sin(2 * math.pi * hz * i / SAMPLE_RATE))
                                   for i in range(n)))


@pytest.fixture
def loopback(home):
    """Our backend plus a second, answering account in the same Endpoint, on 127.0.0.1.

    A real SIP call (INVITE, SDP with SRTP-SDES, ICE host candidates, G.722, RTP over
    loopback) without any external account.
    """
    import random

    import pjsua2 as pj

    from callmaibe.telephony.pjsua2 import _PjCall

    port = random.randint(40000, 59000)
    cfg = Config()
    cfg.account.uri = f"sip:callmaibe@127.0.0.1:{port}"
    cfg.account.transport = "udp"
    cfg.account.stun = []
    tel = Pjsua2Telephony(cfg, port=port)
    tel.start(reg_wait_s=0)
    state = {"code": 200, "peers": [], "acc": []}

    class Answerer(pj.Account):
        def onIncomingCall(self, prm):
            w = Pjsua2Call(tel)
            c = _PjCall(self, w, prm.callId)
            w._pj = c
            tel._calls.add(w)
            state["peers"].append(w)
            op = pj.CallOpParam()
            op.statusCode = state["code"]
            c.answer(op)

    def make_peer():
        ac = pj.AccountConfig()
        ac.idUri = f"sip:peer@127.0.0.1:{port}"
        ac.mediaConfig.srtpUse = pj.PJMEDIA_SRTP_MANDATORY
        ac.mediaConfig.srtpSecureSignaling = 0     # plain UDP signalling in this test
        ac.natConfig.iceEnabled = True
        a = Answerer()
        a.create(ac)
        state["acc"].append(a)

    tel._exec(make_peer)
    state["uri"] = f"sip:peer@127.0.0.1:{port}"
    yield tel, state
    tel._exec(lambda: (state["acc"][0].shutdown(), state["acc"].clear()))
    tel.stop()


def test_loopback_call_audio_both_ways_and_remote_hangup(loopback, caplog):
    import logging

    from callmaibe.telephony.base import CallState, EndReason

    caplog.set_level(logging.INFO, logger="callmaibe")
    tel, st = loopback
    call = tel.dial(st["uri"])
    assert call.wait_answered(10) is CallState.ACTIVE
    peer = st["peers"][0]
    assert peer.wait_answered(5) is CallState.ACTIVE    # callee is CONFIRMED once the ACK lands
    tone = sine(1.0)
    call.play(tone)
    peer.play(sine(1.0, 600))
    got_peer, got_call = bytearray(), bytearray()
    end = time.monotonic() + 2.5
    while time.monotonic() < end:
        for src, dst in ((peer, got_peer), (call, got_call)):
            f = src.read(0.02)
            if f:
                dst += f
    assert rms(bytes(got_peer)) > 1000, "caller audio did not reach the peer"
    assert rms(bytes(got_call)) > 1000, "peer audio did not reach the caller"
    assert "media active" in caplog.text and "RTP_SAVP" in caplog.text
    peer.hangup()
    deadline = time.monotonic() + 5
    while call.state is not CallState.ENDED and time.monotonic() < deadline:
        time.sleep(0.05)
    assert call.end_reason is EndReason.REMOTE_HANGUP
    assert call.read(0.1) is None


@pytest.mark.parametrize("code,reason", [(603, "declined"), (486, "busy")])
def test_loopback_rejected_call_maps_end_reason(loopback, code, reason):
    from callmaibe.telephony.base import CallState

    tel, st = loopback
    st["code"] = code
    call = tel.dial(st["uri"])
    assert call.wait_answered(10) is CallState.ENDED
    assert str(call.end_reason) == reason
    assert call.end_detail.startswith(str(code))


def test_loopback_ring_timeout_is_no_answer(loopback):
    from callmaibe.telephony.base import CallState, EndReason

    tel, st = loopback
    st["code"] = 180                      # ring forever
    call = tel.dial(st["uri"])
    assert call.wait_answered(1.0) is CallState.ENDED
    assert call.end_reason is EndReason.NO_ANSWER
    time.sleep(0.5)                       # CANCEL / 487 must not overwrite the reason
    assert call.end_reason is EndReason.NO_ANSWER


def test_audio_media_port_round_trip(home):
    """play() -> our port -> conference bridge -> our other port -> read(), no peer needed."""
    tel = Pjsua2Telephony(offline_cfg())
    tel.start()
    try:
        src, dst = Pjsua2Call(tel), Pjsua2Call(tel)

        def connect():
            src._attach_port().startTransmit(dst._attach_port())

        tel._exec(connect)
        n = SAMPLE_RATE // 2
        tone = struct.pack(f"<{n}h", *(int(8000 * math.sin(2 * math.pi * 440 * i / SAMPLE_RATE))
                                       for i in range(n)))
        src.play(tone)
        got = bytearray()
        end = time.monotonic() + 2.0
        while time.monotonic() < end and (src.playing() or len(got) < len(tone) + 20 * FRAME_BYTES):
            frame = dst.read(0.1)
            if frame is not None:
                assert len(frame) == FRAME_BYTES
                got += frame
        assert not src.playing()
        start = bytes(got).find(tone[:FRAME_BYTES])
        assert start >= 0 and start % 2 == 0, "tone did not come through the bridge"
        assert bytes(got[start:start + len(tone)]) == tone
    finally:
        tel._exec(lambda: (src._release(), dst._release()))
        tel.stop()


# --------------------------------------------------------------------------- inbound calls
ROBOT = "robot@127.0.0.1"


@pytest.fixture
def robot(home):
    """Our backend taking calls, plus robot callers in the same Endpoint, on 127.0.0.1.

    robot.dial() calls our account like a softphone would: INVITE with an SDP offer,
    SRTP-SDES by default, ICE host candidates, then audio and keypad presses.
    """
    import random

    import pjsua2 as pj

    from callmaibe.telephony.pjsua2 import _PjCall

    port = random.randint(40000, 59000)
    cfg = Config()
    cfg.account.uri = f"sip:callmaibe@127.0.0.1:{port}"
    cfg.account.transport = "udp"
    cfg.account.stun = []
    tel = Pjsua2Telephony(cfg, port=port)
    tel.start(reg_wait_s=0)
    accounts = []

    class Robot:
        def dial(self, name="robot", srtp=pj.PJMEDIA_SRTP_MANDATORY, avpf=False) -> Pjsua2Call:
            call = Pjsua2Call(tel)

            def do():
                ac = pj.AccountConfig()
                ac.idUri = f"sip:{name}@127.0.0.1:{port}"
                ac.mediaConfig.srtpUse = srtp
                ac.mediaConfig.srtpSecureSignaling = 0     # plain UDP signalling in this test
                ac.natConfig.iceEnabled = True
                if avpf:                                   # offer RTP/SAVPF, as some softphones do
                    fb = ac.mediaConfig.rtcpFbConfig
                    fb.dontUseAvpf = False
                    cap = pj.RtcpFbCap()
                    cap.codecId, cap.type = "*", pj.PJMEDIA_RTCP_FB_NACK
                    caps = pj.RtcpFbCapVector()
                    caps.append(cap)
                    fb.caps = caps
                acc = pj.Account()
                acc.create(ac)
                accounts.append(acc)
                pc = _PjCall(acc, call)
                call._pj = pc
                tel._calls.add(call)
                pc.makeCall(f"sip:callmaibe@127.0.0.1:{port}", pj.CallOpParam(True))

            tel._exec(do)
            return call

        def press(self, call: Pjsua2Call, digits: str, method: int = pj.PJSUA_DTMF_METHOD_RFC2833):
            def do():
                prm = pj.CallSendDtmfParam()
                prm.digits = digits
                prm.method = method
                call._pj.sendDtmf(prm)

            tel._exec(do)

    yield tel, Robot()
    tel._exec(lambda: ([a.shutdown() for a in accounts], accounts.clear()))
    tel.stop()


def wait_ended(call, timeout_s=5.0):
    from callmaibe.telephony.base import CallState

    deadline = time.monotonic() + timeout_s
    while call.state is not CallState.ENDED and time.monotonic() < deadline:
        time.sleep(0.05)
    return call.state


def hear(call, seconds) -> bytes:
    got = bytearray()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        f = call.read(0.02)
        if f:
            got += f
    return bytes(got)


def test_inbound_is_refused_as_busy_until_enabled(robot):
    from callmaibe.telephony.base import CallState, EndReason

    tel, rb = robot
    call = rb.dial()
    assert wait_ended(call) is CallState.ENDED
    assert call.end_reason is EndReason.BUSY, call.end_detail
    assert tel.wait_incoming(0.2) is None


def test_inbound_unknown_caller_is_refused_before_ringing(robot):
    from callmaibe.telephony.base import CallState

    tel, rb = robot
    tel.set_inbound(lambda who: who == ROBOT)
    call = rb.dial(name="stranger")
    assert wait_ended(call) is CallState.ENDED
    assert call.end_detail.startswith("403"), call.end_detail
    assert tel.wait_incoming(0.2) is None
    log = (paths.logs_dir() / "pjsip.log").read_text(errors="replace")
    assert "180 Ringing" not in log


@pytest.mark.parametrize("method", ["rfc4733", "sip_info"])
def test_inbound_answer_hello_and_keypad(robot, caplog, method):
    import logging

    import pjsua2 as pj

    from callmaibe.telephony.base import CallState, EndReason

    caplog.set_level(logging.INFO, logger="callmaibe")
    tel, rb = robot
    tel.set_inbound(lambda who: who == ROBOT)
    out = rb.dial()
    call = tel.wait_incoming(5)
    assert call is not None and call.incoming
    assert call.caller == ROBOT
    assert call.state is CallState.RINGING
    deadline = time.monotonic() + 3
    while out.state is not CallState.RINGING and time.monotonic() < deadline:
        time.sleep(0.02)
    assert out.state is CallState.RINGING            # the caller hears ringback

    call.answer()
    assert call.wait_answered(5) is CallState.ACTIVE
    assert out.wait_answered(5) is CallState.ACTIVE
    call.play(sine(1.0))                             # the "hello"
    assert rms(hear(out, 1.5)) > 1000, "the caller did not hear us"
    assert "RTP_SAVP" in caplog.text                 # SRTP, as with outgoing calls

    m = {"rfc4733": pj.PJSUA_DTMF_METHOD_RFC2833, "sip_info": pj.PJSUA_DTMF_METHOD_SIP_INFO}
    rb.press(out, "1234#", m[method])
    got = "".join(d for d in iter(lambda: call.read_dtmf(5), "#") if d is not None)
    assert got == "1234"
    assert call.read_dtmf(0.5) is None               # each press arrives once

    out.hangup()
    assert wait_ended(call) is CallState.ENDED
    assert call.end_reason is EndReason.REMOTE_HANGUP
    assert call.read_dtmf(0.1) is None


def test_inbound_caller_gives_up_before_we_answer(robot):
    from callmaibe.telephony.base import CallState, EndReason

    tel, rb = robot
    tel.set_inbound(lambda who: True)
    out = rb.dial()
    call = tel.wait_incoming(5)
    assert call is not None
    out.hangup()
    assert wait_ended(call) is CallState.ENDED
    assert call.end_reason is EndReason.REMOTE_HANGUP
    call.answer()                                    # too late: a no-op, not an error
    assert call.state is CallState.ENDED


def test_inbound_ended_calls_are_skipped_by_wait_incoming(robot):
    from callmaibe.telephony.base import CallState

    tel, rb = robot
    tel.set_inbound(lambda who: True)
    first = rb.dial()
    deadline = time.monotonic() + 3
    while first.state is not CallState.RINGING and time.monotonic() < deadline:
        time.sleep(0.02)
    first.hangup()
    time.sleep(0.5)
    rb.dial(name="robot2")
    call = tel.wait_incoming(5)
    assert call is not None and call.caller == "robot2@127.0.0.1"
    call.reject()


@pytest.mark.parametrize("code,reason", [(603, "declined"), (486, "busy")])
def test_inbound_reject_tells_the_caller(robot, code, reason):
    from callmaibe.telephony.base import CallState, EndReason

    tel, rb = robot
    tel.set_inbound(lambda who: True)
    out = rb.dial()
    call = tel.wait_incoming(5)
    call.reject(code)
    assert call.end_reason is EndReason.LOCAL_HANGUP
    assert wait_ended(out) is CallState.ENDED
    assert str(out.end_reason) == reason, out.end_detail


def test_inbound_accepts_an_avpf_offer(robot):
    from callmaibe.telephony.base import CallState

    tel, rb = robot
    tel.set_inbound(lambda who: True)
    out = rb.dial(avpf=True)
    call = tel.wait_incoming(5)
    assert call is not None
    call.answer()
    assert call.wait_answered(5) is CallState.ACTIVE
    call.play(sine(1.0))
    assert rms(hear(out, 1.5)) > 1000
    log = (paths.logs_dir() / "pjsip.log").read_text(errors="replace")
    assert "RTP/SAVPF" in log


@pytest.mark.parametrize("srtp", ["OPTIONAL", "DISABLED"])
def test_inbound_offer_without_mandatory_srtp_is_refused(robot, srtp):
    # media.encryption = "srtp" stays mandatory for inbound calls. pjsua answers 488
    # before onIncomingCall, so the call never rings. OPTIONAL offers RTP/AVP with
    # a=crypto (best-effort SRTP), DISABLED plain RTP/AVP.
    import pjsua2 as pj

    from callmaibe.telephony.base import CallState

    tel, rb = robot
    tel.set_inbound(lambda who: True)
    out = rb.dial(srtp=getattr(pj, f"PJMEDIA_SRTP_{srtp}"))
    assert wait_ended(out) is CallState.ENDED
    assert out.end_detail.startswith("488"), out.end_detail
    assert tel.wait_incoming(0.2) is None
