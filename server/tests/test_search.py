"""Search over every member's documents: keyword on folded text, vectors within one model, RRF;
the optional server model (query embedding and the worker); the per-model HNSW index; report
search."""

from __future__ import annotations

import asyncio
import hashlib
import io
import math
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Text, cast, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.team import (
    SearchMatch,
    TeamChunk,
    TeamReportList,
    TeamRole,
    TeamSearchResult,
    TeamServerInfo,
    chunk_set_digest,
)
from spinx_contracts.text import fold
from spinx_server.admin_cli import main as admin_main
from spinx_server.db import chunk_vectors, chunks, documents, users, vector_sets
from spinx_server.embedding import EmbeddingError
from spinx_server.worker import run_once
from tests.conftest import bearer, make_user, token_for
from tests.test_documents import PDF, meta_for, vector
from tests.test_reports import report

SEARCH = "/api/v1/search"
OTHER = b"%PDF-1.7\n" + b"z" * 5000 + b"\n%%EOF\n"
CHUNKS = [
    {"seq": 0, "page": 3, "heading": "Thuyết minh 15", "text": "Nợ vay ngắn hạn tăng mạnh."},
    {"seq": 1, "page": 4, "text": "Doanh thu thuần từ bán thép tăng 12%."},
    {"seq": 2, "page": 5, "text": "Chi phi lai vay giam"},  # OCR without diacritics
]
OTHER_CHUNKS = [{"seq": 0, "page": 1, "text": "No vay dai han cua cong ty me."}]


@pytest.fixture
async def member(client: httpx.AsyncClient, engine: AsyncEngine) -> dict[str, str]:
    user_id = await make_user(engine, "alice", role=TeamRole.MEMBER)
    async with engine.begin() as conn:
        await conn.execute(update(users).where(users.c.id == user_id).values(display_name="Alice"))
    return bearer(await token_for(client, "alice"))


async def store(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    content: bytes,
    items: list[dict[str, Any]],
    **meta: Any,
) -> str:
    sha = hashlib.sha256(content).hexdigest()
    registered = await client.put(
        f"/api/v1/documents/{sha}", json=meta_for(content, **meta), headers=auth
    )
    assert registered.status_code == 201, registered.text
    body = {"chunker_version": 1, "chunks": items}
    stored = await client.put(f"/api/v1/documents/{sha}/chunks", json=body, headers=auth)
    assert stored.status_code == 201, stored.text
    return sha


async def put_vectors(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    sha: str,
    items: list[dict[str, Any]],
    model_id: str,
    values: dict[int, Sequence[float]],
) -> None:
    body = {
        "chunker_version": 1,
        "chunk_set_sha256": chunk_set_digest([TeamChunk.model_validate(c) for c in items]),
        "model_id": model_id,
        "dim": len(next(iter(values.values()))),
        "vectors": [{"seq": s, "data": vector(*v)} for s, v in values.items()],
    }
    response = await client.put(f"/api/v1/documents/{sha}/vectors", json=body, headers=auth)
    assert response.status_code == 201, response.text


async def search(client: httpx.AsyncClient, auth: dict[str, str], **body: Any) -> TeamSearchResult:
    response = await client.post(SEARCH, json=body, headers=auth)
    assert response.status_code == 200, response.text
    return TeamSearchResult.model_validate(response.json())


class FakeEmbedder:
    """The server's own model in tests: a vector per known word, nothing over the network."""

    WORDS = ("vay", "thep", "lai")

    def __init__(self, model_id: str = "test:fake@3") -> None:
        self.model_id = model_id
        self.dim = 3
        self.max_batch = 2
        self.calls: list[list[str]] = []
        self.fail: EmbeddingError | None = None

    def _vector(self, text_: str) -> list[float]:
        words = fold(text_).split()
        values = [float(words.count(w)) + 0.01 for w in self.WORDS]
        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if self.fail is not None:
            raise self.fail
        self.calls.append(list(texts))
        return [self._vector(t) for t in texts]

    async def embed_query(self, text_: str) -> list[float]:
        if self.fail is not None:
            raise self.fail
        return self._vector(text_)

    async def aclose(self) -> None:
        return None


async def test_search_needs_a_session(client: httpx.AsyncClient) -> None:
    assert (await client.post(SEARCH, json={"query": "nợ vay"})).status_code == 401


async def test_keywords_are_folded_like_the_app(
    client: httpx.AsyncClient, member: dict[str, str], engine: AsyncEngine
) -> None:
    sha = await store(client, member, PDF, CHUNKS)
    other = await store(
        client, member, OTHER, OTHER_CHUNKS, ticker="HSG", period="2025FY", doc_type="bctc_annual"
    )
    found = await search(client, member, query="Nợ VAY")
    ranked = [(h.document_id, h.seq) for h in found.hits]
    assert set(ranked[:2]) == {(sha, 0), (other, 0)}  # both words
    assert ranked[2:] == [(sha, 2)]  # one of them
    assert found.hits[0].matched_by == [SearchMatch.KEYWORD]
    assert found.vector_model is None
    hit = next(h for h in found.hits if (h.document_id, h.seq) == (sha, 0))
    assert (hit.file_name, hit.ticker, hit.period, hit.page) == (
        "HPG_2025Q3.pdf",
        "HPG",
        "2025Q3",
        3,
    )
    assert (hit.heading, hit.uploaded_by) == ("Thuyết minh 15", "Alice")
    # the heading is searched too, the OCR text without diacritics matches an accented query
    assert {h.seq for h in (await search(client, member, query="thuyết minh")).hits} == {0}
    assert {h.seq for h in (await search(client, member, query="chi phí lãi")).hits} == {2}

    def keys(result: TeamSearchResult) -> set[tuple[str, int]]:
        return {(h.document_id, h.seq) for h in result.hits}

    assert keys(await search(client, member, query="nợ vay", tickers=["HSG"])) == {(other, 0)}
    assert keys(await search(client, member, query="nợ vay", doc_types=["bctc_annual"])) == {
        (other, 0)
    }
    assert keys(await search(client, member, query="nợ vay", periods=["2025Q3"])) == {
        (sha, 0),
        (sha, 2),
    }
    assert len((await search(client, member, query="nợ vay", k=1)).hits) == 1
    assert (await search(client, member, query="?!")).hits == []
    # a withdrawn document is never found
    async with engine.begin() as conn:
        await conn.execute(
            update(documents).where(documents.c.sha256 == other).values(withdrawn_at=text("now()"))
        )
    assert keys(await search(client, member, query="nợ vay")) == {(sha, 0), (sha, 2)}


async def test_vectors_rank_within_their_model(
    client: httpx.AsyncClient, member: dict[str, str]
) -> None:
    sha = await store(client, member, PDF, CHUNKS)
    await put_vectors(
        client, member, sha, CHUNKS, "m@3", {0: (1, 0, 0), 1: (0, 1, 0), 2: (0, 0, 1)}
    )
    # no word in common with any chunk: only the vector half can find the steel chunk
    found = await search(
        client, member, query="sản lượng", model_id="m@3", query_vector=vector(0.1, 0.9, 0)
    )
    assert found.vector_model == "m@3"
    assert found.hits[0].seq == 1
    assert found.hits[0].matched_by == [SearchMatch.VECTOR]
    both = await search(
        client, member, query="nợ vay", model_id="m@3", query_vector=vector(1, 0, 0)
    )
    assert both.hits[0].seq == 0
    assert both.hits[0].matched_by == [SearchMatch.KEYWORD, SearchMatch.VECTOR]
    # a model the server has no vectors of: keyword only, and the reply says so
    unknown = await search(
        client, member, query="nợ vay", model_id="other@3", query_vector=vector(1, 0, 0)
    )
    assert unknown.vector_model is None
    assert len(unknown.notes) == 1
    assert "other@3" in unknown.notes[0]
    wrong = await client.post(
        SEARCH,
        json={"query": "nợ vay", "model_id": "m@3", "query_vector": vector(1, 0)},
        headers=member,
    )
    assert wrong.status_code == 422
    alone = await client.post(SEARCH, json={"query": "nợ vay", "model_id": "m@3"}, headers=member)
    assert alone.status_code == 422


async def test_the_server_model_embeds_queries_and_fills_vectors(
    app: FastAPI, client: httpx.AsyncClient, member: dict[str, str], engine: AsyncEngine
) -> None:
    embedder = FakeEmbedder()
    app.state.embedder = embedder
    sha = await store(client, member, PDF, CHUNKS)
    other = await store(client, member, OTHER, OTHER_CHUNKS, ticker="HSG")
    meta = TeamServerInfo.model_validate((await client.get("/api/v1/meta")).json())
    assert (meta.features.search, meta.features.embedding_model) == (True, embedder.model_id)
    assert meta.features.vector_models == []
    before = await search(client, member, query="thép")
    assert before.vector_model is None
    assert "chưa có vector" in before.notes[0]

    # a member already uploaded one vector of the server's model: the worker keeps it
    await put_vectors(client, member, sha, CHUNKS, embedder.model_id, {0: (0.6, 0.8, 0)})
    async with engine.begin() as conn:
        await conn.execute(
            update(documents).where(documents.c.sha256 == other).values(withdrawn_at=text("now()"))
        )
    assert await run_once(engine, embedder, set()) == 2
    assert await run_once(engine, embedder, set()) is None  # the withdrawn one is left alone
    assert [len(batch) for batch in embedder.calls] == [2]  # seq 1 and 2, one batch of max 2
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(chunk_vectors.c.seq, cast(chunk_vectors.c.embedding, Text).label("e"))
                .where(chunk_vectors.c.model_id == embedder.model_id)
                .order_by(chunk_vectors.c.seq)
            )
        ).all()
        uploader = (
            await conn.execute(
                select(vector_sets.c.uploaded_by).where(vector_sets.c.model_id == embedder.model_id)
            )
        ).scalar()
    assert [r.seq for r in rows] == [0, 1, 2]
    assert rows[0].e.startswith("[0.6,0.8,0")  # the member's vector stayed
    assert uploader is not None  # the set was the member's upload

    after = await search(client, member, query="sản lượng thép")
    assert after.vector_model == embedder.model_id
    assert after.hits[0].seq == 1
    meta = TeamServerInfo.model_validate((await client.get("/api/v1/meta")).json())
    assert meta.features.vector_models == [embedder.model_id]

    # the model fails: search goes on by keyword, and says so
    embedder.fail = EmbeddingError("down", retryable=True)
    degraded = await search(client, member, query="thép")
    assert degraded.vector_model is None
    assert [h.seq for h in degraded.hits] == [1]
    assert "không nhúng được" in degraded.notes[0]


async def test_worker_skips_sets_it_cannot_fill(
    client: httpx.AsyncClient, member: dict[str, str], engine: AsyncEngine
) -> None:
    embedder = FakeEmbedder()
    sha = await store(client, member, PDF, CHUNKS)
    # vectors of the same model id but another size: the worker must not mix them
    await put_vectors(client, member, sha, CHUNKS, embedder.model_id, {0: (1.0, 0.0)})
    skip: set[int] = set()
    assert await run_once(engine, embedder, skip) == 0
    assert len(skip) == 1
    assert await run_once(engine, embedder, skip) is None
    assert embedder.calls == []
    async with engine.connect() as conn:
        count = len((await conn.execute(select(chunks.c.seq))).all())
    assert count == len(CHUNKS)


async def run_admin(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = await asyncio.to_thread(admin_main, list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


async def test_vector_index_per_model(
    client: httpx.AsyncClient,
    member: dict[str, str],
    engine: AsyncEngine,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SPINX_SERVER_DATABASE_URL", database_url)
    sha = await store(client, member, PDF, CHUNKS)
    await put_vectors(client, member, sha, CHUNKS, "m@3", {0: (1, 0, 0), 1: (0, 1, 0)})
    code, out, _ = await run_admin("vector-index")
    assert code == 0
    assert "m@3" in out
    assert "chưa" in out
    code, _, err = await run_admin("vector-index", "unknown@3")
    assert code == 1
    assert "chưa có vector" in err
    code, out, err = await run_admin("vector-index", "m@3")
    assert code == 0, err
    code, out, _ = await run_admin("vector-index")
    assert "có" in out.splitlines()[1]
    # the search's own statement can use it (sequential scans off: tiny tables prefer them)
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL enable_seqscan = off"))
        await conn.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
        plan = "\n".join(
            (
                await conn.execute(
                    text(
                        "EXPLAIN SELECT chunk_set_id, seq FROM chunk_vectors "
                        "WHERE model_id = :m "
                        "ORDER BY CAST(embedding AS vector(3)) <=> CAST(:q AS vector(3)) LIMIT 5"
                    ),
                    {"m": "m@3", "q": "[1,0,0]"},
                )
            ).scalars()
        )
    assert "ix_chunk_vectors_hnsw_" in plan
    found = await search(
        client, member, query="sản lượng", model_id="m@3", query_vector=vector(0, 1, 0)
    )
    assert found.hits[0].seq == 1
    code, _, err = await run_admin("vector-index", "m@3", "--drop")
    assert code == 0, err
    code, out, _ = await run_admin("vector-index")
    assert "chưa" in out.splitlines()[1]


async def test_reports_are_found_by_their_words(
    client: httpx.AsyncClient, member: dict[str, str]
) -> None:
    sha = await store(client, member, PDF, CHUNKS)
    first = report("rpt_000000000000000a", sha, title="HPG: rủi ro nợ vay")
    second = report("rpt_000000000000000b", sha, title="HPG: biên lợi nhuận thép")
    for body in (first, second):
        assert (await client.post("/api/v1/reports", json=body, headers=member)).status_code == 201

    async def ids(q: str) -> list[str]:
        response = await client.get("/api/v1/reports", params={"q": q}, headers=member)
        assert response.status_code == 200, response.text
        return [r.id for r in TeamReportList.model_validate(response.json()).reports]

    assert await ids("NO VAY") == ["rpt_000000000000000a"]
    assert await ids("thép biên") == ["rpt_000000000000000b"]
    assert await ids("thép nợ") == []  # every word must be there
    assert sorted(await ids("HPG")) == ["rpt_000000000000000a", "rpt_000000000000000b"]
    assert len(await ids("?")) == 2  # no searchable word: no filter


async def test_model_ids_are_printable_ascii(
    client: httpx.AsyncClient, member: dict[str, str]
) -> None:
    for bad in ("m\x1b[31m", "m o", "m'; drop", "x" * 201):
        body = {"query": "nợ vay", "model_id": bad, "query_vector": vector(1, 0, 0)}
        assert (await client.post(SEARCH, json=body, headers=member)).status_code == 422, bad
