"""Read PDF pages as positioned text: the text layer when it is usable, OCR otherwise.

Many published BCTC are scans of the signed paper copy. Some scans carry an invisible text layer
produced by the scanner's own OCR without Vietnamese support (e.g. "sAo cAo riNH HiNu" for
"BÁO CÁO TÌNH HÌNH"); such layers are rejected and the page is OCR'd again.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import pymupdf
import structlog

from spinx_backend.documents.layout import PageText, TextBox, TextSource
from spinx_backend.documents.ocr import OcrEngine
from spinx_backend.documents.text import legacy_font_ratio, vietnamese_mark_ratio
from spinx_contracts.documents import PageQuality

log = structlog.get_logger(__name__)

OCR_DPI = 200
MIN_LETTERS = 80
MIN_VIET_MARK_RATIO = 0.08
LEGACY_RATIO = 0.03
SCANNED_IMAGE_COVERAGE = 0.5


@dataclass(frozen=True, slots=True)
class TextLayerStats:
    letters: int
    viet_mark_ratio: float
    legacy_ratio: float
    image_coverage: float


def classify_page(stats: TextLayerStats) -> PageQuality:
    """Decide whether a page's text layer can be trusted."""
    if stats.letters >= MIN_LETTERS:
        if stats.legacy_ratio >= LEGACY_RATIO:
            return PageQuality.FONT_LEGACY
        if stats.viet_mark_ratio >= MIN_VIET_MARK_RATIO:
            return PageQuality.TEXT_OK
        # Plenty of letters but no Vietnamese marks: junk OCR layer over a scan, or a font
        # without a Unicode map. Either way the visible page must be OCR'd.
        return (
            PageQuality.SCANNED
            if stats.image_coverage >= SCANNED_IMAGE_COVERAGE
            else (PageQuality.FONT_LEGACY)
        )
    if stats.image_coverage >= SCANNED_IMAGE_COVERAGE:
        return PageQuality.SCANNED
    return PageQuality.EMPTY if stats.letters == 0 else PageQuality.TEXT_OK


def _image_coverage(page: pymupdf.Page) -> float:
    area = page.rect.width * page.rect.height
    if area <= 0:
        return 0.0
    covered = 0.0
    for info in page.get_image_info():
        x0, y0, x1, y1 = info["bbox"]
        covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return float(min(1.0, covered / area))


def text_layer_stats(page: pymupdf.Page, text: str) -> TextLayerStats:
    return TextLayerStats(
        letters=sum(1 for c in text if c.isalpha()),
        viet_mark_ratio=vietnamese_mark_ratio(text),
        legacy_ratio=legacy_font_ratio(text),
        image_coverage=_image_coverage(page),
    )


def text_layer_boxes(page: pymupdf.Page) -> list[TextBox]:
    """Words from the text layer merged into line segments (gaps > ~1.2 em split segments),
    so they look like OCR line boxes to the table parser."""
    words = page.get_text("words", sort=True)
    matrix = page.rotation_matrix
    segments: list[TextBox] = []
    current: list[tuple[pymupdf.Rect, str]] = []
    current_key: tuple[int, int] | None = None

    def flush() -> None:
        if not current:
            return
        rect = pymupdf.Rect(current[0][0])
        for r, _ in current[1:]:
            rect |= r
        segments.append(
            TextBox(rect.x0, rect.y0, rect.x1, rect.y1, " ".join(t for _, t in current))
        )
        current.clear()

    for x0, y0, x1, y1, word, block_no, line_no, _ in words:
        rect = pymupdf.Rect(x0, y0, x1, y1) * matrix
        key = (int(block_no), int(line_no))
        if current and (key != current_key or rect.x0 - current[-1][0].x1 > 1.2 * rect.height):
            flush()
        current.append((rect, str(word)))
        current_key = key
    flush()
    return segments


def render_page(page: pymupdf.Page, dpi: int = OCR_DPI) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()


def render_page_png(path: Path, page_number: int, dpi: int) -> bytes:
    """One page as PNG for the citation viewer; ``IndexError`` if the page does not exist."""
    with pymupdf.open(path) as doc:
        if not 1 <= page_number <= doc.page_count:
            raise IndexError(page_number)
        pix = doc[page_number - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
        return bytes(pix.tobytes("png"))


class PageCache(Protocol):
    def get(self, doc_id: str, page_number: int, engine_id: str) -> PageText | None: ...

    def put(self, doc_id: str, page: PageText) -> None: ...


class DirPageCache:
    """``<root>/<doc_id>/p<NNNN>.<engine>.json``; OCR results are deterministic per engine."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, doc_id: str, page_number: int, engine_id: str) -> Path:
        slug = "".join(c if c.isalnum() else "-" for c in engine_id)
        return self._root / doc_id / f"p{page_number:04d}.{slug}.json"

    def get(self, doc_id: str, page_number: int, engine_id: str) -> PageText | None:
        path = self._path(doc_id, page_number, engine_id)
        if not path.is_file():
            return None
        try:
            return PageText.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("ocr_cache_corrupt", path=str(path))
            return None

    def entries(self, doc_id: str) -> list[PageText]:
        """Every cached page of a document (unreadable files are skipped), by page number."""
        folder = self._root / doc_id
        if not folder.is_dir():
            return []
        pages: list[PageText] = []
        for path in sorted(folder.glob("p*.json")):
            try:
                pages.append(PageText.from_json(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("ocr_cache_corrupt", path=str(path))
        return pages

    def put(self, doc_id: str, page: PageText) -> None:
        if page.engine is None:
            return
        path = self._path(doc_id, page.page_number, page.engine)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(page.to_json(), ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


ProgressFn = Callable[[int, int, PageText], None]


def iter_pdf_pages(
    path: Path,
    *,
    doc_id: str,
    ocr: OcrEngine | None,
    cache: PageCache | None = None,
    pages: Iterable[int] | None = None,
    dpi: int = OCR_DPI,
) -> Iterator[PageText]:
    """Yield positioned text page by page (1-based numbers; default all), so a caller can stop
    early. Scanned pages go through OCR (cached per document, page and engine)."""
    with pymupdf.open(path) as doc:
        numbers = list(pages) if pages is not None else list(range(1, doc.page_count + 1))
        for number in numbers:
            page = doc[number - 1]
            text = page.get_text("text")
            quality = classify_page(text_layer_stats(page, text))
            if quality is PageQuality.TEXT_OK:
                yield PageText(
                    number,
                    page.rect.width,
                    page.rect.height,
                    tuple(text_layer_boxes(page)),
                    TextSource.TEXT_LAYER,
                    quality,
                )
                continue
            if quality is PageQuality.EMPTY or ocr is None:
                yield PageText(
                    number, page.rect.width, page.rect.height, (), TextSource.TEXT_LAYER, quality
                )
                continue
            cached = cache.get(doc_id, number, ocr.engine_id) if cache else None
            if cached is not None:
                yield cached
                continue
            scale = dpi / 72.0
            boxes = ocr.recognize(render_page(page, dpi), scale)
            result = PageText(
                number,
                page.rect.width,
                page.rect.height,
                tuple(boxes),
                TextSource.OCR,
                quality,
                engine=ocr.engine_id,
            )
            if cache is not None:
                cache.put(doc_id, result)
            yield result


def read_pdf_pages(
    path: Path,
    *,
    doc_id: str,
    ocr: OcrEngine | None,
    cache: PageCache | None = None,
    pages: Iterable[int] | None = None,
    dpi: int = OCR_DPI,
    on_page: ProgressFn | None = None,
) -> list[PageText]:
    """Return positioned text for each requested page (1-based numbers; default all)."""
    numbers = list(pages) if pages is not None else list(range(1, pdf_page_count(path) + 1))
    out: list[PageText] = []
    for index, result in enumerate(
        iter_pdf_pages(path, doc_id=doc_id, ocr=ocr, cache=cache, pages=numbers, dpi=dpi)
    ):
        out.append(result)
        if on_page is not None:
            on_page(index + 1, len(numbers), result)
    return out


def pdf_page_count(path: Path) -> int:
    with pymupdf.open(path) as doc:
        return int(doc.page_count)
