"""DeepSeek TTS HTTP API client implementation."""

import httpx

from app.core.config import Settings, get_settings
from app.core.constants import DEFAULT_TTS_VOICE_ID
from app.integrations.tts.base import (
    BaseTTSClient,
    TTSClientError,
    TTSSynthesisResult,
    TTSTimeoutError,
)


def _build_tts_endpoint(raw_base_url: str) -> str:
    base = raw_base_url.strip().rstrip("/")
    if not base:
        base = "https://api.deepseek.com"
    if base.endswith("/v1/tools/tts"):
        return base
    if base.endswith("/v1"):
        return f"{base}/tools/tts"
    return f"{base}/v1/tools/tts"


class DeepSeekTTSClient(BaseTTSClient):
    """Calls DeepSeek POST /v1/tools/tts using configured API key and timeout."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        voice_id: str | None = None,
        timeout: int | None = None,
        settings: Settings | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self._api_key = (
            api_key if api_key is not None else (cfg.tts_api_key or cfg.deepseek_api_key)
        ).strip()
        raw_base = base_url if base_url is not None else (cfg.tts_base_url or cfg.deepseek_base_url)
        self._endpoint = _build_tts_endpoint(raw_base)
        self._voice_id = (voice_id if voice_id is not None else cfg.tts_voice_id).strip() or DEFAULT_TTS_VOICE_ID
        self._timeout = timeout if timeout is not None else cfg.tts_timeout_seconds
        self._http_client = http_client

    def _sanitize(self, message: str) -> str:
        if self._api_key and self._api_key in message:
            return message.replace(self._api_key, "***REDACTED***")
        return message

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str | None = None,
        audio_format: str = "wav",
        timeout: int | None = None,
    ) -> TTSSynthesisResult:
        """Synthesize Mandarin speech via DeepSeek TTS REST API."""
        if not self._api_key:
            raise TTSClientError("DEEPSEEK_API_KEY / TTS_API_KEY is not configured")
        cleaned_text = text.strip()
        if not cleaned_text:
            raise TTSClientError("TTS input text cannot be empty")

        selected_voice = (voice_id or self._voice_id).strip() or DEFAULT_TTS_VOICE_ID
        req_timeout = timeout or self._timeout
        payload = {
            "text": cleaned_text,
            "voice_id": selected_voice,
            "format": audio_format,
            "filter_markdown": True,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    self._endpoint,
                    headers=headers,
                    json=payload,
                    timeout=req_timeout,
                )
            else:
                with httpx.Client(timeout=req_timeout) as client:
                    resp = client.post(
                        self._endpoint,
                        headers=headers,
                        json=payload,
                    )
        except httpx.TimeoutException as exc:
            raise TTSTimeoutError(
                f"DeepSeek TTS request timed out: {self._sanitize(str(exc))}"
            ) from exc
        except httpx.HTTPError as exc:
            raise TTSClientError(
                f"DeepSeek TTS HTTP error: {self._sanitize(str(exc))}"
            ) from exc

        if resp.status_code != 200:
            err_preview = self._sanitize(resp.text[:300])
            raise TTSClientError(
                f"DeepSeek TTS failed with status={resp.status_code}: {err_preview}"
            )

        content_type = resp.headers.get("content-type", "").lower()
        audio_bytes = resp.content
        if not audio_bytes or "application/json" in content_type:
            raise TTSClientError(
                f"DeepSeek TTS returned invalid audio payload (content-type={content_type})"
            )

        return TTSSynthesisResult(
            audio_bytes=audio_bytes,
            audio_format=audio_format,
            voice_id=selected_voice,
        )
