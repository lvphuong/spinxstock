"""Chunking, hybrid retrieval, indexing after ingest, and the embedding providers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from spinx_backend.contracts.documents import PageQuality
from spinx_backend.documents.layout import PageText, TextBox, TextSource
from spinx_backend.providers.embeddings.base import EmbeddingError
from spinx_backend.providers.embeddings.ollama import OllamaEmbeddings
from spinx_backend.providers.embeddings.voyage import VoyageEmbeddings
from spinx_backend.rag.chunking import chunk_pages
from spinx_backend.rag.store import fts_query
from spinx_backend.runtime import Runtime
from tests.fakes import FakeEmbeddings
from tests.test_api import parse_sse
from tests.test_api_data import _ingest
from tests.test_doc_excel import _workbook


def _page(number: int, lines: Sequence[str], gap_after: frozenset[int] = frozenset()) -> PageText:
    boxes = []
    y = 50.0
    for i, line in enumerate(lines):
        boxes.append(TextBox(50, y, 50 + 6 * len(line), y + 10, line))
        y += 30 if i in gap_after else 12
    return PageText(number, 600, 900, tuple(boxes), TextSource.TEXT_LAYER, PageQuality.TEXT_OK)


def test_chunks_stay_on_their_page_and_keep_the_heading() -> None:
    body = "Tiền gửi ngân hàng có kỳ hạn dưới ba tháng được trình bày như sau đây. " * 3
    pages = [
        _page(1, ["5. TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN", body, body], frozenset({1})),
        _page(2, [body, "6. ĐẦU TƯ TÀI CHÍNH NGẮN HẠN", body]),
    ]
    chunks = chunk_pages(pages, target_chars=300)
    assert {c.page for c in chunks} == {1, 2}
    assert all(c.text for c in chunks)
    assert chunks[0].heading == "5. TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN"
    page2 = [c for c in chunks if c.page == 2]
    assert page2[0].heading == "5. TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN"  # carried over
    assert page2[-1].heading == "6. ĐẦU TƯ TÀI CHÍNH NGẮN HẠN"
    assert [c.seq for c in chunks] == list(range(len(chunks)))
    assert max(len(c.text) for c in chunks) <= 2 * 300 + len(body)


def test_fts_query_is_folded_and_quoted() -> None:
    assert (
        fts_query('Tiền mặt "OR" NEAR(xy) 5') == '"tien" OR "mat" OR "or" OR "near" OR "xy" OR "5"'
    )
    assert fts_query("?!") is None


async def test_ingest_indexes_full_text_and_search_finds_it(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    events = await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    stages = {e["data"]["payload"].get("stage") for e in events if e["event"] == "job.progress"}
    assert {"indexing", "embedding"} <= stages
    doc_id = (await client.get("/v1/documents")).json()[0]["meta"]["id"]
    store = runtime.chunks()
    assert store.chunk_count(doc_id) > 0
    embeddings = runtime.embeddings()
    assert embeddings is not None
    assert store.chunks_without_vectors(embeddings.model_id) == []
    index = (await client.get(f"/v1/documents/{doc_id}")).json()["index"]
    assert index == {
        "chunks": store.chunk_count(doc_id),
        "vectors": store.chunk_count(doc_id),
        "embedding_model": embeddings.model_id,
    }

    retriever = runtime.retriever()
    hits = await retriever.search("tong cong tai san", ticker="ABC")  # no diacritics
    assert hits
    assert hits[0].document_id == doc_id
    assert set(hits[0].matched_by) == {"keyword", "vector"}
    assert hits[0].printed_page
    assert hits[0].printed_page.startswith("Sheet")
    assert await retriever.search("tổng cộng tài sản", ticker="XYZ") == []

    assert (await client.delete(f"/v1/documents/{doc_id}")).status_code == 204
    assert store.chunk_count(doc_id) == 0
    assert runtime.database().query("SELECT COUNT(*) AS n FROM chunks_fts")[0]["n"] == 0


async def test_rebuild_index_task(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    doc_id = (await client.get("/v1/documents")).json()[0]["meta"]["id"]
    store = runtime.chunks()
    before = store.chunk_count(doc_id)
    with runtime.database().transaction() as conn:  # simulate a document from Phase 2
        conn.execute("DELETE FROM chunks WHERE document_id = ?", (doc_id,))

    response = await client.post(f"/v1/documents/{doc_id}/index")
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    events = parse_sse((await client.get(f"/v1/runs/{task_id}/events")).text)
    assert events[0]["data"]["payload"]["kind"] == "index"
    assert events[-1]["event"] == "run.completed", events[-1]
    assert store.chunk_count(doc_id) == before

    missing = "0" * 64
    assert (await client.post(f"/v1/documents/{missing}/index")).status_code == 404
    assert (await client.post("/v1/documents/not-a-hash/index")).status_code == 422


class BrokenEmbeddings(FakeEmbeddings):
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbeddingError("Ollama tắt", retryable=True)

    async def embed_query(self, text: str) -> list[float]:
        raise EmbeddingError("Ollama tắt", retryable=True)


async def test_embedding_failure_keeps_keyword_search(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    runtime.embedding_provider = BrokenEmbeddings()
    events = await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    artifact = next(e for e in events if e["event"] == "artifact.created")
    assert "embedding lỗi" in artifact["data"]["payload"]["title"]
    retriever = runtime.retriever()
    hits = await retriever.search("tổng cộng tài sản", ticker="ABC")
    assert hits
    assert hits[0].matched_by == ("keyword",)
    assert retriever.warnings
    assert "ngữ nghĩa" in retriever.warnings[0]

    # once the service is back, the missing vectors are filled in
    from spinx_backend.rag.indexer import embed_pending

    added = await embed_pending(runtime.chunks(), FakeEmbeddings())
    assert added == runtime.chunks().chunk_count(hits[0].document_id)


async def test_voyage_request_shape() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        data = [{"object": "embedding", "embedding": [0.1] * 4, "index": i}
                for i in reversed(range(len(body["input"])))]  # fmt: skip
        return httpx.Response(
            200, json={"object": "list", "data": data, "usage": {"total_tokens": 3}}
        )

    voyage = VoyageEmbeddings(
        SecretStr("vk"), dim=1024, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    vectors = await voyage.embed_documents(["a", "b"])
    assert len(vectors) == 2
    body: dict[str, Any] = json.loads(seen[0].content)
    assert body == {
        "input": ["a", "b"],
        "model": "voyage-4",
        "input_type": "document",
        "output_dimension": 1024,
    }
    assert seen[0].headers["authorization"] == "Bearer vk"
    await voyage.embed_query("q")
    assert json.loads(seen[1].content)["input_type"] == "query"
    assert voyage.model_id == "api:voyage/voyage-4@1024"


async def test_ollama_embeddings() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"embeddings": [[0.0, 1.0, 0.5]] * len(texts)})

    emb = OllamaEmbeddings("bge-m3", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert emb.dim == 1024
    assert emb.model_id == "local:ollama/bge-m3"
    assert await emb.embed_query("x") == [0.0, 1.0, 0.5]

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "not found"})

    emb = OllamaEmbeddings("bge-m3", http=httpx.AsyncClient(transport=httpx.MockTransport(missing)))
    with pytest.raises(EmbeddingError, match="ollama pull bge-m3"):
        await emb.embed_documents(["x"])
