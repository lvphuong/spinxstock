"""``spinx-worker``: fills in the vectors of the server's own embedding model (optional).

Members upload vectors of whatever model their app uses. When the admin configures a model on
the server (``SPINX_SERVER_EMBED_PROVIDER``), this worker embeds every chunk that has no vector of
that model yet, so a member whose app has no embedding model still gets semantic search (the API
embeds the query with the same model) and every chunk becomes comparable within one model.

What needs work is read from the data (chunks without a vector of the model), so there is no job
table: the worker takes one chunk set at a time, embeds the chunks it lacks, and stores them as
members' uploads are stored (the first vector of a chunk wins). One worker runs at a time (an
advisory lock); a failed set is retried later, with growing pauses while the model fails.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence

import structlog
from sqlalchemy import ColumnElement, Text, bindparam, cast, exists, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from spinx_contracts.embedding import embedding_text
from spinx_server.config import ServerSettings
from spinx_server.db import Vector, chunk_vectors, chunks, documents, make_engine
from spinx_server.db import vector_sets as vector_sets_table
from spinx_server.embedding import Embedder, EmbeddingError, build_embedder
from spinx_server.log import configure_logging

log = structlog.stdlib.get_logger(__name__)

#: pg_advisory_lock key of the worker ("spinx" + "wrk" as an integer).
LOCK_KEY = 0x7370696E78_777266
MAX_PAUSE_S = 600.0


def _missing(model_id: str) -> ColumnElement[bool]:
    """Chunks without a vector of ``model_id``."""
    return ~exists().where(
        chunk_vectors.c.chunk_set_id == chunks.c.chunk_set_id,
        chunk_vectors.c.seq == chunks.c.seq,
        chunk_vectors.c.model_id == model_id,
    )


async def next_chunk_set(
    conn: AsyncConnection, model_id: str, skip: Sequence[int] = ()
) -> int | None:
    """A chunk set of a document still shared that lacks vectors of the model."""
    query = (
        select(chunks.c.chunk_set_id)
        .select_from(chunks.join(documents, documents.c.sha256 == chunks.c.document_sha256))
        .where(documents.c.withdrawn_at.is_(None), _missing(model_id))
        .order_by(chunks.c.chunk_set_id)
        .limit(1)
    )
    if skip:
        query = query.where(chunks.c.chunk_set_id.not_in(list(skip)))
    return (await conn.execute(query)).scalar()


async def embed_chunk_set(engine: AsyncEngine, embedder: Embedder, chunk_set_id: int) -> int:
    """Embed the chunks of one set that lack a vector of the model; returns how many were
    stored (0 when the set changed meanwhile, or holds vectors of another size for the model).
    Raises :class:`EmbeddingError`."""
    model_id = embedder.model_id
    async with engine.connect() as conn:
        dim = (
            await conn.execute(
                select(vector_sets_table.c.dim).where(
                    vector_sets_table.c.chunk_set_id == chunk_set_id,
                    vector_sets_table.c.model_id == model_id,
                )
            )
        ).scalar()
        if dim is not None and dim != embedder.dim:
            log.warning("worker_dim_mismatch", chunk_set=chunk_set_id, model=model_id, dim=dim)
            return 0
        rows = (
            await conn.execute(
                select(chunks.c.seq, chunks.c.heading, chunks.c.text)
                .where(chunks.c.chunk_set_id == chunk_set_id, _missing(model_id))
                .order_by(chunks.c.seq)
            )
        ).all()
    stored = 0
    batch = max(1, embedder.max_batch)
    for start in range(0, len(rows), batch):
        part = rows[start : start + batch]
        vectors = await embedder.embed_documents([embedding_text(r.heading, r.text) for r in part])
        values = [
            {"s": r.seq, "e": "[" + ",".join(format(v, ".9g") for v in vec) + "]"}
            for r, vec in zip(part, vectors, strict=True)
        ]
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    pg_insert(vector_sets_table)
                    .values(chunk_set_id=chunk_set_id, model_id=model_id, dim=embedder.dim)
                    .on_conflict_do_nothing()
                )
                await conn.execute(
                    pg_insert(chunk_vectors)
                    .values(
                        chunk_set_id=chunk_set_id,
                        seq=bindparam("s"),
                        model_id=model_id,
                        embedding=cast(bindparam("e", type_=Text()), Vector()),
                    )
                    .on_conflict_do_nothing(),
                    values,
                )
        except IntegrityError:  # the set was replaced by a newer chunker meanwhile
            log.info("worker_chunk_set_gone", chunk_set=chunk_set_id)
            return stored
        stored += len(part)
    return stored


async def run_once(engine: AsyncEngine, embedder: Embedder, skip: set[int]) -> int | None:
    """Embed one chunk set. None: nothing left to do (besides the sets in ``skip``)."""
    async with engine.connect() as conn:
        chunk_set_id = await next_chunk_set(conn, embedder.model_id, sorted(skip))
    if chunk_set_id is None:
        return None
    stored = await embed_chunk_set(engine, embedder, chunk_set_id)
    if stored == 0:
        skip.add(chunk_set_id)  # cannot be filled now: do not pick it again in this round
    else:
        log.info("worker_embedded", chunk_set=chunk_set_id, vectors=stored, model=embedder.model_id)
    return stored


async def work(settings: ServerSettings, embedder: Embedder, engine: AsyncEngine) -> None:
    pause = settings.worker_idle_s
    skip: set[int] = set()
    while True:
        try:
            stored = await run_once(engine, embedder, skip)
        except EmbeddingError as exc:
            pause = min(MAX_PAUSE_S, pause * 2) if exc.retryable else MAX_PAUSE_S
            log.warning("worker_embed_failed", error=str(exc), retry_in_s=pause)
            await asyncio.sleep(pause)
            continue
        pause = settings.worker_idle_s
        if stored is None:
            skip.clear()  # a later round tries the skipped sets again
            await asyncio.sleep(settings.worker_idle_s)


async def _main(settings: ServerSettings) -> int:
    try:
        embedder = build_embedder(settings)
    except ValueError as exc:
        log.error("worker_misconfigured", error=str(exc))
        return 2
    if embedder is None:
        log.error("worker_without_model", hint="set SPINX_SERVER_EMBED_PROVIDER")
        return 2
    engine = make_engine(settings.database_url.get_secret_value())
    try:
        async with engine.connect() as lock_conn:
            locked = (
                await lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY})
            ).scalar()
            if not locked:
                log.error("worker_already_running")
                return 1
            log.info("worker_started", model=embedder.model_id, dim=embedder.dim)
            await work(settings, embedder, engine)
    finally:
        await embedder.aclose()
        await engine.dispose()
    return 0  # pragma: no cover - work() only ends by cancellation


def main() -> None:
    settings = ServerSettings()
    configure_logging(settings.log_level, json=settings.log_json)
    try:
        sys.exit(asyncio.run(_main(settings)))
    except KeyboardInterrupt:
        sys.exit(0)
