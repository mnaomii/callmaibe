from abc import ABC, abstractmethod


class STT(ABC):
    @abstractmethod
    def transcribe(self, pcm: bytes, hint: str = "") -> str:
        """Transcribe one user turn of internal-format PCM. Returns stripped text, "" for no speech.
        `hint`: words to expect in this turn (the phone menu's), if the engine can use them."""

    def warmup(self) -> None:
        """Load models ahead of the first call. Optional."""
