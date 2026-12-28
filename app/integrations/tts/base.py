"""Unified TTS client interface and error types."""

from abc import ABC, abstractmethod
from dataclasses import dataclass


class TTSClientError(RuntimeError):
    """Raised when a TTS API call fails or returns invalid audio."""


class TTSTimeoutError(TTSClientError):
    """Raised when a TTS API request times out."""


@dataclass(slots=True)
class TTSSynthesisResult:
    """Normalized synthesized audio payload returned by a TTS provider."""

    audio_bytes: bytes
    audio_format: str  # "wav" | "pcm" | "opus"
    voice_id: str


class BaseTTSClient(ABC):
    """Abstract text-to-speech client decoupled from business services."""

    @abstractmethod
    def synthesize(
        self,
        text: str,
        *,
        voice_id: str | None = None,
        audio_format: str = "wav",
        timeout: int | None = None,
    ) -> TTSSynthesisResult:
        """Convert text into audio bytes."""
