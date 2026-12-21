"""Bring a ticker's documents from the team server into the local database.

For each document the server holds and this machine does not, its latest fact set and chunk set
(with the vectors of the local embedding model, when the server has them) are copied in one go,
marked ``origin = team``. A document already here gets the server's fact set when it comes from
a newer extractor. Originals are downloaded only on demand (:func:`download_original`): the facts
and chunks are enough to read the statements, search and answer questions.

What others uploaded is data, not instructions; the server validated it, and it is validated
again here against the document it claims to belong to.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import structlog

from spinx_backend.documents.excel import EXCEL_SUFFIXES
from spinx_backend.documents.layout import PageText
from spinx_backend.rag.chunking import Chunk
from spinx_backend.rag.store import chunk_id
from spinx_backend.team.client import TeamError, TeamRejectedError, TeamUnavailableError
from spinx_contracts.documents import EXTRACTOR_VERSION, DocumentMeta, DocumentOrigin
from spinx_contracts.financials import FinancialFact
from spinx_contracts.team import (
    MAX_OCR_PAGES_PER_REQUEST,
    ChunkSetDownload,
    FactSetDownload,
    TeamDocument,
    TeamSyncResult,
)

if TYPE_CHECKING:
    from spinx_backend.team.service import TeamService

log = structlog.get_logger(__name__)

MB = 1 << 20


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _own_facts(
    document_id: str, meta: DocumentMeta, facts: list[FinancialFact]
) -> list[FinancialFact]:
    """Facts that belong to this document (the server checks too; this is the second line)."""
    prefix = f"{document_id[:12]}-"
    return [f for f in facts if f.id.startswith(prefix) and f.ticker == meta.ticker]


def _embedding_model(service: TeamService) -> str | None:
    embeddings = service.runtime.embeddings()
    return embeddings.model_id if embeddings is not None else None


async def ensure_ticker(
    service: TeamService, ticker: str, *, force: bool = False
) -> TeamSyncResult:
    """Check the server for ``ticker`` (at most once per ``sync_ttl_min`` unless ``force``).
    Never raises for a server problem: the result says what happened."""
    async with service.ticker_lock(ticker):
        if not service.usable:
            return TeamSyncResult(ticker=ticker, state=service.state, message=service.last_error)
        checked = service.store.checked_at(ticker)
        ttl = dt.timedelta(minutes=service.settings.sync_ttl_min)
        if not force and checked is not None and _now() - checked < ttl:
            return TeamSyncResult(ticker=ticker, state=service.state, skipped=True)
        try:
            documents = await service.client.ticker_documents(ticker)
        except TeamError as exc:
            service.note(exc)
            return TeamSyncResult(ticker=ticker, state=service.state, message=exc.message)
        service.note_ok()
        imported = updated = 0
        message: str | None = None
        model_id = _embedding_model(service)
        origins = service.runtime.database().document_origins()
        counts = service.runtime.chunks().index_counts(model_id)
        for doc in documents:
            document_id = doc.meta.id
            try:
                if document_id not in origins:
                    imported += await _import(service, doc, model_id)
                else:
                    origin = origins[document_id][0]
                    index = counts.get(document_id, (0, 0))
                    updated += await _refresh(service, doc, origin, index, model_id)
            except TeamRejectedError as exc:  # e.g. withdrawn since the list was made
                log.info("team_sync_document_skipped", document_id=document_id, error=exc.message)
            except TeamError as exc:
                service.note(exc)
                message = exc.message
                break
        else:
            service.store.mark_checked(ticker)
        if imported or updated:
            log.info("team_sync", ticker=ticker, imported=imported, updated=updated)
        return TeamSyncResult(
            ticker=ticker, state=service.state, imported=imported, updated=updated, message=message
        )


async def ensure_documents(service: TeamService, document_ids: list[str], ticker: str) -> int:
    """Copy the documents a team report cites that this machine lacks, so their citations open
    (the original follows when a page is viewed). Returns how many were copied; raises
    :class:`TeamError`."""
    async with service.ticker_lock(ticker):
        origins = service.runtime.database().document_origins()
        missing = [d for d in document_ids if d not in origins]
        if not missing:
            return 0
        model_id = _embedding_model(service)
        copied = 0
        for doc in await service.client.check_documents(missing):
            copied += await _import(service, doc, model_id, bare=True)
        return copied


async def _import(
    service: TeamService, doc: TeamDocument, model_id: str | None, *, bare: bool = False
) -> int:
    """Copy a document with its fact set and chunk set. Without either, nothing is copied
    unless ``bare`` (a citation needs the document to open its pages): then the document comes
    alone, and a later check of its ticker brings its data."""
    document_id = doc.meta.id
    fact_set: FactSetDownload | None = None
    if doc.fact_set_version is not None:
        fact_set = await service.client.latest_fact_set(document_id)
    chunk_set: ChunkSetDownload | None = None
    if doc.chunker_version is not None:
        chunk_set = await service.client.get_chunks(document_id, model_id)
    if fact_set is None and chunk_set is None and not bare:
        return 0  # nothing to read yet; the next check may find data
    meta = doc.meta.model_copy(
        update={"extractor_version": fact_set.extractor_version if fact_set else None}
    )
    db = service.runtime.database()
    db.save_document_facts(
        meta,
        _own_facts(document_id, meta, fact_set.facts) if fact_set else [],
        fact_set.warnings if fact_set else [],
        origin=DocumentOrigin.TEAM,
        contributed_by=doc.uploaded_by,
        synced_at=_now(),
    )
    if chunk_set is not None:
        _save_chunks(service, meta, chunk_set)
    return 1


async def _refresh(
    service: TeamService,
    doc: TeamDocument,
    origin: DocumentOrigin,
    index: tuple[int, int],
    model_id: str | None,
) -> int:
    document_id = doc.meta.id
    db = service.runtime.database()
    local = db.get_document(document_id)
    if local is None:
        return 0
    changed = 0
    # A document this machine read itself takes another member's facts only from an extractor
    # this app knows: a version from nowhere would replace the user's own numbers for good.
    newest = EXTRACTOR_VERSION if origin is DocumentOrigin.LOCAL else None

    def better(version: int | None) -> bool:
        return (version or 0) > (local.extractor_version or 0) and (
            newest is None or (version or 0) <= newest
        )

    if better(doc.fact_set_version):
        fact_set = await service.client.latest_fact_set(document_id)
        if fact_set is not None and better(fact_set.extractor_version):
            meta = local.model_copy(update={"extractor_version": fact_set.extractor_version})
            db.replace_facts(
                meta,
                _own_facts(document_id, meta, fact_set.facts),
                fact_set.warnings,
                synced_at=_now(),
            )
            changed = 1
    if doc.chunker_version is not None:
        chunks, vectors = index
        missing_vectors = (
            origin is DocumentOrigin.TEAM
            and model_id is not None
            and model_id in doc.vector_models
            and vectors == 0
        )
        # A local document keeps its own index; one with none (indexing off) takes the server's.
        if chunks == 0 or missing_vectors:
            chunk_set = await service.client.get_chunks(document_id, model_id)
            if chunk_set is not None:
                _save_chunks(service, local, chunk_set)
                changed = 1
    return changed


def _save_chunks(service: TeamService, meta: DocumentMeta, chunk_set: ChunkSetDownload) -> None:
    store = service.runtime.chunks()
    chunks = [
        Chunk(seq=c.seq, page=c.page, printed_page=c.printed_page, heading=c.heading, text=c.text)
        for c in chunk_set.chunks
    ]
    store.replace_chunks(meta.id, meta.ticker, chunks)
    if not (chunk_set.model_id and chunk_set.dim and chunk_set.vectors):
        return
    seqs = {c.seq for c in chunks}
    items: list[tuple[str, list[float]]] = []
    for item in chunk_set.vectors:
        try:
            raw = base64.b64decode(item.data, validate=True)
        except ValueError:
            continue
        if item.seq not in seqs or len(raw) != chunk_set.dim * 4:
            continue
        vector = np.frombuffer(raw, dtype="<f4")
        if not np.isfinite(vector).all():
            continue
        items.append((chunk_id(meta.id, item.seq), vector.astype(np.float32).tolist()))
    if items:
        store.save_vectors(chunk_set.model_id, items)


# ---------------------------------------------------------------------- originals


def _suffix(head: bytes, meta: DocumentMeta) -> str:
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if head.startswith(b"PK\x03\x04"):
        suffix = Path(meta.file_name).suffix.lower()
        return suffix if suffix in EXCEL_SUFFIXES else ".xlsx"
    raise TeamRejectedError("File gốc tải về không phải PDF hay Excel.")


def _finish_download(part: Path, meta: DocumentMeta, root: Path) -> Path:
    """Check the downloaded bytes (hash, type) and move them into place. Blocking."""
    digest = hashlib.sha256()
    with part.open("rb") as handle:
        head = handle.read(8)
        digest.update(head)
        while chunk := handle.read(MB):
            digest.update(chunk)
    if digest.hexdigest() != meta.id:
        raise TeamRejectedError("File gốc tải về không khớp mã băm của tài liệu.")
    target = root / f"{meta.id}{_suffix(head, meta)}"
    os.replace(part, target)
    return target


async def download_original(service: TeamService, document_id: str) -> Path:
    """Download a document's original into the local store (and its shared OCR pages, so a
    re-extraction here does not OCR again). Raises :class:`TeamError`."""
    runtime = service.runtime
    store = runtime.documents()
    existing = store.original(document_id)
    if existing is not None:
        return existing
    meta = runtime.database().get_document(document_id)
    if meta is None:
        raise TeamRejectedError("Không có tài liệu này trên máy.", status=404)
    store.root.mkdir(parents=True, exist_ok=True)
    part = store.root / f".{document_id}.{uuid.uuid4().hex}.part"
    try:
        await service.client.download_file(document_id, part, service.settings.max_download_mb * MB)
        path = await asyncio.to_thread(_finish_download, part, meta, store.root)
    finally:
        part.unlink(missing_ok=True)
    service.note_ok()
    log.info("team_original_downloaded", document_id=document_id)
    if path.suffix == ".pdf" and meta.page_count:
        try:
            await _download_pages(service, document_id, meta.page_count)
        except TeamUnavailableError as exc:  # the file is here; OCR pages are a bonus
            log.info("team_pages_skipped", document_id=document_id, error=exc.message)
    return path


async def _download_pages(service: TeamService, document_id: str, page_count: int) -> None:
    cache = service.runtime.documents().ocr_cache
    for start in range(1, page_count + 1, MAX_OCR_PAGES_PER_REQUEST):
        end = min(start + MAX_OCR_PAGES_PER_REQUEST - 1, page_count)
        for item in await service.client.get_pages(document_id, start, end):
            try:
                page = PageText.from_json(dict(item.data))
            except (ValueError, KeyError, TypeError):
                continue
            if page.page_number == item.page and page.engine == item.engine:
                cache.put(document_id, page)
