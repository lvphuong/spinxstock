"""The server's optional embedding model: configuration, and the requests it sends (no network:
a mock transport answers)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from spinx_server.config import ServerSettings
from spinx_server.embedding import EmbeddingError, build_embedder


def settings(**values: Any) -> ServerSettings:
    values.setdefault("database_url", "postgresql+asyncpg://x@localhost/x")
    return ServerSettings(**values)


def mock(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_nothing_unless_configured() -> None:
    assert build_embedder(settings()) is None
    with pytest.raises(ValueError, match="VOYAGE_API_KEY"):
        build_embedder(settings(embed_provider="voyage"))
    with pytest.raises(ValueError, match="EMBED_DIM"):
        build_embedder(settings(embed_provider="ollama", embed_model="unknown-model"))


async def test_voyage_names_its_model_like_the_app() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        sent.append(body)
        data = [{"index": i, "embedding": [0.5, 0.5]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": data})

    embedder = build_embedder(
        settings(embed_provider="voyage", voyage_api_key="test-key", embed_dim=2), mock(handler)
    )
    assert embedder is not None
    assert (embedder.model_id, embedder.dim) == ("api:voyage/voyage-4@2", 2)
    assert await embedder.embed_documents(["a", "b"]) == [[0.5, 0.5], [0.5, 0.5]]
    assert await embedder.embed_query("q") == [0.5, 0.5]
    assert [(b["input_type"], b["output_dimension"], b["model"]) for b in sent] == [
        ("document", 2, "voyage-4"),
        ("query", 2, "voyage-4"),
    ]
    await embedder.aclose()


async def test_voyage_errors_say_whether_to_retry() -> None:
    status = {"code": 429}

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status["code"], json={"detail": "x"})

    embedder = build_embedder(
        settings(embed_provider="voyage", voyage_api_key="test-key"), mock(handler)
    )
    assert embedder is not None
    with pytest.raises(EmbeddingError) as busy:
        await embedder.embed_query("q")
    assert busy.value.retryable
    status["code"] = 401
    with pytest.raises(EmbeddingError) as refused:
        await embedder.embed_query("q")
    assert not refused.value.retryable
    assert "test-key" not in str(refused.value)


async def test_ollama_checks_what_comes_back() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"embeddings": [[0.1] * 1024 for _ in texts][:1]})

    embedder = build_embedder(
        settings(embed_provider="ollama", ollama_url="http://ollama:11434/"), mock(handler)
    )
    assert embedder is not None
    assert (embedder.model_id, embedder.dim) == ("local:ollama/bge-m3", 1024)
    assert len(await embedder.embed_query("q")) == 1024
    with pytest.raises(EmbeddingError, match="2 đoạn"):
        await embedder.embed_documents(["a", "b"])  # one vector for two texts
