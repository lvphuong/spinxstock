"""Uploads to the team server through a durable queue (``team_outbox``).

After an ingest (or a rebuilt index) the document is queued; a worker started with the session
sends it when the server answers. One item covers everything derived from the document, each step
skipped when the server already has it:

1. register the document (its meta), then its original file;
2. the fact set, when the server has none from this extractor version or newer;
3. the chunk set, when the server has none from this chunker version or newer, then the vectors
   of each local embedding model, only for the exact chunk set the server holds;
4. the OCR pages, so another member re-extracting the document does not OCR it again.

Nothing is queued unless the user signed in and left ``upload_documents`` on; documents copied
from the server are never sent back. A server that does not answer keeps the item for later
(backing off up to an hour); a refusal marks it failed until the user retries.

Market data fetched from the provider goes through the same queue (:mod:`.market`), under
``upload_market``; a server that refuses it (switched off, or a read-only account) drops it.

A report the user shared (:mod:`.reports`) goes through it too, whatever the switches say: the
documents its citations point to first (as above), then the report.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
from typing import TYPE_CHECKING

import numpy as np
import structlog

from spinx_backend.rag.chunking import CHUNKER_VERSION
from spinx_backend.team.client import (
    TeamAuthError,
    TeamIncompatibleError,
    TeamRejectedError,
    TeamUnavailableError,
)
from spinx_backend.team.market import upload_market_item
from spinx_backend.team.store import MARKET_KINDS, OutboxKind
from spinx_contracts.documents import DocumentOrigin
from spinx_contracts.report import cited_document_ids
from spinx_contracts.team import (
    MAX_CHECK_BATCH,
    MAX_CHUNKS,
    MAX_FACTS,
    MAX_OCR_PAGES_PER_REQUEST,
    MAX_VECTOR_DIM,
    ChunkSetUpload,
    FactSetUpload,
    OcrPage,
    PageSetUpload,
    ReportShare,
    TeamChunk,
    TeamDocument,
    TeamRole,
    VectorItem,
    VectorSetUpload,
    chunk_set_digest,
)

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime
    from spinx_backend.team.service import TeamService

log = structlog.get_logger(__name__)

IDLE_S = 300.0
MAX_BACKOFF_S = 3_600.0
VECTORS_PER_REQUEST = 2_000
PAGE_BYTES_PER_REQUEST = 24 << 20
MAX_PAGE_BYTES = 4 << 20  # the server's limit for one page
MAX_WARNINGS = 500


def queue_document_upload(runtime: Runtime, document_id: str) -> bool:
    """Hook for ingest and re-index: queue the document when signed in with uploads on."""
    team = runtime.team()
    if team is None or not team.settings.upload_documents:
        return False
    team.store.enqueue(OutboxKind.DOCUMENT, [document_id])
    team.wake()
    return True


def backoff(attempts: int) -> dt.timedelta:
    return dt.timedelta(seconds=min(30.0 * 2**attempts, MAX_BACKOFF_S))


async def run_outbox(service: TeamService) -> None:
    """The session's upload worker: runs until the session closes."""
    while True:
        try:
            await process_due(service)
        except Exception:  # a bug must not end the worker; the item stays queued
            log.exception("team_outbox_failed")
        await service.wait_for_work(_idle_seconds(service))


def allowed_kinds(service: TeamService) -> frozenset[OutboxKind]:
    """What the user's switches (and the server) let through now; the rest stays queued.
    Reports were shared one by one: always."""
    kinds: set[OutboxKind] = {OutboxKind.REPORT}
    if service.settings.upload_documents:
        kinds.add(OutboxKind.DOCUMENT)
    if service.settings.upload_market and service.market_shared is not False:
        kinds |= MARKET_KINDS
    return frozenset(kinds)


def _idle_seconds(service: TeamService) -> float:
    kinds = allowed_kinds(service)
    due = service.store.next_due_at(kinds) if kinds else None
    if due is None:
        return IDLE_S
    return min(max((due - dt.datetime.now(dt.UTC)).total_seconds(), 1.0), IDLE_S)


async def process_due(service: TeamService) -> int:
    """Send what is due; returns how many items were sent."""
    sent = 0
    kinds = allowed_kinds(service)
    if not kinds or not service.usable:
        return sent
    for item in service.store.due(kinds=kinds):
        try:
            if item.kind is OutboxKind.DOCUMENT:
                await upload_document(service, item.object_id)
            elif item.kind is OutboxKind.REPORT:
                await upload_report(service, item.object_id)
            else:
                await upload_market_item(service, item)
        except TeamUnavailableError as exc:
            service.note(exc)
            service.store.retry_later(item.id, exc.message, backoff(item.attempts))
            return sent  # the server is down: the rest waits too
        except (TeamAuthError, TeamIncompatibleError) as exc:
            service.note(exc)
            return sent  # nothing goes through until the user signs in again or updates
        except TeamRejectedError as exc:
            if exc.retryable:
                service.store.retry_later(item.id, exc.message, backoff(item.attempts))
                return sent
            if item.kind in MARKET_KINDS and exc.status == 403:
                service.store.done(item.id)  # switched off, or a read-only account: not needed
                if service.user is None or service.user.role is not TeamRole.READER:
                    service.market.switched_off()
                continue
            detail = f" ({exc.detail})" if exc.detail else ""
            service.store.fail(item.id, exc.message + detail)
            log.warning(
                "team_upload_refused", kind=item.kind, object_id=item.object_id, error=exc.message
            )
        except (OSError, ValueError) as exc:  # local file gone or unreadable
            service.store.fail(item.id, f"Lỗi trên máy: {exc}")
            log.warning(
                "team_upload_local_error", kind=item.kind, object_id=item.object_id, error=str(exc)
            )
        else:
            service.store.done(item.id)
            service.note_ok()
            sent += 1
    return sent


async def upload_document(service: TeamService, document_id: str) -> None:
    runtime = service.runtime
    db = runtime.database()
    meta = db.get_document(document_id)
    origin = db.document_origins().get(document_id)
    if meta is None or origin is None or origin[0] is DocumentOrigin.TEAM:
        return  # deleted since, or it came from the server
    client = service.client
    found = await client.check_documents([document_id])
    doc = found[0] if found else None
    if doc is None:
        await client.put_document(meta)
    has_file = doc.has_file if doc else False
    if not has_file and (original := runtime.documents().original(document_id)) is not None:
        await client.put_file(document_id, original)

    version = meta.extractor_version  # None: ingested before versions; re-ingest to share facts
    if version is not None and ((doc.fact_set_version or 0) if doc else 0) < version:
        facts = db.document_facts(document_id)
        if 0 < len(facts) <= MAX_FACTS:
            warnings = db.document_warnings(document_id)[:MAX_WARNINGS]
            await client.put_fact_set(
                document_id, version, FactSetUpload(facts=facts, warnings=warnings)
            )

    await _upload_index(service, document_id, doc)
    if meta.mime_type == "application/pdf":
        await _upload_pages(service, document_id, doc.ocr_pages if doc else 0)


async def upload_report(service: TeamService, report_id: str) -> None:
    """Share a report: the documents it cites that the server lacks first (only this
    machine's own can be sent), then the report itself."""
    db = service.runtime.database()
    report = db.get_report(report_id)
    if report is None or db.report_origin(report_id) is not DocumentOrigin.LOCAL:
        return  # deleted since, or another member's
    cited = cited_document_ids(report)
    on_server: set[str] = set()
    for start in range(0, len(cited), MAX_CHECK_BATCH):
        found = await service.client.check_documents(cited[start : start + MAX_CHECK_BATCH])
        on_server.update(d.meta.id for d in found)
    origins = db.document_origins()
    for document_id in cited:
        if document_id in on_server:
            continue
        if origins.get(document_id, (None, None))[0] is not DocumentOrigin.LOCAL:
            raise TeamRejectedError(
                f"Báo cáo trích dẫn tài liệu {document_id[:12]}… mà máy này lẫn máy chủ nhóm "
                "đều không còn."
            )
        await upload_document(service, document_id)
    await service.client.share_report(
        ReportShare(report=report.model_copy(update={"author": None}))
    )
    service.store.mark_shared(report_id)
    log.info("team_report_shared", report_id=report_id, documents=len(cited))


def _team_chunks(service: TeamService, document_id: str) -> list[TeamChunk]:
    chunks: list[TeamChunk] = []
    for c in service.runtime.chunks().document_chunks(document_id):
        text = c.text.strip()[:20_000]
        if not text or c.page < 1:
            continue
        chunks.append(
            TeamChunk(
                seq=c.seq,
                page=c.page,
                printed_page=(c.printed_page or None) and c.printed_page[:20],
                heading=(c.heading or None) and c.heading[:500],
                text=text,
            )
        )
    return chunks


async def _upload_index(service: TeamService, document_id: str, doc: TeamDocument | None) -> None:
    chunks = _team_chunks(service, document_id)
    if not chunks or len(chunks) > MAX_CHUNKS:
        return
    digest = chunk_set_digest(chunks)
    server_digest = doc.chunk_set_sha256 if doc else None
    known_models = set(doc.vector_models) if doc else set()
    if ((doc.chunker_version or 0) if doc else 0) < CHUNKER_VERSION:
        result = await service.client.put_chunks(
            document_id, ChunkSetUpload(chunker_version=CHUNKER_VERSION, chunks=chunks)
        )
        if result.created:
            server_digest, known_models = digest, set()
        elif result.detail is None:
            server_digest = digest  # the server already had exactly this set
    if server_digest != digest:
        return  # the server keeps another member's chunks: these vectors do not fit them
    for model_id, rows in service.runtime.chunks().document_vectors(document_id).items():
        if model_id in known_models or not rows:
            continue
        dim = len(rows[0][1]) // 4
        if not 0 < dim <= MAX_VECTOR_DIM or any(len(raw) != dim * 4 for _, raw in rows):
            continue
        for start in range(0, len(rows), VECTORS_PER_REQUEST):
            batch = rows[start : start + VECTORS_PER_REQUEST]
            body = VectorSetUpload(
                chunker_version=CHUNKER_VERSION,
                chunk_set_sha256=digest,
                model_id=model_id,
                dim=dim,
                vectors=[VectorItem(seq=seq, data=_vector_data(raw)) for seq, raw in batch],
            )
            try:
                await service.client.put_vectors(document_id, body)
            except TeamRejectedError as exc:
                if exc.status != 409:
                    raise
                return  # the chunk set changed on the server meanwhile


def _vector_data(raw: bytes) -> str:
    """Local float32 bytes as the wire format: base64 of little-endian float32."""
    return base64.b64encode(np.frombuffer(raw, dtype=np.float32).astype("<f4").tobytes()).decode()


async def _upload_pages(service: TeamService, document_id: str, server_pages: int) -> None:
    pages = [
        OcrPage(page=p.page_number, engine=p.engine, data=p.to_json())
        for p in service.runtime.documents().ocr_cache.entries(document_id)
        if p.engine is not None
    ]
    if len(pages) <= server_pages:
        return
    batch: list[OcrPage] = []
    size = 0
    for page in pages:
        page_size = len(json.dumps(page.data))
        if page_size > MAX_PAGE_BYTES:
            continue
        if batch and (
            len(batch) >= MAX_OCR_PAGES_PER_REQUEST or size + page_size > PAGE_BYTES_PER_REQUEST
        ):
            await service.client.put_pages(document_id, PageSetUpload(pages=batch))
            batch, size = [], 0
        batch.append(page)
        size += page_size
    if batch:
        await service.client.put_pages(document_id, PageSetUpload(pages=batch))
