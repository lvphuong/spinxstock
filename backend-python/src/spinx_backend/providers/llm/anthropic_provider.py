"""Claude through the official ``anthropic`` SDK (Messages API, streamed, client-side tools).

Request shape for Claude Opus 5.5 (the default model):

* Thinking is always on; depth is set with ``output_config.effort``. ``display: "summarized"``
  returns readable reasoning summaries and the progress notes the model writes between tool
  calls, which the UI shows as ``thinking.summary`` events.
* Thinking blocks are bound to the conversation: every assistant turn is replayed verbatim
  (``OpaquePart``) and the history is append-only. ``prefix_mismatch_behavior: "drop_block"``
  makes a mismatch drop the stale block instead of failing the request.
* ``tool_choice`` stays ``auto`` (forced tool use is rejected by this model).
* Tools stream their input eagerly; inputs are validated by the agent before running.
* Server-side refusal fallback (``fallbacks: "default"``) is on unless disabled in settings; a
  ``refusal`` that survives it ends the turn with :class:`LLMRefusalError`.
* Automatic prompt caching (top-level ``cache_control``) caches the growing conversation prefix.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

import anthropic
import structlog
from pydantic import SecretStr

from spinx_backend.providers.llm.base import (
    ChatMessage,
    LLMCapabilities,
    LLMEvent,
    LLMProviderError,
    LLMRefusalError,
    LLMRequest,
    OpaquePart,
    Role,
    TextDelta,
    TextPart,
    ThinkingSummary,
    ToolResultPart,
    ToolUsePart,
    ToolUseRequested,
    TurnCompleted,
    UsageReport,
)

log = structlog.get_logger(__name__)

PROVIDER = "anthropic"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
BINDING_BETA = "thinking-binding-controls-2026-08-01"
MAX_JSON_RETRIES = 2


def to_api_messages(messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        content: list[dict[str, Any]] = []
        for part in message.parts:
            if isinstance(part, TextPart):
                if part.text:
                    content.append({"type": "text", "text": part.text})
            elif isinstance(part, ToolUsePart):
                content.append(
                    {
                        "type": "tool_use",
                        "id": part.call_id,
                        "name": part.name,
                        "input": dict(part.arguments),
                    }
                )
            elif isinstance(part, ToolResultPart):
                content.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": part.call_id,
                        "content": part.content,
                        "is_error": part.is_error,
                    }
                )
            elif part.provider == PROVIDER:
                content.append(dict(part.payload))
        if content:
            out.append({"role": message.role.value, "content": content})
    return out


def from_api_content(blocks: Sequence[Any]) -> ChatMessage:
    """The assistant turn as it must be replayed: text and tool calls as neutral parts, every
    other block (thinking, redacted thinking, fallback markers...) verbatim and in order."""
    parts: list[TextPart | ToolUsePart | OpaquePart] = []
    for block in blocks:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(TextPart(block.text))
        elif kind == "tool_use":
            arguments = block.input if isinstance(block.input, dict) else {}
            parts.append(ToolUsePart(block.id, block.name, arguments))
        else:
            payload = block.to_dict() if hasattr(block, "to_dict") else dict(block)
            parts.append(OpaquePart(PROVIDER, payload))
    return ChatMessage(Role.ASSISTANT, parts)


def _error(exc: Exception) -> LLMProviderError:
    if isinstance(exc, anthropic.AuthenticationError):
        return LLMProviderError(
            "Anthropic từ chối xác thực. Nhập API key trong Cài đặt, hoặc đăng nhập bằng "
            "`ant auth login` khi chạy ở chế độ phát triển."
        )
    if isinstance(exc, anthropic.PermissionDeniedError):
        return LLMProviderError(f"Tài khoản Anthropic không có quyền dùng model này: {exc}")
    if isinstance(exc, anthropic.RateLimitError):
        return LLMProviderError("Anthropic đang giới hạn tần suất; thử lại sau.", retryable=True)
    if isinstance(exc, anthropic.BadRequestError):
        return LLMProviderError(f"Yêu cầu tới Anthropic không hợp lệ: {exc}")
    if isinstance(exc, anthropic.APIStatusError):
        return LLMProviderError(
            f"Anthropic trả lỗi {exc.status_code}: {exc}", retryable=exc.status_code >= 500
        )
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMProviderError("Không kết nối được Anthropic API.", retryable=True)
    return LLMProviderError(f"Lỗi khi gọi Anthropic: {type(exc).__name__}: {exc}")


class AnthropicProvider:
    def __init__(
        self,
        api_key: SecretStr | None = None,
        *,
        fallbacks: bool = True,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        # Without a key the SDK resolves ANTHROPIC_API_KEY / an `ant auth login` profile.
        self._client = client or (
            anthropic.AsyncAnthropic(api_key=api_key.get_secret_value())
            if api_key is not None
            else anthropic.AsyncAnthropic()
        )
        self._fallbacks = fallbacks

    @property
    def name(self) -> str:
        return PROVIDER

    def capabilities(self, model: str) -> LLMCapabilities:
        return LLMCapabilities(
            tools=True, thinking=True, native_citations=False, max_context_tokens=1_000_000
        )

    async def aclose(self) -> None:
        await self._client.close()

    def build_params(self, request: LLMRequest) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": to_api_messages(request.messages),
            "thinking": {
                "type": "adaptive",
                "display": "summarized",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            },
            "cache_control": {"type": "ephemeral"},
            "betas": [BINDING_BETA],
        }
        if request.effort:
            params["output_config"] = {"effort": request.effort}
        if request.tools:
            params["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": dict(tool.input_schema),
                    "eager_input_streaming": True,
                }
                for tool in request.tools
            ]
        if self._fallbacks:
            params["betas"] = [*params["betas"], FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        params = self.build_params(request)
        for attempt in range(MAX_JSON_RETRIES + 1):
            thinking: dict[int, list[str]] = {}
            try:
                async with self._client.beta.messages.stream(**params) as stream:
                    async for raw_event in stream:
                        event: Any = raw_event
                        etype = getattr(event, "type", "")
                        if etype == "content_block_delta":
                            delta = event.delta
                            if delta.type == "text_delta":
                                yield TextDelta(delta.text)
                            elif delta.type == "thinking_delta":
                                thinking.setdefault(event.index, []).append(delta.thinking)
                        elif etype == "content_block_stop" and event.index in thinking:
                            text = "".join(thinking.pop(event.index)).strip()
                            if text:
                                yield ThinkingSummary(text)
                    final = await stream.get_final_message()
            except ValueError:
                # tool input the SDK could not parse at all: no tool_use id to answer, re-issue
                log.warning("anthropic_tool_json_unparseable", attempt=attempt)
                if attempt >= MAX_JSON_RETRIES:
                    raise LLMProviderError("Model trả về tham số công cụ không đọc được.") from None
                continue
            except anthropic.APIError as exc:
                raise _error(exc) from exc
            break
        usage = final.usage
        yield UsageReport(
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_input_tokens=usage.cache_read_input_tokens or 0,
            cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
        )
        log.info(
            "anthropic_turn",
            model=final.model,
            stop_reason=final.stop_reason,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read=usage.cache_read_input_tokens,
            request_id=getattr(final, "_request_id", None),
        )
        if final.stop_reason == "refusal":
            details = getattr(final, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise LLMRefusalError(
                "Model từ chối thực hiện yêu cầu"
                + (f" (nhóm chính sách: {category})" if category else "")
                + ". Hãy diễn đạt lại câu hỏi."
            )
        message = from_api_content(final.content)
        for part in message.parts:
            if isinstance(part, ToolUsePart):
                yield ToolUseRequested(part.call_id, part.name, part.arguments)
        yield TurnCompleted(
            stop_reason=final.stop_reason or "end_turn",
            assistant_message=message,
            model=final.model,
        )
