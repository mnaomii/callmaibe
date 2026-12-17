"""S1 spike: answer one call, say hello, read keypad digits, say them back.

    uv run python scripts/spike_inbound.py            # waits for a call from callee.uri
    uv run python scripts/spike_inbound.py --robot    # no network: a local robot caller

The real mode stops the daemon first, because it registers the same SIP account. The
daemon starts again on the next agent call. On Windows the spike reruns itself in WSL,
like the daemon, with the SIP password passed the same way.
"""

import argparse
import logging
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import threading
import time

from callmaibe import config
from callmaibe.telephony.base import CallState

HELLO = "Hello, this is callmaibe. Type a few digits on the keypad, then press the hash key."
NAMES = {"*": "star"}


def say(call, voice, text: str) -> None:
    for pcm in voice.synthesize(text):
        call.play(pcm)
    while call.playing() and call.state is CallState.ACTIVE:
        time.sleep(0.05)
    time.sleep(0.5)                      # the last frames are still on their way


def handle(call, voice) -> str | None:
    """Answer, say hello, collect digits until # (or 20 s without a key), read them back."""
    call.answer()
    if call.wait_answered(10) is not CallState.ACTIVE:
        return None
    say(call, voice, HELLO)
    digits = ""
    while (d := call.read_dtmf(20)) not in (None, "#"):
        digits += d
        print(f"  key: {d}", flush=True)
    if call.state is CallState.ACTIVE:
        if digits:
            say(call, voice, "You typed " + ", ".join(NAMES.get(d, d) for d in digits) + ". Goodbye.")
        else:
            say(call, voice, "I didn't get any digits. Goodbye.")
    call.hangup()
    return digits


# --------------------------------------------------------------------------- real call
def real(cfg, wait_s: float) -> int:
    from callmaibe import paths, telephony, tts
    from callmaibe.telephony.base import address

    if not cfg.callee.uri:
        sys.exit("config has no callee.uri, so there is nobody to accept a call from")
    allowed = address(cfg.callee.uri)
    voice = tts.create(cfg.tts)
    voice.warmup()
    log_file = paths.logs_dir() / "pjsip.log"
    log_start = log_file.stat().st_size if log_file.exists() else 0
    tel = telephony.create(cfg)
    tel.start()
    try:
        if not tel.registered:
            print(f"NOT registered ({tel.last_reg_code} {tel.last_reg_reason}): calls can't reach us")
            return 1
        tel.set_inbound(lambda who: who == allowed)
        print(f"\nREADY: call {cfg.account.uri} from {allowed} within {wait_s:.0f} s\n", flush=True)
        call = tel.wait_incoming(wait_s)
        if call is None:
            print("no call came in")
            with log_file.open("rb") as f:
                f.seek(log_start)
                refused = [ln for ln in f.read().decode(errors="replace").splitlines()
                           if ln.startswith(("SIP/2.0 4", "SIP/2.0 5"))]
            if refused:
                print("but the SIP log shows refused requests:", *sorted(set(refused)), sep="\n  ")
            return 1
        print(f"ringing: call from {call.caller}", flush=True)
        digits = handle(call, voice)
        time.sleep(1)
        print(f"\nRESULT: digits={digits!r}, end={call.end_reason} {call.end_detail}")
        return 0
    finally:
        tel.stop()


# --------------------------------------------------------------------------- robot caller
def rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    return math.sqrt(sum(s * s for s in struct.unpack(f"<{n}h", pcm[:n * 2])) / max(n, 1))


def record(call, max_s: float, quiet_s: float = 1.2) -> bytes:
    """What the robot hears: from the first sound until quiet_s of quiet (or the call ends)."""
    got, heard, quiet = bytearray(), False, 0.0
    end = time.monotonic() + max_s
    while time.monotonic() < end:
        f = call.read(0.1)
        if f is None:
            if call.state is CallState.ENDED:
                break
            continue
        loud = rms(f) > 300
        heard = heard or loud
        if heard:
            got += f
            quiet = 0.0 if loud else quiet + 0.02
            if quiet >= quiet_s:
                break
    return bytes(got)


def robot(cfg) -> int:
    import pjsua2 as pj

    from callmaibe import stt, tts
    from callmaibe.config import Config
    from callmaibe.telephony.pjsua2 import Pjsua2Call, Pjsua2Telephony, _PjCall

    voice, ear = tts.create(cfg.tts), stt.create(cfg.stt)
    voice.warmup()                       # models load from the real home
    ear.warmup()
    os.environ["CALLMAIBE_HOME"] = tempfile.mkdtemp(prefix="callmaibe-robot-")   # logs go here
    port = random.randint(40000, 59000)
    local = Config()
    local.account.uri = f"sip:callmaibe@127.0.0.1:{port}"
    local.account.transport = "udp"
    local.account.stun = []
    tel = Pjsua2Telephony(local, port=port)
    tel.start(reg_wait_s=0)
    tel.set_inbound(lambda who: who == "robot@127.0.0.1")
    out, accounts, result = Pjsua2Call(tel), [], {}

    def dial():
        ac = pj.AccountConfig()
        ac.idUri = f"sip:robot@127.0.0.1:{port}"
        ac.mediaConfig.srtpUse = pj.PJMEDIA_SRTP_MANDATORY
        ac.mediaConfig.srtpSecureSignaling = 0
        ac.natConfig.iceEnabled = True
        acc = pj.Account()
        acc.create(ac)
        accounts.append(acc)
        pc = _PjCall(acc, out)
        out._pj = pc
        tel._calls.add(out)
        pc.makeCall(f"sip:callmaibe@127.0.0.1:{port}", pj.CallOpParam(True))

    def press(digits):
        prm = pj.CallSendDtmfParam()
        prm.digits = digits
        out._pj.sendDtmf(prm)

    try:
        server = threading.Thread(
            target=lambda: result.update(digits=handle(tel.wait_incoming(5), voice)))
        server.start()
        tel._exec(dial)
        if out.wait_answered(10) is not CallState.ACTIVE:
            print("robot: not answered", out.end_detail)
            return 1
        hello = ear.transcribe(record(out, 15))
        print(f"robot heard: {hello!r}")
        tel._exec(lambda: press("4829#"))
        readback = ear.transcribe(record(out, 15))
        print(f"robot heard: {readback!r}")
        server.join(30)
        print(f"\nRESULT: digits={result.get('digits')!r}")
        ok = result.get("digits") == "4829" and "hash" in hello.lower()
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        tel._exec(lambda: ([a.shutdown() for a in accounts], accounts.clear()))
        tel.stop()


# --------------------------------------------------------------------------- launcher
def in_wsl(cfg, argv: list[str]) -> int:
    from callmaibe import paths, runtime
    from callmaibe.client import DaemonClient

    if "--robot" not in argv:
        client = DaemonClient(cfg)
        if client.is_up():
            print("stopping the daemon (it registers the same SIP account)")
            client.shutdown()
            while client.is_up():
                time.sleep(0.3)
    python = cfg.daemon.wsl_python
    if python.startswith("~/"):
        python = "$HOME/" + python[2:]
    distro = ["-d", cfg.daemon.wsl_distro] if cfg.daemon.wsl_distro else []
    script = f'export CALLMAIBE_HOME="$1"; shift; exec {python} "$@"'
    cmd = ["wsl.exe", *distro, "--exec", "sh", "-c", script, "sh",
           runtime.to_wsl_path(str(paths.home())), runtime.to_wsl_path(os.path.abspath(__file__)),
           *argv]
    return subprocess.call(cmd, env=runtime.daemon_env(cfg))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--robot", action="store_true", help="local robot caller, no network")
    ap.add_argument("--wait", type=float, default=300, help="seconds to wait for the call")
    args = ap.parse_args()
    cfg = config.load()
    if sys.platform == "win32":
        return in_wsl(cfg, sys.argv[1:])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    return robot(cfg) if args.robot else real(cfg, args.wait)


if __name__ == "__main__":
    sys.exit(main())
