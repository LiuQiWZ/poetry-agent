"""Abstract base interface and normalized DTOs for LLM providers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class LLMClientError(Exception):
    """Raised when an LLM request fails due to configuration or upstream error."""


class LLMTimeoutError(LLMClientError):
    """Raised when an LLM request exceeds the configured timeout."""


@dataclass(slots=True)
class LLMToolCall:
    """Normalized function/tool call emitted by an LLM."""

    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class LLMMessage:
    """Normalized chat message passed to or returned from an LLM."""

    role: str
    content: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[LLMToolCall] = field(default_factory=list)

    def to_openai_dict(self) -> dict[str, Any]:
        """Serialize into OpenAI-compatible chat completion message dict."""
        payload: dict[str, Any] = {"role": self.role}
        if self.content is not None:
            payload["content"] = self.content
        if self.tool_call_id is not None:
            payload["tool_call_id"] = self.tool_call_id
        if self.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments},
                }
                for tc in self.tool_calls
            ]
        return payload


@dataclass(slots=True)
class LLMResponse:
    """Normalized chat completion response from an LLM provider."""

    content: str
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)


class BaseLLMClient(ABC):
    """Provider-agnostic LLM client interface."""

    @abstractmethod
    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        """Execute a chat completion call and return a normalized response."""
