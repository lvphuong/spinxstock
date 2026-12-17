"""Build synthetic statement pages (positioned text boxes) for parser tests.

Geometry mimics an A4 Vietnamese financial statement: labels on the left, "Mã số" and
"Thuyết minh" columns, then two right-aligned value columns.
"""

from __future__ import annotations

from spinx_backend.contracts.documents import PageQuality
from spinx_backend.documents.layout import PageText, TextBox, TextSource

WIDTH = 595.0
HEIGHT = 842.0
CHAR_W = 3.4  # label glyph width
DIGIT_W = 4.6  # amount glyph width
VALUE_RIGHT = (450.0, 550.0)
CODE_X = (290.0, 305.0)
NOTE_X = (322.0, 338.0)
ROW_STEP = 14.0

Row = tuple[str | None, str, str | None, str | None, str | None]  # code, label, note, v0, v1


def box(x0: float, x1: float, y: float, text: str, h: float = 8.0) -> TextBox:
    return TextBox(x0, y - h / 2, x1, y + h / 2, text)


def text_box(x0: float, y: float, text: str) -> TextBox:
    return box(x0, x0 + CHAR_W * len(text), y, text)


def amount_box(text: str, right: float, y: float) -> TextBox:
    return box(right - DIGIT_W * len(text), right, y, text)


def make_page(number: int, boxes: list[TextBox]) -> PageText:
    return PageText(number, WIDTH, HEIGHT, tuple(boxes), TextSource.TEXT_LAYER, PageQuality.TEXT_OK)


def statement_page(
    number: int,
    *,
    title: str,
    subtitle: str,
    headers: tuple[str, str],
    rows: list[Row],
    form_lines: tuple[str, ...] = (
        "Mẫu số B 01 - DN/HN",
        "(Ban hành theo Thông tư số 200/2014/TT-BTC ngày 22/12/2014 của Bộ Tài chính)",
    ),
    unit_line: str = "Đơn vị: VND",
    with_codes: bool = True,
    extra_header: tuple[str, ...] = (),
) -> PageText:
    boxes: list[TextBox] = [text_box(40, 30, "CÔNG TY CỔ PHẦN ABC")]
    for i, line in enumerate(form_lines):
        boxes.append(box(WIDTH - 40 - 2.6 * len(line), WIDTH - 40, 30 + 11 * i, line))
    boxes.append(box(170, 170 + 4.4 * len(title), 80, title))
    boxes.append(box(200, 200 + 3.2 * len(subtitle), 94, subtitle))
    y = 125.0
    if with_codes:
        boxes += [box(*CODE_X, y, "Mã số"), box(318, 348, y, "Thuyết minh")]
    else:
        boxes.append(box(318, 348, y, "Thuyết minh"))
    for header, right in zip(headers, VALUE_RIGHT, strict=True):
        if header:
            boxes.append(amount_box(header, right - 8, y))
    for i, extra in enumerate(extra_header):
        boxes.append(box(330, 330 + 3.0 * len(extra), y + 12 * (i + 1), extra))
    boxes.append(box(VALUE_RIGHT[1] - 40, VALUE_RIGHT[1], 108, unit_line))
    y = 165.0 + 12 * len(extra_header)
    for code, label, note, v0, v1 in rows:
        top = code is None or code.endswith("0")
        boxes.append(text_box(60 if top else 72, y, label))
        if code is not None:
            boxes.append(box(*CODE_X, y, code))
        if note is not None:
            boxes.append(box(*NOTE_X, y, note))
        for value, right in zip((v0, v1), VALUE_RIGHT, strict=True):
            if value is not None:
                boxes.append(amount_box(value, right, y))
        y += ROW_STEP
    return make_page(number, boxes)


def text_page(number: int, lines: list[str]) -> PageText:
    return make_page(number, [text_box(60, 60 + 16 * i, line) for i, line in enumerate(lines)])
