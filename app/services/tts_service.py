"""TTS recitation synthesis, disk caching, and ffmpeg WAV-to-OPUS conversion."""

import hashlib
import io
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings, get_settings
from app.core.constants import DEFAULT_TTS_VOICE_ID, SUPPORTED_TTS_VOICES
from app.core.logger import get_logger
from app.integrations.tts.base import BaseTTSClient, TTSClientError
from app.integrations.tts.deepseek import DeepSeekTTSClient
from app.models.poem import Poem

logger = get_logger(__name__)


@dataclass(slots=True)
class PoemAudioResult:
    """Cached or freshly generated recitation audio ready for Feishu or HTTP delivery."""

    poem_id: int
    poem_title: str
    voice_id: str
    audio_format: str  # "opus" | "wav"
    audio_bytes: bytes
    file_name: str
    duration_ms: int | None
    cache_hit: bool


def measure_wav_duration_ms(wav_bytes: bytes) -> int | None:
    """Read WAV header using stdlib wave module to compute duration in milliseconds."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if rate > 0:
                return max(100, int(round((frames / rate) * 1000)))
    except (wave.Error, EOFError):
        return None
    return None


def build_poem_speech_text(poem: Poem) -> str:
    """Build canonical recitation script strictly from database knowledge-base fields."""
    lines = [ln.strip() for ln in poem.content.splitlines() if ln.strip()]
    body = "\n".join(lines)
    return f"《{poem.title}》，{poem.dynasty}，{poem.author}。\n{body}"


class TTSService:
    """Synthesizes, caches, and transcodes Tang poem recitations to OPUS (with WAV fallback)."""

    def __init__(
        self,
        *,
        tts_client: BaseTTSClient | None = None,
        settings: Settings | None = None,
        ffmpeg_path: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.tts_client = tts_client or DeepSeekTTSClient(settings=self.settings)
        self._ffmpeg_override = ffmpeg_path

    def _resolve_ffmpeg(self) -> str | None:
        if self._ffmpeg_override is not None:
            return self._ffmpeg_override or None
        return shutil.which("ffmpeg")

    @staticmethod
    def normalize_voice_id(voice_id: str | None, default_voice: str) -> str:
        candidate = (voice_id or default_voice or DEFAULT_TTS_VOICE_ID).strip().lower()
        if candidate in SUPPORTED_TTS_VOICES:
            return candidate
        return default_voice if default_voice in SUPPORTED_TTS_VOICES else DEFAULT_TTS_VOICE_ID

    def _convert_wav_to_opus(self, wav_path: Path, opus_path: Path) -> bool:
        ffmpeg_bin = self._resolve_ffmpeg()
        if not ffmpeg_bin:
            return False

        tmp_opus = opus_path.with_suffix(".opus.tmp")
        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(wav_path),
            "-acodec",
            "libopus",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "opus",
            str(tmp_opus),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=30)
            tmp_opus.replace(opus_path)
            return True
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("ffmpeg wav->opus conversion failed, falling back to wav: %s", exc)
            if tmp_opus.exists():
                tmp_opus.unlink(missing_ok=True)
            return False

    def get_or_synthesize_poem_audio(
        self,
        poem: Poem,
        *,
        voice_id: str | None = None,
        prefer_opus: bool = True,
    ) -> PoemAudioResult:
        """Return cached or synthesized OPUS/WAV audio for a poem."""
        if not self.settings.tts_enabled:
            raise TTSClientError("TTS feature is disabled via TTS_ENABLED=false")

        voice = self.normalize_voice_id(voice_id, self.settings.tts_voice_id)
        speech_text = build_poem_speech_text(poem)
        digest = hashlib.sha256(f"{voice}:{speech_text}".encode("utf-8")).hexdigest()[:12]

        cache_dir = Path(self.settings.tts_cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        stem = f"poem_{poem.sequence_no:03d}_{poem.id}_{voice}_{digest}"
        wav_path = cache_dir / f"{stem}.wav"
        opus_path = cache_dir / f"{stem}.opus"

        if prefer_opus and opus_path.exists():
            duration_ms = (
                measure_wav_duration_ms(wav_path.read_bytes()) if wav_path.exists() else None
            )
            return PoemAudioResult(
                poem_id=poem.id,
                poem_title=poem.title,
                voice_id=voice,
                audio_format="opus",
                audio_bytes=opus_path.read_bytes(),
                file_name=f"{poem.title}.opus",
                duration_ms=duration_ms,
                cache_hit=True,
            )

        cache_hit = wav_path.exists()
        if cache_hit:
            wav_bytes = wav_path.read_bytes()
        else:
            synth = self.tts_client.synthesize(
                speech_text,
                voice_id=voice,
                audio_format="wav",
                timeout=self.settings.tts_timeout_seconds,
            )
            wav_bytes = synth.audio_bytes
            wav_path.write_bytes(wav_bytes)

        duration_ms = measure_wav_duration_ms(wav_bytes)

        if prefer_opus and self._convert_wav_to_opus(wav_path, opus_path):
            return PoemAudioResult(
                poem_id=poem.id,
                poem_title=poem.title,
                voice_id=voice,
                audio_format="opus",
                audio_bytes=opus_path.read_bytes(),
                file_name=f"{poem.title}.opus",
                duration_ms=duration_ms,
                cache_hit=cache_hit,
            )

        return PoemAudioResult(
            poem_id=poem.id,
            poem_title=poem.title,
            voice_id=voice,
            audio_format="wav",
            audio_bytes=wav_bytes,
            file_name=f"{poem.title}.wav",
            duration_ms=duration_ms,
            cache_hit=cache_hit,
        )
