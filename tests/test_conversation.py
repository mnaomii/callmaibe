"""Conversation engine against the fake telephony backend, fake TTS/STT and a scripted detector."""

import threading
import time
import wave
from pathlib import Path

import pytest

from callmaibe import conversation
from callmaibe.audio import FRAME_BYTES, FRAME_MS, SAMPLE_RATE
from callmaibe.audio.vad import TurnEvent
from callmaibe.config import Config
from callmaibe.conversation import GOODBYE_IDLE, CallManager
from callmaibe.status import Status
from callmaibe.stt.base import STT
from callmaibe.telephony.base import CallState
from callmaibe.telephony.fake import FakeTelephony
from callmaibe.tts.base import TTS

MS_PER_CHAR = 20


def speech(seconds: float) -> bytes:
    """Non-zero PCM: the fake detector treats any non-zero frame as speech."""
    return b"\x10\x00" * int(seconds * SAMPLE_RATE)


def tts_bytes(text: str) -> int:
    return len(text) * MS_PER_CHAR * SAMPLE_RATE // 1000 * 2


class FakeTTS(TTS):
    """Silence proportional to text length, one chunk per sentence."""

    def synthesize(self, text):
        for sentence in text.replace(". ", ".|").split("|"):
            if sentence:
                yield bytes(tts_bytes(sentence))


class FakeSTT(STT):
    def __init__(self, *replies):
        self.replies = list(replies)
        self.heard: list[int] = []
        self.hints: list[str] = []

    def transcribe(self, pcm, hint=""):
        self.hints.append(hint)
        self.heard.append(len(pcm))
        return self.replies.pop(0) if self.replies else ""


class FakeDetector:
    """Any non-zero frame is speech; 10 silent frames (200 ms) end the turn."""

    def __init__(self, end_frames: int = 10, end_silence_ms: int | None = None):
        self.end_frames = end_silence_ms // FRAME_MS if end_silence_ms else end_frames
        self.reset()

    def reset(self):
        self.buf = bytearray()
        self.in_speech = False
        self.silent = 0
        self.last_voiced = False

    def feed(self, frame):
        assert len(frame) == FRAME_BYTES
        loud = self.last_voiced = any(frame)
        if loud:
            self.silent = 0
            self.buf += frame
            if not self.in_speech:
                self.in_speech = True
                return TurnEvent.SPEECH_START
        elif self.in_speech:
            self.buf += frame
            self.silent += 1
            if self.silent >= self.end_frames:
                self.in_speech = False
                return TurnEvent.TURN_END
        return TurnEvent.NONE

    def utterance(self):                # like the real one: keeps 200 ms of trailing silence
        cut = max(0, self.silent - 10) * FRAME_BYTES
        return bytes(self.buf[:len(self.buf) - cut])

    def hold(self):
        self.silent = 0


def wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.setenv("CALLMAIBE_HOME", str(tmp_path))
    c = Config()
    c.callee.uri = "sip:me@example.org"
    c.conversation.ring_timeout_s = 5
    c.conversation.listen_timeout_s = 2
    c.conversation.idle_hangup_s = 30
    c.conversation.thinking_cue = False
    return c


@pytest.fixture
def make(cfg):
    managers = []

    def _make(*replies, cue=None, **script):
        tel = FakeTelephony(speed=100)
        if script:
            tel.script(**script)
        stt = FakeSTT(*replies)
        mgr = CallManager(tel, FakeTTS(), stt, cfg, detector_factory=FakeDetector, cue=cue)
        managers.append(mgr)
        return mgr, tel, stt

    yield _make
    for m in managers:
        m.close()


SHORT = "Hi. Task done."          # 0.28 s of audio
LONG = "This is a long update. " * 7   # about 3.2 s of audio


def test_answer_then_reply(make, cfg):
    mgr, tel, stt = make("sounds good", answer_after_s=1, incoming=[0.6, speech(0.5), 1.0])
    r = mgr.start(SHORT, topic="refactor")
    assert r.status is Status.IN_CALL
    assert r.user_said == "sounds good"
    assert len(r.call_id) == 8
    call = tel.last_call
    assert len(call.played) == tts_bytes("Hi.") + tts_bytes("Task done.")
    assert stt.heard and stt.heard[0] >= len(speech(0.5))
    assert mgr.active()["call_id"] == r.call_id
    assert mgr.active()["turns"] == 1


def test_barge_in_stops_playback(make, cfg):
    cfg.conversation.first_turn_grace_s = 0.4
    mgr, tel, stt = make("wait stop", incoming=[1.0, speech(0.9), 2.0])
    r = mgr.start(LONG)
    assert r.status is Status.IN_CALL and r.user_said == "wait stop"
    call = tel.last_call
    assert call.stop_count >= 1
    assert len(call.played) < call.queued_bytes
    assert len(call.played) < tts_bytes(LONG) * 3 // 4
    assert stt.heard[0] >= len(speech(0.9))        # the interrupting speech is kept for STT


class StuckTTS(FakeTTS):
    """Queues the whole message, then hangs as if making one more sentence, until stop()."""

    def __init__(self):
        self.stopped = threading.Event()

    def synthesize(self, text):
        yield bytes(tts_bytes(text))
        self.stopped.wait(5)

    def stop(self):
        self.stopped.set()


def test_barge_in_stops_speech_synthesis(cfg):
    cfg.conversation.first_turn_grace_s = 0.4
    tel = FakeTelephony(speed=100)
    tel.script(incoming=[1.0, speech(0.9), 2.0])
    tts = StuckTTS()
    mgr = CallManager(tel, tts, FakeSTT("wait"), cfg, detector_factory=FakeDetector)
    try:
        assert mgr.start(LONG).status is Status.IN_CALL
        assert tts.stopped.is_set()
    finally:
        mgr.close()


def test_no_barge_in_from_hello_during_first_turn_grace(make):
    mgr, tel, stt = make("second try", incoming=[0.5, speech(0.4), 3.2, speech(0.5), 2.0])
    r = mgr.start(LONG)
    assert r.status is Status.IN_CALL and r.user_said == "second try"
    call = tel.last_call
    assert call.stop_count == 0
    assert len(call.played) == call.queued_bytes
    assert len(stt.heard) == 1


def test_no_barge_in_from_short_noise_bursts(make, cfg):
    cfg.conversation.first_turn_grace_s = 0.4
    burst = speech(0.2)
    mgr, tel, _ = make("later", incoming=[1.0, burst, 0.5, burst, 0.5, burst, 1.0, speech(0.5), 2.0])
    r = mgr.start(LONG)
    assert r.status is Status.IN_CALL and r.user_said == "later"
    assert tel.last_call.stop_count == 0
    assert len(tel.last_call.played) == tel.last_call.queued_bytes


def test_a_short_word_does_not_interrupt_an_agent(make, cfg):
    # 0.4 s is enough at reception (reception_barge_in_min_ms) but not on an agent's call
    cfg.conversation.first_turn_grace_s = 0.4
    mgr, tel, _ = make("later", incoming=[1.0, speech(0.4), 3.2, speech(0.5), 2.0])
    r = mgr.start(LONG)
    assert r.status is Status.IN_CALL and r.user_said == "later"
    assert tel.last_call.stop_count == 0
    assert len(tel.last_call.played) == tel.last_call.queued_bytes


def test_barge_in_disabled(make, cfg):
    cfg.conversation.barge_in = False
    cfg.conversation.first_turn_grace_s = 0.4
    mgr, tel, stt = make("second try", incoming=[1.0, speech(1.2), 2.4, speech(0.5), 2.0])
    r = mgr.start(LONG)
    assert r.status is Status.IN_CALL and r.user_said == "second try"
    assert tel.last_call.stop_count == 0
    assert len(tel.last_call.played) == tel.last_call.queued_bytes
    assert len(stt.heard) == 1


def test_debug_audio_writes_wav(make, cfg, tmp_path):
    cfg.conversation.debug_audio = True
    mgr, _, _ = make("hi", incoming=[0.5, speech(0.4)])
    r = mgr.start(SHORT)
    assert mgr.end(r.call_id).status is Status.ENDED
    path = tmp_path / "logs" / "audio" / f"{r.call_id}-in.wav"
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, SAMPLE_RATE)
        assert w.getnframes() >= SAMPLE_RATE // 2


def test_no_debug_audio_by_default(make, tmp_path):
    mgr, _, _ = make("hi", incoming=[0.5, speech(0.4)])
    r = mgr.start(SHORT)
    mgr.end(r.call_id)
    assert not (tmp_path / "logs" / "audio").exists()


def test_barge_in_skipped_without_full_duplex(make):
    mgr, tel, stt = make("second try", full_duplex=False,
                         incoming=[1.0, speech(0.6), 2.4, speech(0.5), 2.0])
    r = mgr.start(LONG)
    assert r.status is Status.IN_CALL and r.user_said == "second try"
    call = tel.last_call
    assert call.stop_count == 0
    assert len(call.played) == call.queued_bytes > 3 * SAMPLE_RATE * 2
    assert len(stt.heard) == 1


def test_no_reply(make):
    mgr, tel, stt = make()
    r = mgr.start(SHORT)
    assert r.status is Status.NO_REPLY
    assert tel.last_call.state is CallState.ACTIVE
    assert mgr.active() is not None
    assert stt.heard == []


def test_remote_hangup_mid_listen_returns_partial(make):
    mgr, _, _ = make("half a sentence", incoming=[0.4, speech(1.0)], hangup_at_s=1.0)
    r = mgr.start(SHORT)
    assert r.status is Status.ENDED_BY_USER
    assert r.user_said == "half a sentence"
    assert mgr.active() is None
    assert r.transcript_path


@pytest.mark.parametrize("script,status", [
    ({"answer": "decline", "answer_after_s": 1}, Status.DECLINED),
    ({"answer": "busy"}, Status.BUSY),
    ({"answer": "never"}, Status.NO_ANSWER),
    ({"answer": "answer", "answer_after_s": 60}, Status.NO_ANSWER),
    ({"answer": "error", "error_detail": "488 Not Acceptable Here"}, Status.ERROR),
])
def test_not_answered(make, script, status):
    mgr, tel, _ = make(**script)
    r = mgr.start(SHORT)
    assert r.status is status
    assert mgr.active() is None
    assert tel.last_call.played == b""
    if status is Status.ERROR:
        assert "488" in r.reason


def test_line_busy(make):
    mgr, _, _ = make("yes", incoming=[0.5, speech(0.3)])
    first = mgr.start(SHORT)
    assert first.status is Status.IN_CALL
    assert mgr.start("another").status is Status.LINE_BUSY
    assert mgr.end(first.call_id).status is Status.ENDED
    assert mgr.active() is None


def test_not_found(make):
    mgr, _, _ = make("yes", incoming=[0.5, speech(0.3)])
    assert mgr.say("deadbeef", "hello").status is Status.NOT_FOUND
    r = mgr.start(SHORT)
    assert mgr.say("deadbeef", "hello").status is Status.NOT_FOUND
    assert mgr.end("deadbeef").status is Status.NOT_FOUND
    assert mgr.end(r.call_id).status is Status.ENDED
    assert mgr.say(r.call_id, "hello").status is Status.NOT_FOUND


def test_idle_hangup(make, cfg):
    cfg.conversation.idle_hangup_s = 0.3
    mgr, tel, _ = make("ok", incoming=[0.5, speech(0.3)])
    r = mgr.start(SHORT)
    assert r.status is Status.IN_CALL
    call = tel.last_call
    assert wait_for(lambda: call.state is CallState.ENDED)
    assert wait_for(lambda: mgr.active() is None)
    r2 = mgr.say(r.call_id, "are you there?")
    assert r2.status is Status.ENDED
    assert "idle" in r2.reason
    assert GOODBYE_IDLE in Path(r2.transcript_path).read_text(encoding="utf-8")
    assert len(call.played) >= tts_bytes(SHORT) + tts_bytes(GOODBYE_IDLE) - 4 * FRAME_BYTES
    assert mgr.say(r.call_id, "again").status is Status.NOT_FOUND


def test_remote_hangup_between_turns(make):
    mgr, tel, _ = make("ok", incoming=[0.5, speech(0.3)], hangup_at_s=3.0)
    r = mgr.start(SHORT)
    assert r.status is Status.IN_CALL
    assert wait_for(lambda: tel.last_call.state is CallState.ENDED)
    r2 = mgr.say(r.call_id, "next question")
    assert r2.status is Status.ENDED_BY_USER
    assert mgr.active() is None


def test_say_without_reply(make):
    mgr, tel, _ = make("go ahead", incoming=[0.5, speech(0.3)])
    r = mgr.start(SHORT)
    before = len(tel.last_call.played)
    r2 = mgr.say(r.call_id, "Okay, starting now.", expect_reply=False)
    assert r2.status is Status.IN_CALL and r2.user_said == ""
    assert len(tel.last_call.played) - before >= tts_bytes("Okay, starting now.")
    assert not tel.last_call.playing()


def test_end_writes_transcript(make):
    mgr, tel, _ = make("sounds good", incoming=[0.5, speech(0.4)])
    r = mgr.start(SHORT, topic="db migration")
    r2 = mgr.end(r.call_id, "Bye now.")
    assert r2.status is Status.ENDED
    assert tel.last_call.state is CallState.ENDED
    text = Path(r2.transcript_path).read_text(encoding="utf-8")
    assert "Topic: db migration" in text
    assert "Agent: Hi. Task done." in text
    assert "You: sounds good" in text
    assert "Agent: Bye now." in text
    assert r.call_id in r2.transcript_path


@pytest.mark.parametrize("final", ["end", "say"])
def test_talking_over_a_statement_keeps_the_call_up(make, final):
    mgr, tel, _ = make("ok", "one more thing", speed=20,
                       incoming=[0.5, speech(0.3), 0.8, speech(2.0), 1.0])
    r = mgr.start(SHORT)
    if final == "end":
        r2 = mgr.end(r.call_id, LONG)
    else:
        r2 = mgr.say(r.call_id, LONG, expect_reply=False)
    assert r2.status is Status.IN_CALL and r2.user_said == "one more thing"
    call = tel.last_call
    assert call.state is CallState.ACTIVE and mgr.active() is not None
    assert len(call.played) < call.queued_bytes        # the statement was cut short
    r3 = mgr.end(r.call_id, "Got it. Bye.")
    assert r3.status is Status.ENDED
    text = Path(r3.transcript_path).read_text(encoding="utf-8")
    assert "[interrupted]" in text and "You: one more thing" in text


def test_end_hangs_up_right_after_the_goodbye(make):
    mgr, tel, stt = make("ok", "too late", speed=20,
                         incoming=[0.5, speech(0.3), 1.5, speech(0.6), 1.0])
    r = mgr.start(SHORT)
    assert mgr.end(r.call_id, "Bye now.").status is Status.ENDED
    call = tel.last_call
    assert call.state is CallState.ENDED and call.stop_count == 0   # the goodbye played in full
    assert call.virtual_s < 2.3                    # hung up before they spoke again at 2.3 s
    assert len(stt.heard) == 1


def test_thinking_cue_between_turns(make, cfg, monkeypatch):
    monkeypatch.setattr(conversation, "FIRST_CUE_S", 0.0)
    cfg.conversation.thinking_cue = True
    cue = b"\x07\x00" * 320
    mgr, tel, _ = make("ok", cue=lambda: cue, incoming=[0.5, speech(0.3)])
    r = mgr.start(SHORT)
    assert r.status is Status.IN_CALL
    assert wait_for(lambda: cue in bytes(tel.last_call.played))
    assert mgr.end(r.call_id).status is Status.ENDED


class FakeFillers:
    BC = b"\x04\x00" * 12800           # 0.8 s, like a real "yeah"
    ACK = b"\x05\x00" * 1600
    THINK = b"\x06\x00" * 1600
    HEARD = b"\x03\x00" * 1600

    def __init__(self):
        self.asked = []

    def backchannel(self):
        self.asked.append("bc")
        return self.BC

    def ack(self):
        self.asked.append("ack")
        return self.ACK

    def thinking(self, first):
        self.asked.append("first" if first else "still")
        return self.THINK

    def heard_you(self):
        self.asked.append("heard")
        return self.HEARD


@pytest.mark.parametrize(("incoming", "replies", "answered"), [
    # "I ate lasagna." pause "Okay, can you hear me?" pause "Good, push it."
    ([0.5, speech(1.0), 0.6, speech(1.0), 0.6, speech(1.0), 1.5],
     ["I ate lasagna.", "Okay, can you hear me?", "Good, push it."], True),
    # one phrase that ends asking: answered, and the agent still gets it all
    ([0.5, speech(2.0), 1.5], ["I ate lasagna and can you hear me?"], True),
    # the check is not at the end of the phrase: the agent answers it
    ([0.5, speech(2.0), 1.5], ["Can you hear me if I talk from the kitchen?"], False),
])
def test_check_phrase_is_answered_at_once(cfg, incoming, replies, answered):
    # turns end after 1 s of silence here; a 0.3 s pause ends a phrase
    tel = FakeTelephony(speed=100)
    tel.script(incoming=incoming)
    f = FakeFillers()
    mgr = CallManager(tel, FakeTTS(), FakeSTT(*replies), cfg,
                      detector_factory=lambda: FakeDetector(end_frames=50), fillers=f)
    try:
        r = mgr.start(SHORT)
        assert r.status is Status.IN_CALL and r.user_said == " ".join(replies)   # the agent gets it all
        assert f.asked.count("heard") == (1 if answered else 0)
    finally:
        mgr.close()


def test_check_that_ends_the_turn_is_answered_before_the_full_stt(cfg):
    class SlowSTT(FakeSTT):                # the phrase's STT is still running at the turn end
        def transcribe(self, pcm, hint=""):
            text = super().transcribe(pcm, hint)
            time.sleep(0.2)
            return text

    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, speech(1.0), 0.6, speech(1.0), 1.5])
    f = FakeFillers()
    stt = SlowSTT("Something is in the oven.", "Can you hear me?")
    mgr = CallManager(tel, FakeTTS(), stt, cfg,
                      detector_factory=lambda: FakeDetector(end_frames=50), fillers=f)
    try:
        r = mgr.start(SHORT)
        assert r.user_said == "Something is in the oven. Can you hear me?"   # the agent gets it
        assert f.asked == ["heard"]                     # answered, and no "Got it." on top
    finally:
        mgr.close()


@pytest.mark.parametrize("final", ["say", "end"])
def test_speech_while_the_agent_works_goes_first(make, final):
    mgr, tel, stt = make("ok", "and also fix the tests",
                         incoming=[0.5, speech(0.3), 1.0, speech(0.5), 3.0])
    r = mgr.start(SHORT)
    assert r.user_said == "ok"
    assert wait_for(lambda: len(stt.heard) == 2)        # heard while the agent worked
    queued = tel.last_call.queued_bytes
    if final == "say":
        r2 = mgr.say(r.call_id, "Here is my answer.")
        assert r2.reason == conversation.NOT_SAID
    else:
        r2 = mgr.end(r.call_id)
        assert r2.reason == conversation.NOT_HUNG_UP
    assert r2.status is Status.IN_CALL and r2.user_said == "and also fix the tests"
    assert tel.last_call.queued_bytes == queued         # the message was not played
    r3 = mgr.say(r.call_id, "Sure, fixing them too.", expect_reply=False)
    assert r3.status is Status.IN_CALL and r3.reason == ""
    assert tel.last_call.queued_bytes > queued


def test_check_while_the_agent_works_is_answered_not_passed_on(cfg):
    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, speech(0.3), 1.0, speech(0.5), 3.0])
    f, stt = FakeFillers(), FakeSTT("ok", "Hello? Can you hear me?")
    mgr = CallManager(tel, FakeTTS(), stt, cfg, detector_factory=FakeDetector, fillers=f)
    try:
        r = mgr.start(SHORT)
        assert wait_for(lambda: "heard" in f.asked)
        r2 = mgr.say(r.call_id, "Yes. The tests pass.", expect_reply=False)
        assert r2.status is Status.IN_CALL and r2.reason == "" and r2.user_said == ""
    finally:
        mgr.close()


@pytest.mark.parametrize("phrases", [["push it"], ["Run the tests.", "Then push it.", "Call me."]])
def test_turn_end_reuses_stt_from_the_pauses(cfg, phrases):
    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, *[x for _ in phrases for x in (speech(1.0), 0.6)], 2.0])
    stt = FakeSTT(*phrases)
    mgr = CallManager(tel, FakeTTS(), stt, cfg, detector_factory=lambda: FakeDetector(end_frames=50))
    try:
        assert mgr.start(SHORT).user_said == " ".join(phrases)
        # each phrase once, begun 0.3 s into the pause after it; nothing again at the turn end
        assert len(stt.heard) == len(phrases)
        assert sum(stt.heard) == len(speech(1.6 * len(phrases) - 0.4))   # all of it, once
    finally:
        mgr.close()


def test_failed_phrase_stt_falls_back_to_the_whole_turn(cfg):
    class FlakySTT(FakeSTT):
        def transcribe(self, pcm, hint=""):
            if not self.heard:
                self.heard.append(len(pcm))
                raise RuntimeError("out of memory")
            return super().transcribe(pcm, hint)

    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, speech(1.0), 0.6, speech(1.0), 2.0])
    stt = FlakySTT("Then push it.", "Run the tests. Then push it.")
    mgr = CallManager(tel, FakeTTS(), stt, cfg, detector_factory=lambda: FakeDetector(end_frames=50))
    try:
        assert mgr.start(SHORT).user_said == "Run the tests. Then push it."
        assert stt.heard[-1] >= len(speech(2.6))
    finally:
        mgr.close()


@pytest.mark.parametrize("first", ["Hello? Can you hear me?", "Uh."])
def test_check_or_hesitation_does_not_end_the_turn(cfg, first):
    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, speech(0.5), 1.0, speech(0.5), 1.0])
    f = FakeFillers()
    mgr = CallManager(tel, FakeTTS(), FakeSTT(first, "push it"), cfg,
                      detector_factory=FakeDetector, fillers=f)
    try:
        r = mgr.start(SHORT)
        assert r.status is Status.IN_CALL and r.user_said == "push it"
        answered = f.HEARD in bytes(tel.last_call.played)
        assert answered is (first != "Uh.")          # the phone answers the check itself
    finally:
        mgr.close()


def test_fillers_ack_then_think_while_the_agent_works(cfg, monkeypatch):
    monkeypatch.setattr(conversation, "FIRST_CUE_S", 0.0)
    cfg.conversation.thinking_cue = True
    cue = b"\x07\x00" * 320
    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, speech(0.3)])
    f = FakeFillers()
    mgr = CallManager(tel, FakeTTS(), FakeSTT("ok"), cfg, detector_factory=FakeDetector,
                      cue=lambda: cue, cue_interval_s=0.05, fillers=f)
    try:
        r = mgr.start(SHORT)
        assert r.status is Status.IN_CALL
        # ack while STT runs; then filler, cue sound, "still" filler while the agent works
        assert wait_for(lambda: f.asked[:3] == ["ack", "first", "still"]), f.asked
        assert wait_for(lambda: all(x in bytes(tel.last_call.played) for x in (f.ACK, f.THINK, cue)))
        # after a statement nobody answered, there is no "let me check" to say
        assert mgr.say(r.call_id, "Running the tests now.", expect_reply=False).status is Status.IN_CALL
        n = len(f.asked)
        assert wait_for(lambda: len(f.asked) > n + 1)
        assert f.asked.count("first") == 1
    finally:
        mgr.close()


@pytest.mark.parametrize("go_on", [True, False])
def test_backchannel_gives_time_to_go_on(cfg, go_on):
    # 1 s of silence ends the turn. They pause 1.2 s after 4.5 s of talking: a "yeah" plays
    # 0.4 s in, and the silence count restarts after it, so going on keeps it one turn.
    rest = [speech(1.0), 1.5] if go_on else [2.0]
    tel = FakeTelephony(speed=100)
    tel.script(incoming=[0.5, speech(4.5), 1.2, *rest])
    f, stt = FakeFillers(), FakeSTT("long story", "and the end")     # STT of each phrase
    mgr = CallManager(tel, FakeTTS(), stt, cfg,
                      detector_factory=lambda: FakeDetector(end_frames=50), fillers=f)
    try:
        r = mgr.start(SHORT)
        assert r.status is Status.IN_CALL
        assert f.BC in bytes(tel.last_call.played)
        if go_on:
            assert r.user_said == "long story and the end"     # one turn
            assert sum(stt.heard) >= len(speech(6.5))   # 4.5 + 1.2 pause + 1.0 + 0.2
            assert f.asked == ["bc", "ack"]
        else:
            assert r.user_said == "long story"
            assert f.asked == ["bc"]                    # a "yeah" they didn't talk past: no ack
    finally:
        mgr.close()


def test_cut_ends_a_turn_but_not_the_call(make):
    mgr, tel, _ = make("ok", incoming=[0.5, speech(0.3)])
    r = mgr.start(SHORT)
    call = tel.last_call
    threading.Timer(0.3, mgr.cut, args=(r.call_id,)).start()
    r2 = mgr.say(r.call_id, LONG * 20)
    assert r2.status is Status.TRANSFERRED
    assert call.state is CallState.ACTIVE and len(call.played) < call.queued_bytes
    assert mgr.live(r.call_id, None)                    # back to the menu: cut is cleared
    assert mgr.say(r.call_id, SHORT, expect_reply=False).status is Status.IN_CALL


def test_cut_does_not_wait_for_the_next_turn(make):
    # the menu thread can take the turn lock again before the keypad's cut() wakes up
    mgr, _, _ = make("ok")
    r = mgr.start(SHORT)
    sess = mgr._lookup(r.call_id)
    with sess.op_lock:                                  # the next turn, already running
        t = threading.Thread(target=mgr.cut, args=(r.call_id,))
        t.start()
        assert wait_for(sess.cut.is_set)
        assert mgr.live(r.call_id, None)                # the cut was used up
        t.join(1)
        assert not t.is_alive()


def test_live_call_reports_speech_and_never_idles_out(make, cfg):
    cfg.conversation.idle_hangup_s = 0.3
    # 10 s (0.1 s real) before "reception": live() must be set by then, even on a slow runner
    mgr, tel, _ = make("ok", "reception", incoming=[0.5, speech(0.3), 10.0, speech(0.3)])
    r = mgr.start(SHORT)
    heard = []
    assert mgr.live(r.call_id, heard.append, cue_only=True)
    assert wait_for(lambda: heard == ["reception"])
    time.sleep(0.6)
    assert tel.last_call.state is CallState.ACTIVE
    assert not mgr.live("deadbeef", None)


@pytest.mark.parametrize("on", [True, False])
def test_while_speaking_levels_logged_with_transcripts(make, cfg, caplog, on):
    # A real call where barge-in never fired: did their voice reach us during our playback?
    cfg.conversation.first_turn_grace_s = 0.4
    cfg.conversation.log_transcripts = on
    caplog.set_level("INFO", logger="callmaibe")
    mgr, _, _ = make("wait stop", incoming=[1.0, speech(0.9), 2.0])
    assert mgr.start(LONG).status is Status.IN_CALL
    line = next((r.getMessage() for r in caplog.records if "while speaking" in r.getMessage()), "")
    assert bool(line) is on
    if on:
        assert "digital silence" in line and "barge-in armed" in line
        assert "voiced 0 " not in line and "peak -90.3" not in line
