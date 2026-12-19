"""Document ingest as a streamed task: progress events per page, then the stored document."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from spinx_backend.documents.excel import ExcelError
from spinx_backend.documents.ingest import IngestError
from spinx_backend.documents.ocr import OcrUnavailableError
from spinx_backend.errors import ApiError
from spinx_backend.providers.embeddings.base import EmbeddingError
from spinx_backend.rag.indexer import IndexCancelledError, embed_pending, index_document_text
from spinx_backend.services.documents import ingest_file
from spinx_backend.tasks.manager import RunOutcome, TaskContext
from spinx_backend.team.uploads import queue_document_upload
from spinx_contracts.agent import ArtifactCreatedPayload, ArtifactKind, JobProgressPayload
from spinx_contracts.common import ErrorCode
from spinx_contracts.documents import DocumentMeta

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime

log = structlog.get_logger(__name__)


class _Progress:
    """Forwards progress callbacks from a worker thread to the task's event stream."""

    def __init__(self, ctx: TaskContext, loop: asyncio.AbstractEventLoop) -> None:
        self._ctx = ctx
        self._loop = loop
        self._pending: list[concurrent.futures.Future[object]] = []

    def __call__(self, stage: str, done: int, total: int, message: str) -> None:
        payload = JobProgressPayload(
            stage=stage, current=done, total=total or None, message=message
        )
        self._pending.append(asyncio.run_coroutine_threadsafe(self._ctx.emit(payload), self._loop))

    async def flush(self) -> None:
        """Wait until every event emitted so far is in the stream (keeps ``seq`` in order)."""
        pending, self._pending = self._pending, []
        for future in pending:
            await asyncio.wrap_future(future)


class IngestRunner:
    def __init__(self, runtime: Runtime, path: Path, ticker: str | None, full_scan: bool) -> None:
        self._runtime = runtime
        self._path = path
        self._ticker = ticker
        self._full_scan = full_scan

    @property
    def provider(self) -> str | None:
        return None

    @property
    def model(self) -> str | None:
        return None

    async def run(self, ctx: TaskContext) -> RunOutcome:
        cancel = threading.Event()
        progress = _Progress(ctx, asyncio.get_running_loop())

        if self._runtime.ingest_slots.locked():
            await ctx.emit(
                JobProgressPayload(stage="queued", current=0, message="Đang chờ tài liệu trước")
            )
        async with self._runtime.ingest_slots:
            try:
                result = await asyncio.to_thread(
                    ingest_file,
                    self._path,
                    ticker=self._ticker,
                    store=self._runtime.documents(),
                    db=self._runtime.database(),
                    ocr_factory=self._runtime.ocr_engine,
                    full_scan=self._full_scan,
                    on_progress=progress,
                    cancel=cancel,
                )
            except asyncio.CancelledError:
                cancel.set()  # the worker stops at its next page
                raise
            except (IngestError, ExcelError) as exc:
                raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
            except OcrUnavailableError as exc:
                raise ApiError(
                    503, ErrorCode.PROVIDER_UNAVAILABLE, "Không tải được bộ OCR.", detail=str(exc)
                ) from exc
        await progress.flush()
        meta = result.meta
        notes: list[str] = []
        if self._runtime.settings.rag.index_full_text:
            notes = await index_document(self._runtime, ctx, meta, progress, cancel)
        queue_document_upload(self._runtime, meta.id)  # no-op unless signed in to a team server
        counts = result.assembly.status_counts()
        summary = ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
        await ctx.emit(
            ArtifactCreatedPayload(
                artifact_id=meta.id,
                artifact_kind=ArtifactKind.DOCUMENT,
                title=f"{meta.ticker} {meta.period or '?'} — {meta.file_name} ({summary})"
                + (f" — {'; '.join(notes)}" if notes else ""),
            )
        )
        return RunOutcome()


class IndexRunner:
    """Rebuilds the search index of a stored document (after a failure, a change of embedding
    model, or for documents ingested before Phase 3)."""

    def __init__(self, runtime: Runtime, meta: DocumentMeta) -> None:
        self._runtime = runtime
        self._meta = meta

    @property
    def provider(self) -> str | None:
        return None

    @property
    def model(self) -> str | None:
        return None

    async def run(self, ctx: TaskContext) -> RunOutcome:
        cancel = threading.Event()
        progress = _Progress(ctx, asyncio.get_running_loop())
        if self._runtime.ingest_slots.locked():
            await ctx.emit(
                JobProgressPayload(stage="queued", current=0, message="Đang chờ tài liệu trước")
            )
        notes = await index_document(
            self._runtime, ctx, self._meta, progress, cancel, raise_errors=True
        )
        meta = self._meta
        queue_document_upload(self._runtime, meta.id)
        await ctx.emit(
            ArtifactCreatedPayload(
                artifact_id=meta.id,
                artifact_kind=ArtifactKind.DOCUMENT,
                title=f"Đã tạo lại chỉ mục: {meta.file_name}"
                + (f" — {'; '.join(notes)}" if notes else ""),
            )
        )
        return RunOutcome()


async def index_document(
    runtime: Runtime,
    ctx: TaskContext,
    meta: DocumentMeta,
    progress: _Progress,
    cancel: threading.Event,
    *,
    raise_errors: bool = False,
) -> list[str]:
    """Full-text chunks, then vectors. During an ingest the facts are already saved, so a failure
    here is reported as a note (search falls back to keywords, the index can be rebuilt later);
    an explicit rebuild (``raise_errors``) fails the task instead."""
    rag = runtime.settings.rag
    notes: list[str] = []
    stored = runtime.documents().original(meta.id)
    if stored is None:
        if raise_errors:
            raise ApiError(404, ErrorCode.NOT_FOUND, "Không còn file gốc của tài liệu.")
        return notes
    store = runtime.chunks()
    try:
        async with runtime.ingest_slots:
            indexed = await asyncio.to_thread(
                index_document_text,
                stored,
                document_id=meta.id,
                ticker=meta.ticker,
                store=store,
                ocr=runtime.ocr_engine() if stored.suffix == ".pdf" else None,
                cache=runtime.documents().ocr_cache,
                max_pages=rag.max_pages,
                chunk_chars=rag.chunk_chars,
                on_progress=progress,
                cancel=cancel,
            )
    except asyncio.CancelledError:
        cancel.set()
        raise
    except IndexCancelledError:
        raise asyncio.CancelledError from None
    except Exception as exc:
        log.warning("document_index_failed", document_id=meta.id, error=str(exc))
        if raise_errors:
            raise ApiError(
                500, ErrorCode.INTERNAL, "Không tạo được chỉ mục tìm kiếm.", detail=str(exc)
            ) from exc
        notes.append("chưa tạo được chỉ mục tìm kiếm")
        return notes
    await progress.flush()
    if indexed.truncated:
        notes.append(f"chỉ mục {indexed.pages_read}/{indexed.page_count} trang")
    embeddings = runtime.embeddings()
    if embeddings is None:
        notes.append("tìm kiếm theo từ khoá (chưa cấu hình embedding)")
        return notes
    try:
        await embed_pending(store, embeddings, document_id=meta.id, on_progress=progress)
    except EmbeddingError as exc:
        log.warning("document_embedding_failed", document_id=meta.id, error=str(exc))
        await progress.flush()
        await ctx.emit(
            JobProgressPayload(stage="embedding", current=0, message=f"Chưa tạo được vector: {exc}")
        )
        notes.append("tìm kiếm theo từ khoá (embedding lỗi)")
    await progress.flush()
    return notes
