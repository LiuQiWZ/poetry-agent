"""DeepSeek API client implemented via OpenAI-compatible SDK."""

from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, OpenAIError

from app.core.config import Settings, get_settings
from app.core.logger import get_logger
from app.integrations.llm.base import (
    BaseLLMClient,
    LLMClientError,
    LLMMessage,
    LLMResponse,
    LLMTimeoutError,
    LLMToolCall,
)

logger = get_logger(__name__)


class DeepSeekClient(BaseLLMClient):
    """DeepSeek chat completion client with timeout handling and secret-safe logging."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: int | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        settings: Settings | None = None,
        client: Any = None,
    ) -> None:
        cfg = settings or get_settings()
        self._api_key = (api_key if api_key is not None else cfg.deepseek_api_key).strip()
        self._base_url = (base_url if base_url is not None else cfg.deepseek_base_url).strip()
        self._model = (model if model is not None else cfg.deepseek_model).strip()
        self._timeout = timeout_seconds if timeout_seconds is not None else cfg.llm_timeout_seconds
        self._temperature = temperature if temperature is not None else cfg.llm_temperature
        self._max_tokens = max_tokens if max_tokens is not None else cfg.llm_max_tokens
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise LLMClientError("DEEPSEEK_API_KEY is not configured")
        if not self._model:
            raise LLMClientError("DEEPSEEK_MODEL is not configured")

        self._client = OpenAI(
            api_key=self._api_key,
            base_url=self._base_url or "https://api.deepseek.com",
            timeout=float(self._timeout),
            max_retries=1,
        )
        return self._client

    def _sanitize_error_text(self, text: str) -> str:
        if self._api_key and self._api_key in text:
            return text.replace(self._api_key, "***REDACTED***")
        return text

    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        """Send messages to DeepSeek chat completions endpoint and normalize the response."""
        client = self._get_client()
        if not self._model:
            raise LLMClientError("DEEPSEEK_MODEL is not configured")

        request_kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [msg.to_openai_dict() for msg in messages],
            "temperature": temperature if temperature is not None else self._temperature,
            "max_tokens": max_tokens if max_tokens is not None else self._max_tokens,
            "timeout": float(timeout if timeout is not None else self._timeout),
        }
        if tools:
            request_kwargs["tools"] = tools
            request_kwargs["tool_choice"] = "auto"

        try:
            completion = client.chat.completions.create(**request_kwargs)
        except APITimeoutError as exc:
            logger.warning("DeepSeek API request timed out after %ss", request_kwargs["timeout"])
            raise LLMTimeoutError("LLM request timed out") from exc
        except APIStatusError as exc:
            logger.error(
                "DeepSeek API returned error status=%s: %s",
                exc.status_code,
                self._sanitize_error_text(str(exc)),
            )
            raise LLMClientError(f"LLM upstream status error ({exc.status_code})") from exc
        except (APIConnectionError, OpenAIError) as exc:
            logger.error("DeepSeek API request failed: %s", self._sanitize_error_text(str(exc)))
            raise LLMClientError("LLM request failed") from exc

        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise LLMClientError("LLM returned empty choices")

        message = choices[0].message
        raw_tool_calls = getattr(message, "tool_calls", None) or []
        parsed_tool_calls = [
            LLMToolCall(
                id=tc.id,
                name=tc.function.name,
                arguments=tc.function.arguments or "{}",
            )
            for tc in raw_tool_calls
        ]

        usage_obj = getattr(completion, "usage", None)
        usage: dict[str, int] = {}
        if usage_obj is not None:
            usage = {
                "prompt_tokens": int(getattr(usage_obj, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(usage_obj, "completion_tokens", 0) or 0),
                "total_tokens": int(getattr(usage_obj, "total_tokens", 0) or 0),
            }

        return LLMResponse(
            content=(getattr(message, "content", None) or "").strip(),
            tool_calls=parsed_tool_calls,
            model=getattr(completion, "model", None) or self._model,
            usage=usage,
        )
