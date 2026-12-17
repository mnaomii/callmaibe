"""Telephony backend interface. Implementations: pjsua2 (real SIP), local (mic/speaker), fake (tests)."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from enum import StrEnum


class CallState(StrEnum):
    DIALING = "dialing"
    RINGING = "ringing"
    ACTIVE = "active"
    ENDED = "ended"


class EndReason(StrEnum):
    LOCAL_HANGUP = "local_hangup"
    REMOTE_HANGUP = "remote_hangup"
    DECLINED = "declined"        # 603 / 486 from a user tap on "decline"
    BUSY = "busy"
    NO_ANSWER = "no_answer"      # our ring timeout, or 408/480
    ERROR = "error"


def address(uri: str) -> str:
    """The caller identity used for allowlists: 'user@host', host lowercased, no port or params.

    '"Naomi" <sip:naomi@Sip.Linphone.org:5061;transport=tls>;tag=x' -> 'naomi@sip.linphone.org'
    """
    uri = uri.strip()
    if "<" in uri:
        uri = uri.split("<", 1)[1].split(">", 1)[0]
    if uri.lower().startswith(("sip:", "sips:")):
        uri = uri.split(":", 1)[1]
    uri = uri.split(";", 1)[0].split("?", 1)[0]
    user, _, host = uri.rpartition("@")
    host = host.lower()
    host = host[: host.find("]") + 1] if host.startswith("[") else host.split(":", 1)[0]
    return f"{user}@{host}" if user else host


class Call(ABC):
    """One call, outgoing or incoming. All methods are thread-safe and never block longer than stated."""

    # False when the callee hears us through a speaker that our mic picks up (local backend);
    # the conversation engine then skips barge-in detection while it is speaking.
    full_duplex: bool = True
    incoming: bool = False
    caller: str = ""                 # incoming calls: address() of the caller

    @property
    @abstractmethod
    def state(self) -> CallState: ...

    @property
    @abstractmethod
    def end_reason(self) -> EndReason | None: ...

    @abstractmethod
    def wait_answered(self, timeout_s: float) -> CallState:
        """Block until ACTIVE or ENDED, or timeout. On timeout, hang up with NO_ANSWER and return ENDED."""

    @abstractmethod
    def play(self, pcm: bytes) -> None:
        """Queue PCM (internal format) to send to the callee. Returns immediately."""

    @abstractmethod
    def stop_playback(self) -> None:
        """Drop all queued outgoing audio (barge-in)."""

    @abstractmethod
    def playing(self) -> bool:
        """True while queued outgoing audio remains."""

    @abstractmethod
    def read(self, timeout_s: float) -> bytes | None:
        """Next incoming 20 ms frame (FRAME_BYTES). None on timeout or once the call has ended."""

    @abstractmethod
    def hangup(self) -> None:
        """End the call (LOCAL_HANGUP). Idempotent."""

    def answer(self) -> None:
        """Accept a ringing incoming call. Returns immediately; use wait_answered.

        A call that has already ended (the caller gave up) is left as it is.
        """
        raise NotImplementedError

    def reject(self, code: int = 486) -> None:
        """Refuse a ringing incoming call with SIP status `code` (LOCAL_HANGUP). Idempotent."""
        raise NotImplementedError

    def read_dtmf(self, timeout_s: float) -> str | None:
        """Next keypad digit ('0'-'9', '*', '#'). None on timeout, or once the call has ended
        and no digits are left."""
        raise NotImplementedError


class Telephony(ABC):
    @abstractmethod
    def start(self) -> None:
        """Initialise and register. Raises on fatal config errors."""

    @abstractmethod
    def stop(self) -> None: ...

    @property
    @abstractmethod
    def registered(self) -> bool: ...

    @abstractmethod
    def dial(self, uri: str) -> Call:
        """Start ringing `uri`. Returns immediately; use Call.wait_answered."""

    def set_inbound(self, allow: Callable[[str], bool] | None) -> None:
        """Let incoming calls ring when allow(address) is true, and refuse the rest with 403
        before they ring. None (the default) refuses every incoming call with 486."""
        raise NotImplementedError

    def wait_incoming(self, timeout_s: float) -> Call | None:
        """The next ringing incoming call, or None after timeout_s. Answer or reject it."""
        raise NotImplementedError
