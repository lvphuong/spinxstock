"""Live model calls, skipped unless explicitly enabled (they are billed / need a local model).

$env:SPINX_LIVE_ANTHROPIC = "1"   # uses ANTHROPIC_API_KEY or an `ant auth login` profile
$env:SPINX_LIVE_OLLAMA = "qwen3:14b"
uv run pytest tests/test_llm_live.py -s
"""

from __future__ import annotations

import os

import pytest

from spinx_backend.providers.llm.base import (
    ChatMessage,
    LLMProvider,
    LLMRequest,
    Role,
    TextPart,
    ToolSpec,
    ToolUseRequested,
    TurnCompleted,
)

TOOL = ToolSpec(
    "get_metrics",
    "Chỉ số tài chính của một mã cổ phiếu.",
    {
        "type": "object",
        "properties": {"ticker": {"type": "string"}},
        "required": ["ticker"],
        "additionalProperties": False,
    },
)


async def _one_tool_turn(provider: LLMProvider, model: str) -> None:
    request = LLMRequest(
        model=model,
        system="Dùng công cụ để lấy số liệu trước khi trả lời.",
        messages=[
            ChatMessage(Role.USER, [TextPart("ROE của FPT là bao nhiêu? Dùng get_metrics.")])
        ],
        tools=[TOOL],
        max_tokens=4_000,
        effort="low",
    )
    events = [e async for e in provider.stream(request)]
    calls = [e for e in events if isinstance(e, ToolUseRequested)]
    assert calls, events
    assert calls[0].name == "get_metrics"
    assert str(calls[0].arguments.get("ticker", "")).upper() == "FPT"
    assert isinstance(events[-1], TurnCompleted)


@pytest.mark.skipif(not os.environ.get("SPINX_LIVE_ANTHROPIC"), reason="billed call")
async def test_live_anthropic_tool_turn() -> None:
    from spinx_backend.providers.llm.anthropic_provider import AnthropicProvider

    provider = AnthropicProvider()
    try:
        await _one_tool_turn(provider, "claude-opus-5-5")
    finally:
        await provider.aclose()


@pytest.mark.skipif(not os.environ.get("SPINX_LIVE_OLLAMA"), reason="needs a running Ollama")
async def test_live_ollama_tool_turn() -> None:
    from spinx_backend.providers.llm.ollama import OllamaProvider

    provider = OllamaProvider()
    try:
        await _one_tool_turn(provider, os.environ["SPINX_LIVE_OLLAMA"])
    finally:
        await provider.aclose()
