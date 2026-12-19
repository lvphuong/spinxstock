"""Split document pages into retrieval chunks that never cross a page (so citations stay exact).

Lines come from the positioned text (reading order). A chunk is cut at a blank-ish gap or a
heading when it reaches the target size, and is never longer than twice the target. The latest
heading seen (a numbered or upper-case line, e.g. "5. TIỀN VÀ CÁC KHOẢN TƯƠNG ĐƯƠNG TIỀN") is
kept with each chunk to give the model context.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from spinx_backend.documents.layout import PageText, group_rows

_HEADING = re.compile(r"^(?:[IVX]{1,5}\.|\d{1,2}(?:\.\d{1,2})*\.?|[A-Z]\.)\s+\S")
MIN_CHUNK_CHARS = 80
#: Version of the chunking rules. Raise it whenever a change here (or in the page text it reads)
#: chunks a document differently: the team server replaces a chunk set by a higher version only.
CHUNKER_VERSION = 1


@dataclass(frozen=True, slots=True)
class Chunk:
    seq: int
    page: int
    printed_page: str | None
    heading: str | None
    text: str


def _is_heading(line: str) -> bool:
    letters = [c for c in line if c.isalpha()]
    if not letters or len(line) > 140:
        return False
    upper = sum(c.isupper() for c in letters) / len(letters)
    return (upper > 0.8 and len(letters) >= 6) or (bool(_HEADING.match(line)) and upper > 0.5)


def page_lines(page: PageText) -> list[tuple[str, bool]]:
    """(line, starts a new paragraph) in reading order."""
    rows = group_rows(page.boxes)
    out: list[tuple[str, bool]] = []
    prev_bottom: float | None = None
    for row in rows:
        text = " ".join(row.text.split())
        if not text:
            continue
        height = max(row.y1 - row.y0, 1.0)
        gap = (row.y0 - prev_bottom) if prev_bottom is not None else 0.0
        out.append((text, gap > 0.9 * height))
        prev_bottom = row.y1
    return out


def chunk_pages(pages: Iterable[PageText], target_chars: int = 1200) -> list[Chunk]:
    chunks: list[Chunk] = []
    heading: str | None = None
    for page in pages:
        buffer: list[str] = []
        size = 0
        start_heading = heading

        def emit(lines: list[str], chunk_heading: str | None, page: PageText = page) -> None:
            text = "\n".join(lines).strip()
            if not text:
                return
            last = chunks[-1] if chunks else None
            if len(text) < MIN_CHUNK_CHARS and last is not None and last.page == page.page_number:
                chunks[-1] = Chunk(
                    last.seq, last.page, last.printed_page, last.heading, f"{last.text}\n{text}"
                )
                return
            chunks.append(Chunk(len(chunks), page.page_number, page.label, chunk_heading, text))

        for line, new_paragraph in page_lines(page):
            is_heading = _is_heading(line)
            if buffer and (
                (is_heading and size >= MIN_CHUNK_CHARS)
                or (size >= target_chars and new_paragraph)
                or size + len(line) > 2 * target_chars
            ):
                emit(buffer, start_heading)
                buffer, size = [], 0
            if is_heading:
                heading = line[:140]
            if not buffer:
                start_heading = heading
            buffer.append(line)
            size += len(line) + 1
        emit(buffer, start_heading)
    return chunks
