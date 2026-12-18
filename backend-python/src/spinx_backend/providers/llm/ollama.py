"""A model served on this machine by Ollama (https://ollama.com), via its native ``/api/chat``.

Ollama's tool calls carry no id: ids are generated here, and a tool result goes back as a
``role: "tool"`` message naming the tool (``tool_name``). The model must support tool calling
(``capabilities`` from ``/api/show``); thinking is requested only from models that support it.
Ollama's default context window is small, so ``num_ctx`` is always set.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import structlog

from spinx_backend.providers.llm.base import (
    ChatMessage,
    LLMCapabilities,
    LLMEvent,
    LLMProviderError,
    LLMRequest,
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

PROVIDER = "local"


def to_ollama_messages(system: str, messages: Sequence[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
    names: dict[str, str] = {}
    for message in messages:
        texts = [p.text for p in message.parts if isinstance(p, TextPart) and p.text]
        if message.role is Role.ASSISTANT:
            calls = [p for p in message.parts if isinstance(p, ToolUsePart)]
            entry: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts)}
            if calls:
                entry["tool_calls"] = [
                    {"function": {"name": c.name, "arguments": dict(c.arguments)}} for c in calls
                ]
                names.update({c.call_id: c.name for c in calls})
            out.append(entry)
            continue
        for part in message.parts:
            if isinstance(part, ToolResultPart):
                out.append(
                    {
                        "role": "tool",
                        "content": part.content,
                        "tool_name": names.get(part.call_id, ""),
                    }
                )
        if texts:
            out.append({"role": "user", "content": "\n".join(texts)})
    return out


class OllamaProvider:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        *,
        num_ctx: int = 32_768,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._num_ctx = num_ctx
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0))
        self._caps: dict[str, set[str]] = {}

    @property
    def name(self) -> str:
        return PROVIDER

    def capabilities(self, model: str) -> LLMCapabilities:
        caps = self._caps.get(model, set())
        return LLMCapabilities(
            tools="tools" in caps,
            thinking="thinking" in caps,
            native_citations=False,
            max_context_tokens=self._num_ctx,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _model_caps(self, model: str) -> set[str]:
        if model not in self._caps:
            try:
                response = await self._http.post(f"{self._base}/api/show", json={"model": model})
            except httpx.TransportError as exc:
                raise LLMProviderError(
                    f"Không kết nối được Ollama tại {self._base}. Hãy cài Ollama và chạy nó.",
                    retryable=True,
                ) from exc
            if response.status_code == 404:
                raise LLMProviderError(f"Ollama chưa có model '{model}'. Chạy: ollama pull {model}")
            response.raise_for_status()
            self._caps[model] = set(response.json().get("capabilities") or [])
        return self._caps[model]

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        caps = await self._model_caps(request.model)
        if request.tools and "tools" not in caps:
            raise LLMProviderError(
                f"Model '{request.model}' không hỗ trợ tool calling; chọn model khác "
                "(ví dụ qwen3) trong Cài đặt."
            )
        body: dict[str, Any] = {
            "model": request.model,
            "messages": to_ollama_messages(request.system, request.messages),
            "stream": True,
            "options": {"num_ctx": self._num_ctx, "num_predict": request.max_tokens},
        }
        if "thinking" in caps:
            body["think"] = True
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": dict(t.input_schema),
                    },
                }
                for t in request.tools
            ]
        text: list[str] = []
        thinking: list[str] = []
        calls: list[ToolUsePart] = []
        final: dict[str, Any] = {}
        try:
            async with self._http.stream("POST", f"{self._base}/api/chat", json=body) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode(errors="replace")[:300]
                    raise LLMProviderError(f"Ollama trả lỗi {response.status_code}: {detail}")
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise LLMProviderError(f"Ollama: {chunk['error']}")
                    message = chunk.get("message") or {}
                    if piece := message.get("content"):
                        text.append(piece)
                        yield TextDelta(piece)
                    if piece := message.get("thinking"):
                        thinking.append(piece)
                    for call in message.get("tool_calls") or []:
                        function = call.get("function") or {}
                        arguments = function.get("arguments") or {}
                        if isinstance(arguments, str):
                            try:
                                arguments = json.loads(arguments)
                            except ValueError:
                                arguments = {"INVALID_JSON": arguments}
                        calls.append(
                            ToolUsePart(
                                f"call_{uuid.uuid4().hex[:12]}",
                                str(function.get("name", "")),
                                arguments if isinstance(arguments, dict) else {},
                            )
                        )
                    if chunk.get("done"):
                        final = chunk
        except httpx.TransportError as exc:
            raise LLMProviderError(
                f"Mất kết nối tới Ollama ({type(exc).__name__}).", retryable=True
            ) from exc
        if thinking:
            yield ThinkingSummary("".join(thinking).strip())
        yield UsageReport(
            input_tokens=int(final.get("prompt_eval_count") or 0),
            output_tokens=int(final.get("eval_count") or 0),
        )
        for call in calls:
            yield ToolUseRequested(call.call_id, call.name, call.arguments)
        stop = (
            "tool_use"
            if calls
            else ("max_tokens" if final.get("done_reason") == "length" else "end_turn")
        )
        parts: list[TextPart | ToolUsePart] = [TextPart("".join(text))] if text else []
        parts.extend(calls)
        log.info("ollama_turn", model=request.model, stop_reason=stop, tools=len(calls))
        yield TurnCompleted(
            stop_reason=stop,
            assistant_message=ChatMessage(Role.ASSISTANT, parts),
            model=request.model,
        )
