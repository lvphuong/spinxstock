"""Positioned text on a page, from a PDF text layer or OCR, and grouping into visual rows.

Coordinates are PDF points in the *displayed* (rotation-applied) page, origin top-left.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from spinx_backend.contracts.documents import PageQuality


class TextSource(StrEnum):
    TEXT_LAYER = "text_layer"
    OCR = "ocr"
    EXCEL = "excel"


@dataclass(frozen=True, slots=True)
class TextBox:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    confidence: float = 1.0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def to_json(self) -> list[Any]:
        return [
            round(self.x0, 2),
            round(self.y0, 2),
            round(self.x1, 2),
            round(self.y1, 2),
            self.text,
            round(self.confidence, 3),
        ]

    @classmethod
    def from_json(cls, raw: list[Any]) -> TextBox:
        x0, y0, x1, y1, text, conf = raw
        return cls(float(x0), float(y0), float(x1), float(y1), str(text), float(conf))


@dataclass(frozen=True, slots=True)
class RowRef:
    """Maps a y coordinate back to a source row (Excel sheets laid out as pages)."""

    first_row: int
    top: float  # y centre of ``first_row``
    step: float

    def row_at(self, y: float) -> int:
        return self.first_row + round((y - self.top) / self.step)


@dataclass(frozen=True, slots=True)
class PageText:
    page_number: int  # 1-based
    width: float
    height: float
    boxes: tuple[TextBox, ...]
    source: TextSource
    quality: PageQuality
    engine: str | None = None  # OCR engine id, for cache invalidation and provenance
    label: str | None = None  # where the page comes from when not a PDF page ("Sheet 'CDKT'")
    row_ref: RowRef | None = None

    @property
    def text(self) -> str:
        """Reading-order text (rows top to bottom, boxes left to right)."""
        return "\n".join(row.text for row in group_rows(self.boxes))

    def to_json(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "width": round(self.width, 2),
            "height": round(self.height, 2),
            "source": self.source.value,
            "quality": self.quality.value,
            "engine": self.engine,
            "boxes": [b.to_json() for b in self.boxes],
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> PageText:
        return cls(
            page_number=int(raw["page_number"]),
            width=float(raw["width"]),
            height=float(raw["height"]),
            boxes=tuple(TextBox.from_json(b) for b in raw["boxes"]),
            source=TextSource(raw["source"]),
            quality=PageQuality(raw["quality"]),
            engine=raw.get("engine"),
        )


@dataclass(slots=True)
class Row:
    boxes: list[TextBox] = field(default_factory=list)

    @property
    def y0(self) -> float:
        return min(b.y0 for b in self.boxes)

    @property
    def y1(self) -> float:
        return max(b.y1 for b in self.boxes)

    @property
    def cy(self) -> float:
        return statistics.fmean(b.cy for b in self.boxes)

    @property
    def text(self) -> str:
        return " ".join(b.text for b in sorted(self.boxes, key=lambda b: b.x0))


def median_height(boxes: tuple[TextBox, ...] | list[TextBox]) -> float:
    heights = [b.height for b in boxes if b.height > 0]
    return statistics.median(heights) if heights else 10.0


def group_rows(
    boxes: tuple[TextBox, ...] | list[TextBox], tolerance: float | None = None
) -> list[Row]:
    """Cluster boxes whose vertical centres are within ``tolerance`` (default: 0.5 x median
    box height) into rows, top to bottom; boxes in a row are sorted left to right."""
    if not boxes:
        return []
    tol = tolerance if tolerance is not None else 0.5 * median_height(boxes)
    rows: list[Row] = []
    for box in sorted(boxes, key=lambda b: b.cy):
        if rows and abs(box.cy - rows[-1].cy) <= tol:
            rows[-1].boxes.append(box)
        else:
            rows.append(Row([box]))
    for row in rows:
        row.boxes.sort(key=lambda b: b.x0)
    return rows
