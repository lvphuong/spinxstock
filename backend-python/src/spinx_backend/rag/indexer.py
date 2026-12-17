"""Full-text indexing of a stored document, run after its facts are extracted.

Statement extraction stops reading once the financial statements are found; the notes, the
management discussion and the rest of an annual report matter to the agent too, so indexing
reads every page (up to ``max_pages``). Scanned pages already OCR'd during extraction come from
the OCR cache. Vectors are added in a second, async step; when the embedding service is not
available the chunks stay searchable by keyword and the missing vectors are filled in later.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import structlog

from spinx_backend.documents.excel import EXCEL_SUFFIXES, iter_excel_pages
from spinx_backend.documents.layout import PageText
from spinx_backend.documents.ocr import OcrEngine
from spinx_backend.documents.pdf import PageCache, iter_pdf_pages, pdf_page_count
from spinx_backend.providers.embeddings.base import EmbeddingError, EmbeddingProvider
from spinx_backend.rag.chunking import chunk_pages
from spinx_backend.rag.store import ChunkStore

log = structlog.get_logger(__name__)

ProgressFn = Callable[[str, int, int, str], None]


class IndexCancelledError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class TextIndexResult:
    pages_read: int
    page_count: int
    chunks: int
    truncated: bool


def _pages(
    path: Path,
    document_id: str,
    ocr: OcrEngine | None,
    cache: PageCache | None,
    max_pages: int,
) -> tuple[Iterator[PageText], int]:
    if path.suffix.lower() in EXCEL_SUFFIXES:
        sheets = list(iter_excel_pages(path))
        return iter(sheets[:max_pages]), len(sheets)
    total = pdf_page_count(path)
    numbers = range(1, min(total, max_pages) + 1)
    return iter_pdf_pages(path, doc_id=document_id, ocr=ocr, cache=cache, pages=numbers), total


def index_document_text(
    path: Path,
    *,
    document_id: str,
    ticker: str | None,
    store: ChunkStore,
    ocr: OcrEngine | None,
    cache: PageCache | None,
    max_pages: int = 400,
    chunk_chars: int = 1200,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> TextIndexResult:
    """Blocking (may OCR): run in a worker thread. Replaces the document's previous chunks."""
    pages_iter, total = _pages(path, document_id, ocr, cache, max_pages)
    limit = min(total, max_pages)

    def tracked() -> Iterable[PageText]:
        for index, page in enumerate(pages_iter, start=1):
            if cancel is not None and cancel.is_set():
                raise IndexCancelledError
            if on_progress is not None:
                on_progress("indexing", index, limit, f"Tạo chỉ mục trang {index}/{limit}")
            yield page

    pages = list(tracked())
    chunks = chunk_pages(pages, target_chars=chunk_chars)
    store.replace_chunks(document_id, ticker, chunks)
    log.info(
        "document_text_indexed",
        document_id=document_id,
        pages=len(pages),
        page_count=total,
        chunks=len(chunks),
    )
    return TextIndexResult(len(pages), total, len(chunks), truncated=total > max_pages)


async def embed_pending(
    store: ChunkStore,
    embeddings: EmbeddingProvider,
    *,
    document_id: str | None = None,
    on_progress: ProgressFn | None = None,
) -> int:
    """Embed chunks that have no vector for the active model. Returns how many were added.
    Raises :class:`EmbeddingError` when the service fails (already-saved vectors are kept)."""
    pending = store.chunks_without_vectors(embeddings.model_id, document_id)
    done = 0
    batch = max(1, embeddings.max_batch)
    for start in range(0, len(pending), batch):
        items = pending[start : start + batch]
        vectors = await embeddings.embed_documents([text for _, text in items])
        if len(vectors) != len(items):
            raise EmbeddingError("Số vector trả về không khớp số đoạn văn.")
        store.save_vectors(
            embeddings.model_id, [(cid, vec) for (cid, _), vec in zip(items, vectors, strict=True)]
        )
        done += len(items)
        if on_progress is not None:
            on_progress("embedding", done, len(pending), f"Tạo vector {done}/{len(pending)}")
    return done
