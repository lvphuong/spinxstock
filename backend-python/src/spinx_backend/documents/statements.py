"""Extract statement tables (rows x value columns) from positioned page text.

Works on OCR line boxes and text-layer segments alike. Columns are found from the content, not
from fixed positions:

* value columns are clusters of right-aligned amounts;
* the "Mã số" column (enterprise templates) is a vertical cluster of 2-3 digit codes, confirmed
  by a "Mã số" header above it or by appearing on most value rows. It sits left of the labels in
  some layouts and right of them in others. Bank templates have no codes, and their note column
  ("24", "25", ...) must not be mistaken for one;
* header text above the first data row is attached to the columns, keeping a column's own text
  ("2025", "30/09/2026", "Năm nay") apart from text spanning several columns ("Tại ngày 31
  tháng 12 năm") and from group headers ("Quý III", "Lũy kế").

Wrapped labels are re-attached to their item. With codes, the code sits on the first line and the
numbers on the first or the last line; without codes the numbers sit on the last line.
"""

from __future__ import annotations

import itertools
import re
import statistics
from dataclasses import dataclass, field, replace

from spinx_backend.contracts.financials import ReportScope, StatementType
from spinx_backend.documents.classify import TitleMatch, match_title
from spinx_backend.documents.layout import (
    PageText,
    Row,
    RowRef,
    TextBox,
    group_rows,
    median_height,
)
from spinx_backend.documents.numbers import (
    NumberStyle,
    ParsedAmount,
    UnitScale,
    detect_unit,
    detect_unit_words,
    is_strong_amount,
    parse_table_amount,
)
from spinx_backend.documents.text import fold

CODE_RE = re.compile(r"^\d{2,3}[a-z]?$")
_NOTE_ONE = r"(?:[IVX]{1,4}\.)?\d{1,2}(?:\.\d{1,2})?(?:\s?\([a-z0-9]{1,3}\))?[a-z]?"
NOTE_RE = re.compile(rf"^{_NOTE_ONE}(?:\s*[,;&]\s*{_NOTE_ONE})*\.?$", re.I)
COLUMN_GAP = 22.0  # points between right edges of different value columns
MIN_COLUMN_MEMBERS = 3
CODE_COVERAGE = 0.6  # share of value rows that must carry a code when there is no "Mã số" header
# Signature block / place-and-date line that ends a statement table (OCR-tolerant).
_STOP_RE = re.compile(
    r"^(?:nguoi l\w{0,2}p|nguoi phe duy\w{0,2}t|k\w toan tr\w{0,3}ng|t\w{0,2}ng giam d\w{0,2}c"
    r"|giam d\w{0,2}c|lap ngay|chu ky|ha n\w{0,2}i\s*,?\s*(?:viet nam|ngay)|tp\.? ho chi minh)"
)
_OFF_BALANCE = ("chi tieu ngoai bang", "chi tieu ngoai bao cao tinh hinh")
_GROUP_WORDS = ("quy", "luy ke", "tu dau nam", "6 thang", "9 thang")


@dataclass(slots=True)
class Cell:
    text: str
    amount: ParsedAmount | None  # None: printed but unreadable


@dataclass(slots=True)
class Column:
    index: int
    x0: float
    x1: float
    own: list[str] = field(default_factory=list)  # header boxes above this column only
    spanning: list[str] = field(default_factory=list)  # header boxes covering several columns
    group: str = ""  # nearest group header, e.g. "Quý III" / "Lũy kế"

    @property
    def center(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def header(self) -> str:
        return " ".join([self.group, *self.spanning, *self.own]).strip()


@dataclass(slots=True)
class StatementRow:
    page_number: int
    code: str | None
    label_lines: list[str]
    note: str | None
    cells: list[Cell | None]
    y: float
    bbox: tuple[float, float, float, float]
    indent: float  # x0 of the first label line (hierarchy hint for templates without codes)

    @property
    def label(self) -> str:
        return " ".join(self.label_lines).strip()

    @property
    def label_key(self) -> str:
        return fold(self.label)


@dataclass(slots=True)
class PageTable:
    page_number: int
    statement_type: StatementType
    title: str
    continued: bool
    scope: ReportScope | None
    unit: UnitScale | None
    form_code: str | None
    header_lines: list[str]
    columns: list[Column]
    rows: list[StatementRow]
    has_code_column: bool
    warnings: list[str] = field(default_factory=list)
    page_label: str | None = None
    row_ref: RowRef | None = None


@dataclass(slots=True)
class _VisualRow:
    row: Row
    code: TextBox | None = None
    note: TextBox | None = None
    cells: dict[int, TextBox] = field(default_factory=dict)
    label_boxes: list[TextBox] = field(default_factory=list)

    @property
    def label(self) -> str:
        return " ".join(b.text for b in sorted(self.label_boxes, key=lambda b: b.x0))


# ------------------------------------------------------------------------------ geometry helpers


_GLUED = re.compile(r"\(\d{1,3}(?:[.,]\d{3})+\)|-?\d{1,3}(?:[.,]\d{3})+|-")


def _split_glued(token: str) -> list[str] | None:
    """ "(a)(b)" glued at a parenthesis → ["(a)", "(b)"]. Numbers glued without a parenthesis at
    the joint ("1.2342.345") are ambiguous and are not split."""
    glued = _GLUED.findall(token)
    if not glued or "".join(glued) != token:
        return None
    if all(a.endswith(")") or b.startswith("(") for a, b in itertools.pairwise(glued)):
        return glued
    return None


def _amount_tokens(text: str, style: NumberStyle) -> list[str] | None:
    """Split a box holding several amounts, separated by spaces and/or glued at parentheses."""
    out: list[str] = []
    for word in text.split():
        parts = _split_glued(word)
        if parts is None:
            return None
        out.extend(parts)
    if len(out) >= 2 and all(is_strong_amount(t, style) for t in out):
        return out
    return None


def split_merged_amounts(boxes: list[TextBox], style: NumberStyle) -> list[TextBox]:
    """OCR sometimes returns adjacent amounts as one line box ("13.043.632.833.797
    11.069.666.417.819", "(14.607.166.041.086)(23.862.760.654.722)"); split it by character
    position."""
    out: list[TextBox] = []
    for box in boxes:
        tokens = _amount_tokens(box.text, style)
        if tokens is None:
            out.append(box)
            continue
        total = len(box.text)
        width = box.x1 - box.x0
        offset = 0
        for token in tokens:
            start = box.text.index(token, offset)
            offset = start + len(token)
            out.append(
                TextBox(
                    box.x0 + width * start / total,
                    box.y0,
                    box.x0 + width * offset / total,
                    box.y1,
                    token,
                    box.confidence,
                )
            )
    return out


def _cluster_1d(values: list[tuple[float, TextBox]], gap: float) -> list[list[TextBox]]:
    clusters: list[list[tuple[float, TextBox]]] = []
    for value, box in sorted(values, key=lambda v: v[0]):
        if clusters and value - clusters[-1][-1][0] <= gap:
            clusters[-1].append((value, box))
        else:
            clusters.append([(value, box)])
    return [[box for _, box in cluster] for cluster in clusters]


def find_value_columns(boxes: list[TextBox], style: NumberStyle) -> list[Column]:
    strong = [(b.x1, b) for b in boxes if is_strong_amount(b.text, style)]
    clusters = [c for c in _cluster_1d(strong, COLUMN_GAP) if len(c) >= MIN_COLUMN_MEMBERS]
    columns = [
        Column(i, min(b.x0 for b in c), max(b.x1 for b in c)) for i, c in enumerate(clusters)
    ]
    merged: list[Column] = []
    for col in sorted(columns, key=lambda c: c.x1):
        if merged and col.x0 < merged[-1].x1 - 4 and col.x1 - merged[-1].x1 < COLUMN_GAP:
            merged[-1].x1 = max(merged[-1].x1, col.x1)
            merged[-1].x0 = min(merged[-1].x0, col.x0)
        else:
            merged.append(col)
    for i, col in enumerate(merged):
        col.index = i
    return merged


def _assign_cell(box: TextBox, columns: list[Column]) -> int | None:
    for col in columns:
        if abs(box.x1 - col.x1) <= COLUMN_GAP / 2 or (
            box.x0 >= col.x0 - 6 and box.x1 <= col.x1 + 6
        ):
            return col.index
    return None


def _has_value(row: Row, columns: list[Column], style: NumberStyle) -> bool:
    return any(
        is_strong_amount(b.text, style) and _assign_cell(b, columns) is not None for b in row.boxes
    )


def find_code_column(
    rows: list[Row], columns: list[Column], style: NumberStyle
) -> tuple[float, float] | None:
    """The 'Mã số' column: a cluster of 2-3 digit tokens left of the values, confirmed by a
    'Mã số' header above it or by appearing on most rows that carry values."""
    first_value_x0 = min(c.x0 for c in columns)
    candidates = [
        (b.cx, b)
        for r in rows
        for b in r.boxes
        if CODE_RE.match(_clean_code(b.text.strip())) and b.x1 <= first_value_x0 + 2
    ]
    clusters = [c for c in _cluster_1d(candidates, 12.0) if len(c) >= MIN_COLUMN_MEMBERS]
    if not clusters:
        return None
    value_rows = [r for r in rows if _has_value(r, columns, style)]
    headers = [
        b for r in rows for b in r.boxes if re.fullmatch(r"m\w?(\s+s\w{0,2})?", fold(b.text))
    ]
    for cluster in sorted(clusters, key=len, reverse=True):
        x0 = min(b.x0 for b in cluster) - 3
        x1 = max(b.x1 for b in cluster) + 3
        top = min(b.y0 for b in cluster)
        has_header = any(h.y1 <= top and h.x1 >= x0 - 4 and h.x0 <= x1 + 4 for h in headers)
        coded = {id(b) for b in cluster}
        covered = sum(1 for r in value_rows if any(id(b) in coded for b in r.boxes))
        if has_header or (value_rows and covered / len(value_rows) >= CODE_COVERAGE):
            return (x0, x1)
    return None


def _first_data_row(
    rows: list[Row],
    start: int,
    columns: list[Column],
    style: NumberStyle,
    code_span: tuple[float, float] | None,
) -> int:
    for i in range(start, len(rows)):
        if _has_value(rows[i], columns, style):
            return i
        for b in rows[i].boxes:
            if code_span and CODE_RE.match(b.text.strip()) and code_span[0] <= b.cx <= code_span[1]:
                return i
    return len(rows)


_TRAILING_CODE = re.compile(r"^(?P<label>.*[^\d\s])\s*(?P<code>\d{2,3}[a-z]?)$")


def _split_glued_code(boxes: list[TextBox], code_span: tuple[float, float]) -> list[TextBox]:
    """A label box running into the code column ("...quy đổi ngoại tệ61"): split the code off."""
    out: list[TextBox] = []
    for box in boxes:
        m = _TRAILING_CODE.match(box.text.strip())
        if m is None or not (
            box.x0 < code_span[0] - 10 and code_span[0] <= box.x1 <= code_span[1] + 6
        ):
            out.append(box)
            continue
        code_x0 = max(code_span[0] - 2, box.x1 - (code_span[1] - code_span[0]) - 4)
        out.append(replace(box, x1=code_x0 - 1, text=m["label"]))
        out.append(replace(box, x0=code_x0, text=m["code"]))
    return out


def _clean_code(text: str) -> str:
    """Stray punctuation inside a printed code ("1.35" for 135, "26'b")."""
    cleaned = re.sub(r"[.,'`´\-]", "", text)
    return cleaned if len(text) <= 5 and cleaned != text else text


def _overlapping(box: TextBox, columns: list[Column]) -> list[Column]:
    """Columns under a header box: overlap of 30 % of the box, or of half the column."""
    width = max(box.x1 - box.x0, 1.0)
    return [
        c
        for c in columns
        if (ov := min(box.x1, c.x1) - max(box.x0, c.x0)) > 0.3 * width
        or ov > 0.5 * max(c.x1 - c.x0, 1.0)
    ]


_HEADER_PIECE = re.compile(
    r"n\w{0,2}m\s*nay|n\w{0,2}m\s*tr\w{0,3}c|\d{1,2}/\d{1,2}/\d{4}|\b(?:19|20)\d{2}\b",
    re.IGNORECASE,
)


def _split_header(text: str, n_columns: int) -> list[str] | None:
    """One OCR box over several columns holding one header per column ("Năm nay Năm trước",
    "30/9/2026 31/12/2025"): split it when the pieces are exactly one per column."""
    pieces = _HEADER_PIECE.findall(text)
    if len(pieces) != n_columns or _HEADER_PIECE.sub("", text).strip():
        return None
    return pieces


def _assign_headers(header_rows: list[Row], columns: list[Column]) -> None:
    """Header text over exactly one column is that column's own header; text over several
    columns is spanning context. Group words ("Quý III", "Lũy kế", "9 tháng") over several
    columns, or over none (centred in a gap), become the group of the nearest columns."""
    first_x0 = min(c.x0 for c in columns)
    for row in header_rows:
        for box in row.boxes:
            if box.x0 < first_x0 - 40:  # document-level text, not a column header
                continue
            hits = _overlapping(box, columns)
            is_group = any(w in fold(box.text) for w in _GROUP_WORDS)
            pieces = _split_header(box.text, len(hits)) if len(hits) > 1 else None
            if len(hits) == 1:
                hits[0].own.append(box.text)
            elif pieces is not None:
                for col, piece in zip(sorted(hits, key=lambda c: c.x0), pieces, strict=True):
                    col.own.append(piece)
            elif is_group:
                targets = hits or sorted(columns, key=lambda c: abs(c.center - box.cx))[:2]
                for col in targets:
                    col.group = f"{col.group} {box.text}".strip()
            else:
                for col in hits:
                    col.spanning.append(box.text)


def _is_heading(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 4 and sum(c.isupper() for c in letters) / len(letters) > 0.7


# ------------------------------------------------------------------------------ extraction


def extract_page_table(
    page: PageText,
    style: NumberStyle = NumberStyle.VN,
    title: TitleMatch | None = None,
    *,
    expect_codes: bool | None = None,
) -> PageTable | None:
    """Parse one statement page. ``expect_codes=False`` for templates without "Mã số" (banks).

    Returns None if the page has no recognisable statement title or no value columns.
    """
    rows = group_rows(split_merged_amounts(list(page.boxes), style))
    title = title or match_title(rows, page.height)
    if title is None or title.statement_type is StatementType.NOTES:
        return None
    body = rows[title.row_index + 1 :]
    columns = find_value_columns([b for r in body for b in r.boxes], style)
    if not columns:
        return None
    first_value_x0 = min(c.x0 for c in columns)
    code_span = None if expect_codes is False else find_code_column(body, columns, style)
    first_data = _first_data_row(rows, title.row_index + 1, columns, style, code_span)
    if code_span is None:
        # Without codes the numbers sit on the last line of a wrapped label: pull the label
        # lines right above the first value row out of the header.
        line_gap = 2.2 * median_height([b for r in rows for b in r.boxes])
        while (
            first_data - 1 > title.row_index
            and all(b.x1 < first_value_x0 - 4 for b in rows[first_data - 1].boxes)
            and rows[first_data].cy - rows[first_data - 1].cy <= line_gap
            and not _is_heading(rows[first_data - 1].text)
        ):
            first_data -= 1
    header_rows = rows[title.row_index + 1 : first_data]
    _assign_headers(header_rows, columns)
    header_lines = [r.text for r in rows[: title.row_index + 1]] + [r.text for r in header_rows]
    statement_type = title.statement_type
    warnings: list[str] = []
    if any(any(k in fold(line) for k in _OFF_BALANCE) for line in header_lines):
        statement_type = StatementType.OFF_BALANCE_SHEET
    unit = next((u for line in header_lines if (u := detect_unit(line)) is not None), None)
    if unit is None:
        unit = next(
            (u for c in columns for text in c.own + c.spanning if (u := detect_unit_words(text))),
            None,
        )
    form = next(
        (
            line
            for line in header_lines
            if re.search(r"\bm\w{0,2}u\s*s\w{0,2}\b|\btctd\b", fold(line))
        ),
        None,
    )

    visual: list[_VisualRow] = []
    for row in rows[first_data:]:
        folded = fold(row.text)
        if _STOP_RE.match(folded):
            break
        if (
            any(k in folded for k in _OFF_BALANCE)
            and statement_type is not StatementType.OFF_BALANCE_SHEET
        ):
            warnings.append("Bỏ qua phần chỉ tiêu ngoài bảng ở cuối trang.")
            break
        vr = _VisualRow(row)
        boxes = _split_glued_code(row.boxes, code_span) if code_span else row.boxes
        for box in boxes:
            text = box.text.strip()
            col = _assign_cell(box, columns) if box.x1 > first_value_x0 - 4 else None
            if (
                col is not None
                and col not in vr.cells
                and parse_table_amount(text, style) is not None
            ):
                vr.cells[col] = box
            elif (
                code_span is not None
                and vr.code is None
                and CODE_RE.match(code := _clean_code(text))
                and code_span[0] <= box.cx <= code_span[1]
            ):
                vr.code = box if code == text else replace(box, text=code)
            elif (
                vr.note is None
                and NOTE_RE.match(text)
                and box.x1 <= first_value_x0 + 2
                and _is_note_position(box, code_span, first_value_x0)
            ):
                vr.note = box
            elif box.x1 <= first_value_x0 + 4:
                vr.label_boxes.append(box)
            elif col is not None and sum(ch.isdigit() for ch in text) * 2 >= len(text):
                vr.cells.setdefault(col, box)  # a number in a value column, but unreadable
        if (
            vr.cells
            and not vr.label_boxes
            and vr.code is None
            and len(vr.cells) == 1
            and not any(is_strong_amount(b.text, style) for b in vr.cells.values())
        ):
            continue  # a lone small number with no label: the page number in the footer
        visual.append(vr)

    table_rows: list[StatementRow] = []
    for anchor, members in _build_items(visual, has_codes=code_span is not None, page=page):
        cells: list[Cell | None] = [None] * len(columns)
        for vr in members:
            for col, box in vr.cells.items():
                if cells[col] is None:
                    cells[col] = Cell(box.text, parse_table_amount(box.text, style))
        ordered = sorted(members, key=lambda v: v.row.cy)
        note = next((vr.note.text for vr in members if vr.note is not None), None)
        all_boxes = [b for vr in members for b in vr.row.boxes]
        first_label = next((vr.label_boxes for vr in ordered if vr.label_boxes), [])
        table_rows.append(
            StatementRow(
                page_number=page.page_number,
                code=anchor.code.text.strip() if anchor.code else None,
                label_lines=[vr.label for vr in ordered if vr.label],
                note=note,
                cells=cells,
                y=anchor.row.cy,
                bbox=(
                    min(b.x0 for b in all_boxes),
                    min(b.y0 for b in all_boxes),
                    max(b.x1 for b in all_boxes),
                    max(b.y1 for b in all_boxes),
                ),
                indent=min((b.x0 for b in first_label), default=0.0),
            )
        )
    return PageTable(
        page_number=page.page_number,
        statement_type=statement_type,
        title=title.row.text,
        continued=title.continued,
        scope=title.scope,
        unit=unit,
        form_code=form,
        header_lines=header_lines,
        columns=columns,
        rows=table_rows,
        has_code_column=code_span is not None,
        warnings=warnings,
        page_label=page.label,
        row_ref=page.row_ref,
    )


def _is_note_position(
    box: TextBox, code_span: tuple[float, float] | None, first_value_x0: float
) -> bool:
    """Notes sit just left of the first value column (right of codes when codes come first)."""
    if code_span is not None:
        return box.x0 > code_span[1]
    return first_value_x0 - box.x1 < 60


def _build_items(
    visual: list[_VisualRow], *, has_codes: bool, page: PageText
) -> list[tuple[_VisualRow, list[_VisualRow]]]:
    """Group visual rows into items.

    * With a code column every coded row is an item. A value row without a code fills the
      preceding item if that item has no values yet (label wrapped, numbers on the last line).
      Label-only lines join the item above (a wrapped label continues downward).
    * Without codes every row with values is an item; the label-only lines right above it
      (chained at line spacing) are its wrapped label.
    * Section headings (upper case), group intros ending with ':' and far-away lines are not
      attached to any item.
    """
    spacing = _row_spacing(visual) or median_height(list(page.boxes)) * 1.6
    anchors: list[_VisualRow] = []
    members: dict[int, list[_VisualRow]] = {}
    pending: list[_VisualRow] = []  # label-only lines waiting for the next anchor (no codes)
    for vr in visual:
        is_anchor = vr.code is not None if has_codes else bool(vr.cells)
        if is_anchor:
            anchors.append(vr)
            members[id(vr)] = [vr]
            if not has_codes:
                chain: list[_VisualRow] = []
                cursor = vr.row.cy
                for line in reversed(pending):
                    if cursor - line.row.cy > 1.3 * spacing:
                        break
                    chain.insert(0, line)
                    cursor = line.row.cy
                members[id(vr)][:0] = chain
                pending = []
            continue
        if has_codes:
            if vr.cells and anchors:
                prev = anchors[-1]
                if (
                    not any(m.cells for m in members[id(prev)])
                    and vr.row.cy - prev.row.cy <= 2.5 * spacing
                ):
                    members[id(prev)].append(vr)
            continue
        if not vr.label or _is_heading(vr.label) or vr.label.rstrip().endswith(":"):
            pending = []
        elif (
            vr.label[:1].islower()
            and not pending
            and anchors
            and vr.row.cy - anchors[-1].row.cy <= 1.3 * spacing
        ):
            # A line starting in lower case continues the item above (numbers on its first
            # line, e.g. "...tại thời điểm" / "đầu năm"); otherwise it opens the item below.
            members[id(anchors[-1])].append(vr)
        else:
            pending.append(vr)
    if has_codes:
        for vr in visual:
            if vr.code is not None or vr.cells or not vr.label or not anchors:
                continue
            heading = _is_heading(vr.label)
            intro = vr.label.rstrip().endswith(":")
            above = [a for a in anchors if a.row.cy <= vr.row.cy]
            below = [a for a in anchors if a.row.cy > vr.row.cy]
            if (
                above
                and not intro
                and vr.row.cy - above[-1].row.cy <= 1.25 * spacing
                and (not heading or _is_heading(above[-1].label))
            ):
                members[id(above[-1])].append(vr)
            elif below and below[0].row.cy - vr.row.cy <= 0.9 * spacing and not heading:
                members[id(below[0])].append(vr)
    return [(a, members[id(a)]) for a in anchors]


def _row_spacing(visual: list[_VisualRow]) -> float | None:
    ys = [vr.row.cy for vr in visual if vr.cells or vr.code is not None]
    gaps = [b - a for a, b in itertools.pairwise(ys) if b > a]
    return statistics.median(gaps) if gaps else None
