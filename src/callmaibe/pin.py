"""Keypad PIN for calling in. Only a salted scrypt hash is stored, never the digits.

The hash lives in the OS keyring under "pin:<account uri>". WSL has no keyring, so the
Windows side hands it to the daemon in an env var (InboundCfg.pin_env), like passwords.
A 6-digit PIN hash is no secret against someone who can read it; the real guard is the
lockout after a few wrong tries on the phone line.
"""

import base64
import hashlib
import hmac
import itertools
import os

from . import credentials
from .config import Config

MIN_LEN, MAX_LEN = 6, 12
_N, _R, _P = 2 ** 14, 8, 1


def key(cfg: Config) -> str:
    return "pin:" + credentials.sip_key(cfg.account.uri)


def weakness(pin: str) -> str | None:
    """Why `pin` is not acceptable, or None if it is."""
    if not pin.isdigit() or not pin.isascii():
        return "use digits only"
    if not MIN_LEN <= len(pin) <= MAX_LEN:
        return f"use {MIN_LEN} to {MAX_LEN} digits"
    steps = {(int(b) - int(a)) % 10 for a, b in itertools.pairwise(pin)}
    if len(steps) == 1:
        return "too easy to guess: no runs like 000000 or 123456"
    for size in (2, 3):
        if len(pin) % size == 0 and pin == pin[:size] * (len(pin) // size):
            return "too easy to guess: no repeated groups like 121212"
    return None


def hash_pin(pin: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(pin.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = base64.b64encode
    return f"scrypt${_N}${_R}${_P}${b64(salt).decode()}${b64(digest).decode()}"


def verify(pin: str, stored: str) -> bool:
    try:
        name, n, r, p, salt, digest = stored.split("$")
        if name != "scrypt":
            return False
        got = hashlib.scrypt(pin.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r),
                             p=int(p), dklen=len(base64.b64decode(digest)))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, base64.b64decode(digest))


def stored(cfg: Config) -> str:
    """The PIN hash: the env var first (the WSL daemon), then the OS keyring."""
    return os.environ.get(cfg.inbound.pin_env) or credentials.get(key(cfg))
