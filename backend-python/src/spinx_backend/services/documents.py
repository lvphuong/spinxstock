"""Document ingestion: keep a copy of the original, extract, validate and store the facts."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import structlog

from spinx_backend.documents.excel import EXCEL_MIME, EXCEL_SUFFIXES, read_excel_pages
from spinx_backend.documents.ingest import (
    IngestError,
    IngestResult,
    ProgressFn,
    ingest_pages,
    ingest_pdf,
    sha256_file,
    ticker_from_file_name,
)
from spinx_backend.documents.ocr import OcrEngine
from spinx_backend.documents.pdf import DirPageCache
from spinx_backend.storage.db import Database

log = structlog.get_logger(__name__)

SUPPORTED_SUFFIXES = (".pdf", *EXCEL_SUFFIXES)
MAX_FILE_BYTES = 300 * 1024 * 1024


class IngestCancelledError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class DocumentStore:
    """``<data_dir>/documents``: originals as ``<sha256><suffix>``, OCR cache in ``.ocr-cache``."""

    root: Path

    @property
    def ocr_cache(self) -> DirPageCache:
        return DirPageCache(self.root / ".ocr-cache")

    def keep_original(self, source: Path, document_id: str) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / f"{document_id}{source.suffix.lower()}"
        if not target.exists():
            shutil.copy2(source, target)
        return target

    def original(self, document_id: str) -> Path | None:
        for suffix in SUPPORTED_SUFFIXES:
            path = self.root / f"{document_id}{suffix}"
            if path.is_file():
                return path
        return None

    def remove(self, document_id: str) -> None:
        for path in self.root.glob(f"{document_id}.*"):
            path.unlink(missing_ok=True)
        cache = self.root / ".ocr-cache" / document_id
        if cache.is_dir():
            shutil.rmtree(cache, ignore_errors=True)


def check_source(path: Path) -> None:
    if not path.is_absolute():
        raise IngestError("Cần đường dẫn tuyệt đối tới file.")
    if not path.is_file():
        raise IngestError(f"Không tìm thấy file: {path}")
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise IngestError(
            f"Định dạng {path.suffix or '(không có đuôi)'} chưa hỗ trợ; dùng PDF hoặc Excel .xlsx."
        )
    if path.stat().st_size > MAX_FILE_BYTES:
        raise IngestError("File lớn hơn 300 MB.")


def ingest_file(
    source: Path,
    *,
    ticker: str | None,
    store: DocumentStore,
    db: Database,
    ocr_factory: Callable[[], OcrEngine | None],
    full_scan: bool = False,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> IngestResult:
    """Blocking (OCR is CPU-bound): run it in a worker thread. ``cancel`` is checked at every
    progress step, i.e. between pages."""
    check_source(source)

    def progress(stage: str, done: int, total: int, message: str) -> None:
        if cancel is not None and cancel.is_set():
            raise IngestCancelledError
        if on_progress is not None:
            on_progress(stage, done, total, message)

    ticker = (ticker or ticker_from_file_name(source.name) or "").upper() or None
    if ticker is None:
        raise IngestError(
            "Không xác định được mã cổ phiếu từ tên file; hãy chọn mã cổ phiếu khi tải tài liệu."
        )
    progress("hashing", 0, 1, "Tính mã băm tài liệu")
    document_id = sha256_file(source)
    stored = store.keep_original(source, document_id)
    if stored.suffix in EXCEL_SUFFIXES:
        progress("reading", 0, 1, "Đọc file Excel")
        pages = read_excel_pages(stored)
        result = ingest_pages(
            pages,
            document_id=document_id,
            file_name=source.name,
            size_bytes=stored.stat().st_size,
            page_count=None,
            ticker=ticker,
            mime_type=EXCEL_MIME,
            full_scan=full_scan,
            on_progress=progress,
        )
    else:
        result = ingest_pdf(
            stored,
            ticker=ticker,
            ocr=ocr_factory(),
            cache=store.ocr_cache,
            full_scan=full_scan,
            on_progress=progress,
            file_name=source.name,
        )
    progress("saving", 0, 1, "Lưu số liệu")
    db.save_document(result.meta, result.assembly.statements, result.warnings)
    log.info(
        "document_saved",
        document_id=document_id,
        ticker=ticker,
        period=result.meta.period,
        status=result.meta.ingest_status.value,
        facts=result.assembly.fact_count,
    )
    return result
