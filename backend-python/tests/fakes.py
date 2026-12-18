"""Deterministic stand-ins for the LLM and embedding services (no network in tests)."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any, Literal

from spinx_backend.documents.text import fold
from spinx_backend.providers.llm.base import (
    ChatMessage,
    LLMCapabilities,
    LLMEvent,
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


class FakeEmbeddings:
    """Hashed bag of folded words: similar wording gives similar vectors."""

    def __init__(self, dim: int = 64) -> None:
        self._dim = dim
        self.calls = 0

    @property
    def kind(self) -> Literal["local", "api"]:
        return "local"

    @property
    def model_id(self) -> str:
        return f"local:fake/hash@{self._dim}"

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def max_batch(self) -> int:
        return 16

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for word in fold(text).split():
            vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % self._dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        return [self._vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


Step = Callable[[LLMRequest], list[LLMEvent]]


class ScriptedLLM:
    """Plays one scripted step per model turn and records every request."""

    def __init__(self, steps: list[Step], name: str = "anthropic") -> None:
        self._steps = list(steps)
        self._name = name
        self.requests: list[LLMRequest] = []

    @property
    def name(self) -> str:
        return self._name

    def capabilities(self, model: str) -> LLMCapabilities:
        return LLMCapabilities(
            tools=True, thinking=True, native_citations=False, max_context_tokens=10**6
        )

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        self.requests.append(request)
        if not self._steps:
            raise AssertionError("ScriptedLLM: no step left")
        for event in self._steps.pop(0)(request):
            yield event


def tool_turn(*calls: tuple[str, dict[str, Any]]) -> Step:
    def step(request: LLMRequest) -> list[LLMEvent]:
        base = len(request.messages)
        parts = [
            ToolUsePart(f"call_{base}_{i}", name, args) for i, (name, args) in enumerate(calls)
        ]
        events: list[LLMEvent] = [ThinkingSummary("Lấy số liệu cần thiết."), UsageReport(100, 20)]
        events += [ToolUseRequested(p.call_id, p.name, p.arguments) for p in parts]
        events.append(TurnCompleted("tool_use", ChatMessage(Role.ASSISTANT, parts), request.model))
        return events

    return step


def text_turn(write: Callable[[LLMRequest], str]) -> Step:
    def step(request: LLMRequest) -> list[LLMEvent]:
        text = write(request)
        return [
            TextDelta(text[: len(text) // 2]),
            TextDelta(text[len(text) // 2 :]),
            UsageReport(200, 300, cache_read_input_tokens=50),
            TurnCompleted("end_turn", ChatMessage(Role.ASSISTANT, [TextPart(text)]), request.model),
        ]

    return step


def tool_results(request: LLMRequest) -> dict[str, ToolResultPart]:
    """Every tool result sent so far, by call id."""
    out: dict[str, ToolResultPart] = {}
    for message in request.messages:
        for part in message.parts:
            if isinstance(part, ToolResultPart):
                out[part.call_id] = part
    return out


def tool_result_json(request: LLMRequest, name: str) -> dict[str, Any]:
    """Content of the latest result of tool ``name``."""
    calls = {
        p.call_id: p.name for m in request.messages for p in m.parts if isinstance(p, ToolUsePart)
    }
    results = [r for cid, r in tool_results(request).items() if calls.get(cid) == name]
    assert results, f"no result for {name}"
    return dict(json.loads(results[-1].content))
