import math

import pytest

from callmaibe.audio import FRAME_BYTES
from callmaibe.telephony.base import CallState, EndReason
from callmaibe.telephony.fake import FakeTelephony

ME = "sip:me@example.org"


def tel(**kw) -> FakeTelephony:
    t = FakeTelephony(speed=math.inf, **kw)
    t.set_inbound(lambda who: who == "me@example.org")
    return t


def test_refused_486_without_allow_function():
    t = FakeTelephony(speed=math.inf)
    c = t.ring(ME)
    assert c.incoming and c.caller == "me@example.org"
    assert c.refused_with == 486
    assert c.state is CallState.ENDED
    assert t.wait_incoming(1) is None


def test_refused_403_for_stranger():
    t = tel()
    c = t.ring("sip:evil@example.org")
    assert c.refused_with == 403
    assert c.state is CallState.ENDED
    assert t.wait_incoming(1) is None


def test_answer_and_audio_both_ways():
    t = tel()
    pcm = bytes([1, 0]) * (FRAME_BYTES // 2) * 3
    ring = t.ring(ME, incoming=[pcm])
    call = t.wait_incoming(1)
    assert call is ring and call.state is CallState.RINGING
    call.answer()
    assert call.wait_answered(1) is CallState.ACTIVE
    call.play(bytes([2, 0]) * (FRAME_BYTES // 2) * 2)
    got = b"".join(call.read(1) for _ in range(3))
    assert got == pcm
    assert bytes(call.played) == bytes([2, 0]) * (FRAME_BYTES // 2) * 2


def test_hangup_at_counts_from_answer():
    t = tel()
    call = t.ring(ME, hangup_at_s=0.04)
    t.wait_incoming(1).answer()
    assert call.read(1) is not None
    assert call.read(1) is not None
    assert call.read(1) is None
    assert call.end_reason is EndReason.REMOTE_HANGUP


def test_dtmf_order_and_none_after_end():
    t = tel()
    call = t.ring(ME)
    call.answer()
    assert call.read_dtmf(1) is None
    call.press("1*")
    call.press("#")
    assert [call.read_dtmf(1) for _ in range(3)] == ["1", "*", "#"]
    call.press("7")
    call.hangup()
    assert call.read_dtmf(1) == "7"
    assert call.read_dtmf(1) is None


def test_caller_gives_up_before_answer():
    t = tel()
    call = t.ring(ME, give_up_after_s=0)
    assert call.wait_answered(5) is CallState.ENDED
    assert call.end_reason is EndReason.REMOTE_HANGUP
    call.answer()
    assert call.state is CallState.ENDED
    assert call.end_reason is EndReason.REMOTE_HANGUP


def test_reject_codes():
    t = tel()
    a = t.ring(ME)
    a.reject()
    b = t.ring(ME)
    b.reject(603)
    b.reject(486)
    assert (a.rejected_with, b.rejected_with) == (486, 603)
    assert a.end_reason is EndReason.LOCAL_HANGUP
    assert a.refused_with is None


def test_wait_incoming_skips_ended_calls():
    t = tel()
    gone = t.ring(ME)
    gone.remote_hangup()
    live = t.ring(ME)
    assert t.wait_incoming(1) is live
    assert t.wait_incoming(0.1) is None


def test_unanswered_wait_answered_times_out():
    t = tel()
    call = t.ring(ME)
    assert call.wait_answered(1) is CallState.ENDED
    assert call.end_reason is EndReason.NO_ANSWER


def test_answer_on_outgoing_raises():
    call = FakeTelephony(speed=math.inf).dial(ME)
    with pytest.raises(RuntimeError):
        call.answer()
