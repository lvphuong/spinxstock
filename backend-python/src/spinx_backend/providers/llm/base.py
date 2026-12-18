"""Provider-neutral LLM interface.

The agent loop (Phase 3) talks only to :class:`LLMProvider`. Two implementations are planned:
``AnthropicProvider`` (official ``anthropic`` SDK, default model ``claude-opus-5-5``) and
``LocalProvider`` (a model served on this machine). Citation enforcement and the numeric
grounding check run in the application layer, so they hold for every provider, including local
models that have no native citation support.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Role(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True)
class TextPart:
    text: str


@dataclass(frozen=True, slots=True)
class ToolUsePart:
    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResultPart:
    call_id: str
    content: str
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class OpaquePart:
    """Provider-specific block that must be sent back unchanged (e.g. thinking blocks)."""

    provider: str
    payload: Mapping[str, Any]


MessagePart = TextPart | ToolUsePart | ToolResultPart | OpaquePart


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    parts: Sequence[MessagePart]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """What the model sees of a tool. Runtime behaviour lives in ``ToolSettings``."""

    name: str
    description: str
    input_schema: Mapping[str, Any]
    strict: bool = True


@dataclass(frozen=True, slots=True)
class LLMCapabilities:
    tools: bool
    thinking: bool
    native_citations: bool
    max_context_tokens: int


@dataclass(frozen=True, slots=True)
class LLMRequest:
    model: str
    system: str
    messages: Sequence[ChatMessage]
    tools: Sequence[ToolSpec] = ()
    max_tokens: int = 64_000
    effort: Effort | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------- streamed events


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ThinkingSummary:
    text: str


@dataclass(frozen=True, slots=True)
class ToolUseRequested:
    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class UsageReport:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    """End of one model turn. ``assistant_message`` is appended verbatim to the history."""

    stop_reason: str
    assistant_message: ChatMessage
    model: str | None = None  # the model that actually answered (differs after a fallback)


LLMEvent = TextDelta | ThinkingSummary | ToolUseRequested | UsageReport | TurnCompleted


class LLMProviderError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMRefusalError(LLMProviderError):
    """The model (and any fallback) declined the request for policy reasons."""


@runtime_checkable
class LLMProvider(Protocol):
    @property
    def name(self) -> str: ...

    def capabilities(self, model: str) -> LLMCapabilities: ...

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        """Stream one model turn. Raises :class:`LLMProviderError` on provider failure."""
        ...
