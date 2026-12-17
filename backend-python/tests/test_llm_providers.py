"""LLM providers against mocked HTTP: request shape, stream parsing, message conversion."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from anthropic.types.beta import BetaTextBlock, BetaThinkingBlock, BetaToolUseBlock

from spinx_backend.providers.llm.anthropic_provider import (
    AnthropicProvider,
    from_api_content,
    to_api_messages,
)
from spinx_backend.providers.llm.base import (
    ChatMessage,
    LLMProviderError,
    LLMRefusalError,
    LLMRequest,
    OpaquePart,
    Role,
    TextDelta,
    TextPart,
    ThinkingSummary,
    ToolResultPart,
    ToolSpec,
    ToolUsePart,
    ToolUseRequested,
    TurnCompleted,
    UsageReport,
)
from spinx_backend.providers.llm.ollama import OllamaProvider, to_ollama_messages

TOOL = ToolSpec("get_metrics", "Chỉ số", {"type": "object", "properties": {}})


def _sse(*events: dict[str, Any]) -> bytes:
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events
    ).encode()


def _message_start() -> dict[str, Any]:
    return {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        },
    }


TOOL_STREAM = _sse(
    _message_start(),
    {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "thinking", "thinking": "", "signature": ""},
    },
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "thinking_delta", "thinking": "Cần lấy chỉ số."},
    },
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "signature_delta", "signature": "sig"},
    },
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "text_delta", "text": "Đang lấy."},
    },
    {"type": "content_block_stop", "index": 1},
    {
        "type": "content_block_start",
        "index": 2,
        "content_block": {"type": "tool_use", "id": "toolu_1", "name": "get_metrics", "input": {}},
    },
    {
        "type": "content_block_delta",
        "index": 2,
        "delta": {"type": "input_json_delta", "partial_json": '{"ticker": "FPT"}'},
    },
    {"type": "content_block_stop", "index": 2},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use", "stop_sequence": None},
        "usage": {"output_tokens": 42},
    },
    {"type": "message_stop"},
)


def _provider(
    body: bytes, captured: list[httpx2.Request], *, fallbacks: bool = True
) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )
    return AnthropicProvider(client=client, fallbacks=fallbacks)


def _request() -> LLMRequest:
    return LLMRequest(
        model="claude-opus-5-5",
        system="Hệ thống",
        messages=[ChatMessage(Role.USER, [TextPart("FPT?")])],
        tools=[TOOL],
        max_tokens=64_000,
        effort="high",
    )


async def test_anthropic_stream_with_thinking_and_tool_use() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(TOOL_STREAM, captured)
    events = [e async for e in provider.stream(_request())]

    body = json.loads(captured[0].content)
    assert body["thinking"] == {
        "type": "adaptive",
        "display": "summarized",
        "block_binding": {"prefix_mismatch_behavior": "drop_block"},
    }
    assert body["output_config"] == {"effort": "high"}
    assert body["fallbacks"] == "default"
    assert body["tools"][0]["eager_input_streaming"] is True
    assert "tool_choice" not in body
    assert body["cache_control"] == {"type": "ephemeral"}
    beta = captured[0].headers["anthropic-beta"]
    assert "server-side-fallback-2026-07-01" in beta
    assert "thinking-binding-controls-2026-08-01" in beta

    assert [type(e) for e in events] == [
        ThinkingSummary,
        TextDelta,
        UsageReport,
        ToolUseRequested,
        TurnCompleted,
    ]
    summary = next(e for e in events if isinstance(e, ThinkingSummary))
    assert summary.text == "Cần lấy chỉ số."
    usage = next(e for e in events if isinstance(e, UsageReport))
    assert usage.output_tokens == 42
    call = next(e for e in events if isinstance(e, ToolUseRequested))
    assert (call.call_id, call.name, dict(call.arguments)) == (
        "toolu_1",
        "get_metrics",
        {"ticker": "FPT"},
    )
    turn = events[-1]
    assert isinstance(turn, TurnCompleted)
    assert turn.stop_reason == "tool_use"
    thinking = turn.assistant_message.parts[0]
    assert isinstance(thinking, OpaquePart)
    assert thinking.payload["signature"] == "sig"  # replayed verbatim next turn

    replay = to_api_messages([turn.assistant_message])
    assert replay[0]["content"][0]["type"] == "thinking"
    assert replay[0]["content"][2] == {
        "type": "tool_use",
        "id": "toolu_1",
        "name": "get_metrics",
        "input": {"ticker": "FPT"},
    }


async def test_anthropic_fallbacks_can_be_disabled() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(TOOL_STREAM, captured, fallbacks=False)
    _ = [e async for e in provider.stream(_request())]
    body = json.loads(captured[0].content)
    assert "fallbacks" not in body
    assert "server-side-fallback" not in captured[0].headers["anthropic-beta"]


async def test_anthropic_refusal_raises() -> None:
    stream = _sse(
        _message_start(),
        {
            "type": "message_delta",
            "delta": {"stop_reason": "refusal", "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    )
    provider = _provider(stream, [])
    with pytest.raises(LLMRefusalError):
        _ = [e async for e in provider.stream(_request())]


async def test_anthropic_http_errors_are_mapped() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            401, json={"type": "error", "error": {"type": "authentication_error", "message": "x"}}
        )

    client = anthropic.AsyncAnthropic(
        api_key="bad",
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )
    with pytest.raises(LLMProviderError, match="xác thực"):
        _ = [e async for e in AnthropicProvider(client=client).stream(_request())]


def test_message_conversion_round_trip() -> None:
    blocks = [
        BetaThinkingBlock(type="thinking", thinking="tóm tắt", signature="abc"),
        BetaTextBlock(type="text", text="Xin chào"),
        BetaToolUseBlock(type="tool_use", id="toolu_9", name="calc", input={"expression": "c1"}),
    ]
    message = from_api_content(blocks)
    assert isinstance(message.parts[0], OpaquePart)
    assert message.parts[1] == TextPart("Xin chào")
    assert message.parts[2] == ToolUsePart("toolu_9", "calc", {"expression": "c1"})
    converted = to_api_messages(
        [
            message,
            ChatMessage(Role.USER, [ToolResultPart("toolu_9", '{"x":1}', is_error=True)]),
            ChatMessage(Role.ASSISTANT, [OpaquePart("local", {"type": "x"}), TextPart("")]),
        ]
    )
    assert converted[0]["content"][0] == {
        "type": "thinking",
        "thinking": "tóm tắt",
        "signature": "abc",
    }
    assert converted[1]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "toolu_9",
        "content": '{"x":1}',
        "is_error": True,
    }
    assert len(converted) == 2  # other providers' blocks and empty text are not sent


# ------------------------------------------------------------------------------ ollama


CALL = {"function": {"name": "get_metrics", "arguments": {"ticker": "FPT"}}}


def _ollama(handler: Any) -> OllamaProvider:
    return OllamaProvider(http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_ollama_tool_call_stream() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion", "tools", "thinking"]})
        bodies.append(json.loads(request.content))
        lines = [
            {"message": {"role": "assistant", "content": "", "thinking": "Cần chỉ số. "},
             "done": False},
            {"message": {"role": "assistant", "content": "", "tool_calls": [CALL]}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
             "prompt_eval_count": 33, "eval_count": 7},
        ]  # fmt: skip
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())

    request = LLMRequest(
        model="qwen3:14b",
        system="Hệ thống",
        messages=[ChatMessage(Role.USER, [TextPart("FPT?")])],
        tools=[TOOL],
        max_tokens=4096,
    )
    events = [e async for e in _ollama(handler).stream(request)]
    body = bodies[0]
    assert body["think"] is True
    assert body["options"]["num_ctx"] == 32_768
    assert body["tools"][0]["function"]["name"] == "get_metrics"
    assert body["messages"][0] == {"role": "system", "content": "Hệ thống"}
    kinds = [type(e) for e in events]
    assert kinds == [ThinkingSummary, UsageReport, ToolUseRequested, TurnCompleted]
    turn = events[-1]
    assert isinstance(turn, TurnCompleted)
    assert turn.stop_reason == "tool_use"
    call = turn.assistant_message.parts[0]
    assert isinstance(call, ToolUsePart)
    assert call.call_id.startswith("call_")

    history = to_ollama_messages(
        "",
        [
            turn.assistant_message,
            ChatMessage(Role.USER, [ToolResultPart(call.call_id, '{"ok":1}')]),
        ],
    )
    assert history[0]["tool_calls"] == [
        {"function": {"name": "get_metrics", "arguments": {"ticker": "FPT"}}}
    ]
    assert history[1] == {"role": "tool", "content": '{"ok":1}', "tool_name": "get_metrics"}


async def test_ollama_rejects_models_without_tools_and_missing_models() -> None:
    def no_tools(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"capabilities": ["completion"]})

    request = LLMRequest(model="gemma", system="", messages=[], tools=[TOOL])
    with pytest.raises(LLMProviderError, match="tool calling"):
        _ = [e async for e in _ollama(no_tools).stream(request)]

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    with pytest.raises(LLMProviderError, match="ollama pull gemma"):
        _ = [e async for e in _ollama(missing).stream(request)]

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMProviderError, match="Không kết nối được Ollama") as info:
        _ = [e async for e in _ollama(down).stream(request)]
    assert info.value.retryable
