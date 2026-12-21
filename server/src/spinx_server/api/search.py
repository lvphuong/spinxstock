"""``POST /search``: hybrid search over every member's documents, for whoever is signed in.

* Keyword: ``tsv`` (the folded chunk text, see :mod:`spinx_server.db`) against the folded query
  words OR-ed together, ranked by ``ts_rank`` (the app ranks with BM25 over the same words).
* Vector: cosine distance to the query vector, only among vectors of the same model. The query
  vector comes from the app (its own embedding model) when the server holds vectors of that
  model; otherwise the server's own model embeds the query, when one is configured; otherwise
  search is keyword only, and the reply says why.
* The two rankings are merged with reciprocal rank fusion (k = 60), as in the app.

Withdrawn documents are never returned.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Request
from sqlalchemy import Select, and_, cast, func, literal_column, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from spinx_contracts.common import ErrorCode
from spinx_contracts.team import (
    SearchMatch,
    TeamSearchHit,
    TeamSearchRequest,
    TeamSearchResult,
)
from spinx_contracts.text import search_words
from spinx_server.api.documents import decode_vector
from spinx_server.db import Vector, chunk_vectors, chunks, documents, users, vector_sets
from spinx_server.deps import EngineDep, SessionDep, check_protocol
from spinx_server.embedding import Embedder, EmbeddingError
from spinx_server.errors import ApiError

log = structlog.stdlib.get_logger(__name__)

router = APIRouter(dependencies=[Depends(check_protocol)])

RRF_K = 60
CANDIDATES = 60

ChunkKey = tuple[int, int]  # (chunk_set_id, seq)


def get_embedder(request: Request) -> Embedder | None:
    embedder: Embedder | None = getattr(request.app.state, "embedder", None)
    return embedder


EmbedderDep = Annotated[Embedder | None, Depends(get_embedder)]


def _filtered(query: Select[Any], body: TeamSearchRequest) -> Select[Any]:
    query = query.where(documents.c.withdrawn_at.is_(None))
    if body.tickers:
        query = query.where(chunks.c.ticker.in_(body.tickers))
    if body.doc_types:
        query = query.where(documents.c.doc_type.in_([t.value for t in body.doc_types]))
    if body.periods:
        query = query.where(documents.c.period.in_(body.periods))
    return query


async def _keyword_ranking(
    conn: AsyncConnection, words: Sequence[str], body: TeamSearchRequest
) -> list[ChunkKey]:
    if not words:
        return []
    matching = func.to_tsquery(literal_column("'simple'::regconfig"), " | ".join(words))
    query = (
        select(chunks.c.chunk_set_id, chunks.c.seq)
        .select_from(chunks.join(documents, documents.c.sha256 == chunks.c.document_sha256))
        .where(chunks.c.tsv.bool_op("@@")(matching))
        .order_by(func.ts_rank(chunks.c.tsv, matching).desc(), chunks.c.chunk_set_id, chunks.c.seq)
        .limit(CANDIDATES)
    )
    rows = await conn.execute(_filtered(query, body))
    return [(r.chunk_set_id, r.seq) for r in rows]


async def _model_dim(conn: AsyncConnection, model_id: str) -> int | None:
    """The dimension of a model's vectors here, None when the server has none of it."""
    dim = (
        await conn.execute(
            select(vector_sets.c.dim).where(vector_sets.c.model_id == model_id).limit(1)
        )
    ).scalar()
    return int(dim) if dim is not None else None


async def _query_vector(
    conn: AsyncConnection,
    body: TeamSearchRequest,
    embedder: Embedder | None,
    notes: list[str],
) -> tuple[str, int, str] | None:
    """``(model_id, dim, vector as pgvector text)`` for the semantic half, or None."""
    if body.model_id is not None and body.query_vector is not None:
        dim = await _model_dim(conn, body.model_id)
        if dim is not None:
            try:
                return body.model_id, dim, decode_vector(body.query_vector, dim)
            except ValueError as exc:
                raise ApiError(
                    422, ErrorCode.VALIDATION_ERROR, f"query_vector không hợp lệ: {exc}."
                ) from exc
        if embedder is None:
            notes.append(
                f"Máy chủ nhóm chưa có vector của model {body.model_id}: chỉ tìm theo từ khoá."
            )
            return None
    if embedder is None:
        return None
    dim = await _model_dim(conn, embedder.model_id)
    if dim is None or dim != embedder.dim:
        notes.append("Máy chủ nhóm chưa có vector nào để tìm theo nghĩa: chỉ tìm theo từ khoá.")
        return None
    try:
        values = await embedder.embed_query(body.query)
    except EmbeddingError as exc:
        log.warning("search_embed_failed", error=str(exc))
        notes.append("Máy chủ nhóm không nhúng được câu tìm kiếm: chỉ tìm theo từ khoá.")
        return None
    return embedder.model_id, dim, "[" + ",".join(format(v, ".9g") for v in values) + "]"


async def _vector_ranking(
    conn: AsyncConnection, model_id: str, dim: int, vector: str, body: TeamSearchRequest
) -> list[ChunkKey]:
    # The cast to vector(dim) is what a per-model HNSW index is built on (spinx-admin
    # vector-index); a custom plan lets the planner match that index's WHERE model_id = '…', and
    # an iterative scan keeps the filters below from starving the result.
    await conn.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
    await conn.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    typed = Vector(dim)
    distance = cast(chunk_vectors.c.embedding, typed).op("<=>")(cast(vector, typed))
    query = (
        select(chunk_vectors.c.chunk_set_id, chunk_vectors.c.seq)
        .select_from(
            chunk_vectors.join(
                chunks,
                and_(
                    chunks.c.chunk_set_id == chunk_vectors.c.chunk_set_id,
                    chunks.c.seq == chunk_vectors.c.seq,
                ),
            ).join(documents, documents.c.sha256 == chunks.c.document_sha256)
        )
        .where(chunk_vectors.c.model_id == model_id)
        .order_by(distance)
        .limit(CANDIDATES)
    )
    rows = await conn.execute(_filtered(query, body))
    return [(r.chunk_set_id, r.seq) for r in rows]


def _fuse(rankings: dict[SearchMatch, list[ChunkKey]], k: int) -> dict[ChunkKey, Any]:
    fused: dict[ChunkKey, tuple[float, list[SearchMatch]]] = {}
    for name, ranking in rankings.items():
        for rank, key in enumerate(ranking):
            score, by = fused.get(key, (0.0, []))
            fused[key] = (score + 1.0 / (RRF_K + rank + 1), [*by, name])
    return dict(sorted(fused.items(), key=lambda kv: (-kv[1][0], kv[0]))[:k])


async def _hits(
    conn: AsyncConnection, best: dict[ChunkKey, tuple[float, list[SearchMatch]]]
) -> list[TeamSearchHit]:
    if not best:
        return []
    rows = await conn.execute(
        select(
            chunks.c.chunk_set_id,
            chunks.c.seq,
            chunks.c.document_sha256,
            chunks.c.ticker,
            chunks.c.page,
            chunks.c.printed_page,
            chunks.c.heading,
            chunks.c.text,
            documents.c.doc_type,
            documents.c.period,
            documents.c.meta["file_name"].astext.label("file_name"),
            func.coalesce(users.c.display_name, users.c.username).label("uploader"),
        )
        .select_from(
            chunks.join(documents, documents.c.sha256 == chunks.c.document_sha256).outerjoin(
                users, users.c.id == documents.c.uploaded_by
            )
        )
        .where(tuple_(chunks.c.chunk_set_id, chunks.c.seq).in_(list(best)))
    )
    hits = [
        TeamSearchHit(
            document_id=r.document_sha256,
            file_name=r.file_name or r.document_sha256[:12],
            ticker=r.ticker,
            doc_type=r.doc_type,
            period=r.period,
            seq=r.seq,
            page=r.page,
            printed_page=r.printed_page,
            heading=r.heading,
            text=r.text,
            score=best[(r.chunk_set_id, r.seq)][0],
            matched_by=best[(r.chunk_set_id, r.seq)][1],
            uploaded_by=r.uploader,
        )
        for r in rows
    ]
    return sorted(hits, key=lambda h: (-h.score, h.document_id, h.seq))


@router.post("/search")
async def search(
    body: TeamSearchRequest, _session: SessionDep, engine: EngineDep, embedder: EmbedderDep
) -> TeamSearchResult:
    words = search_words(body.query)
    notes: list[str] = []
    async with engine.begin() as conn:  # a transaction, for SET LOCAL
        rankings: dict[SearchMatch, list[ChunkKey]] = {
            SearchMatch.KEYWORD: await _keyword_ranking(conn, words, body)
        }
        semantic = await _query_vector(conn, body, embedder, notes)
        if semantic is not None:
            model_id, dim, vector = semantic
            rankings[SearchMatch.VECTOR] = await _vector_ranking(conn, model_id, dim, vector, body)
        hits = await _hits(conn, _fuse(rankings, body.k))
    return TeamSearchResult(hits=hits, vector_model=semantic[0] if semantic else None, notes=notes)
