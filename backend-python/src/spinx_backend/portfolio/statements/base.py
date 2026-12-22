"""Shared pieces of the statement readers (docs/portfolio.md §5, P2).

A reader turns one file into :class:`ParsedRow` objects: a candidate transaction, or a line it
deliberately skips, or a line it cannot read safely. Whether a candidate is already in the ledger
is decided later, against the ledger (:mod:`spinx_backend.services.portfolio_import`).

Nothing from the file other than the transactions is kept: statements carry the account number
and the holder's name, which never leave the reader.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import re
import unicodedata
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from spinx_contracts.portfolio import (
    MAX_IMPORT_ROWS,
    ImportRowStatus,
    StatementParser,
    TransactionInput,
)

MAX_STATEMENT_BYTES = 10 * 1024 * 1024
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024
STATEMENT_SUFFIXES = (".xlsx", ".csv")


class StatementReadError(Exception):
    """A file that cannot be imported; the message is user-facing (Vietnamese)."""


@dataclass(frozen=True)
class ParsedRow:
    row_no: int
    status: ImportRowStatus  # NEW for a candidate; SKIPPED or ERROR otherwise
    transaction: TransactionInput | None = None
    dedup_key: str | None = None  # None: duplicates are found by content (spinxstock CSV)
    order_key: str = ""  # sorts rows of one day in the order they happened
    source_text: str | None = None
    message: str | None = None


@dataclass
class ParsedStatement:
    parser: StatementParser
    rows: list[ParsedRow]
    warnings: list[str] = field(default_factory=list)
    period_start: dt.date | None = None
    period_end: dt.date | None = None


def check_statement_path(path: Path) -> None:
    if not path.is_absolute():
        raise StatementReadError("Cần đường dẫn tuyệt đối tới file.")
    if path.suffix.lower() == ".xls":
        raise StatementReadError(
            "File Excel đời cũ (.xls) chưa đọc được; hãy mở bằng Excel và lưu lại thành .xlsx."
        )
    if path.suffix.lower() not in STATEMENT_SUFFIXES:
        raise StatementReadError(
            f"Định dạng {path.suffix or '(không có đuôi)'} chưa hỗ trợ; dùng Excel .xlsx hoặc .csv."
        )
    if not path.is_file():
        raise StatementReadError(f"Không tìm thấy file: {path.name}")
    if path.stat().st_size > MAX_STATEMENT_BYTES:
        raise StatementReadError("File sao kê lớn hơn 10 MB.")


def read_bytes(path: Path) -> bytes:
    """The file's bytes, read once: the hash and the rows come from the same read."""
    check_statement_path(path)
    data = path.read_bytes()
    if len(data) > MAX_STATEMENT_BYTES:
        raise StatementReadError("File sao kê lớn hơn 10 MB.")
    return data


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sheet_rows(data: bytes) -> list[list[tuple[Any, ...]]]:
    """The cell values of every visible sheet of an .xlsx file.

    Refuses what is not an Excel workbook (a broker may answer an export with a JSON error saved
    under an .xlsx name) and archives that would unpack to an unreasonable size.
    """
    buffer = io.BytesIO(data)
    if not zipfile.is_zipfile(buffer):
        raise StatementReadError(
            "File không phải Excel .xlsx hợp lệ. Nếu vừa tải từ CTCK, hãy mở thử bằng Excel: "
            "có thể CTCK đã trả về thông báo lỗi (ví dụ khoảng ngày quá dài) thay cho báo cáo."
        )
    with zipfile.ZipFile(buffer) as archive:
        if sum(info.file_size for info in archive.infolist()) > MAX_UNZIPPED_BYTES:
            raise StatementReadError("File Excel giải nén quá lớn.")
    from openpyxl import load_workbook

    buffer.seek(0)
    try:
        workbook = load_workbook(buffer, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many types for corrupt or encrypted files
        raise StatementReadError(f"Không mở được file Excel ({type(exc).__name__}).") from exc
    try:
        sheets = []
        for ws in workbook.worksheets:
            if ws.sheet_state != "visible":
                continue
            rows: list[tuple[Any, ...]] = []
            for row in ws.iter_rows(values_only=True):
                rows.append(tuple(row))
                if len(rows) > MAX_IMPORT_ROWS + 100:
                    raise StatementReadError(
                        f"File có hơn {MAX_IMPORT_ROWS:,} dòng; hãy xuất từng khoảng ngày ngắn hơn."
                    )
            sheets.append(rows)
        return sheets
    finally:
        workbook.close()


# --------------------------------------------------------------------------------------------
# Cell values
# --------------------------------------------------------------------------------------------

_SPACES = re.compile(r"\s+")


def text(value: Any) -> str:
    """A cell as one line of NFC text, without surrounding or repeated spaces."""
    if value is None:
        return ""
    return _SPACES.sub(" ", unicodedata.normalize("NFC", str(value))).strip()


def label(value: Any) -> str:
    """A header cell, for matching column names."""
    return text(value).casefold()


def blank(row: Sequence[Any]) -> bool:
    return all(v is None or text(v) == "" for v in row)


_PLAIN_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def number(value: Any) -> Decimal | None:
    """A numeric cell as an exact Decimal; text must be a plain number (no thousands marks)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float | Decimal):
        return Decimal(str(value))
    raw = text(value)
    if raw == "":
        return None
    if not _PLAIN_NUMBER.match(raw):
        msg = f"Số không hợp lệ: “{raw}” (dùng dạng 1234567.5, không dấu phân cách nghìn)."
        raise ValueError(msg)
    try:
        return Decimal(raw)
    except InvalidOperation as exc:  # pragma: no cover - the pattern already guards this
        raise ValueError(f"Số không hợp lệ: “{raw}”.") from exc


def tidy(value: Decimal) -> Decimal:
    """Drop a float's trailing ``.0`` without switching to exponent notation."""
    if value == value.to_integral_value():
        return value.quantize(Decimal(1))
    return value.normalize()


def whole(value: Decimal | None, what: str) -> int:
    if value is None or value != value.to_integral_value():
        raise ValueError(f"{what.capitalize()} phải là số nguyên.")
    return int(value)


_DMY = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def day(value: Any) -> dt.date:
    """A date cell: an Excel date, ``dd/mm/yyyy`` or ``yyyy-mm-dd``."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    raw = text(value)
    try:
        if m := _DMY.match(raw):
            return dt.date(int(m[3]), int(m[2]), int(m[1]))
        if m := _ISO.match(raw):
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError as exc:
        raise ValueError(f"Ngày không hợp lệ: “{raw}”.") from exc
    raise ValueError(f"Ngày không hợp lệ: “{raw}” (dùng dd/mm/yyyy hoặc yyyy-mm-dd).")


def digest(prefix: str, *parts: object) -> str:
    """A stable key for a statement line, made only of what the line says about the trade."""
    joined = "|".join("" if p is None else str(p) for p in parts)
    return f"{prefix}:{hashlib.sha256(joined.encode()).hexdigest()[:32]}"


def vnd(value: Decimal) -> str:
    """Whole dong with Vietnamese thousands dots, for messages."""
    return f"{int(value.to_integral_value()):,}".replace(",", ".")


def validation_message(exc: ValidationError, data: dict[str, Any]) -> str:
    first = exc.errors()[0]
    loc = first.get("loc") or ()
    if first.get("type") == "value_error":
        return str(first.get("msg", "")).removeprefix("Value error, ")
    if loc and loc[0] == "ticker":
        return f"Mã chứng khoán “{data.get('ticker')}” không hợp lệ."
    field_name = ".".join(str(part) for part in loc) or "dòng"
    return f"Giá trị {field_name} không hợp lệ ({first.get('msg', '')})."


def build(
    row_no: int, data: dict[str, Any], *, message: str | None = None, **extra: Any
) -> ParsedRow:
    """A NEW row when ``data`` makes a valid transaction, else an ERROR row saying why."""
    try:
        tx = TransactionInput.model_validate(data)
    except ValidationError as exc:
        return ParsedRow(
            row_no, ImportRowStatus.ERROR, message=validation_message(exc, data), **extra
        )
    return ParsedRow(row_no, ImportRowStatus.NEW, transaction=tx, message=message, **extra)


def find_header(rows: Sequence[Sequence[Any]], first: str = "stt", limit: int = 60) -> int | None:
    """Index of the header row: the first row whose first filled cell is ``first``."""
    for index, row in enumerate(rows[:limit]):
        cells = [label(v) for v in row if text(v)]
        if cells and cells[0] == first:
            return index
    return None


def column_map(top: Sequence[Any], sub: Sequence[Any]) -> dict[str, int]:
    """Column names of a header that may span two rows (a group title above its columns)."""
    names: dict[str, int] = {}
    width = max(len(top), len(sub))
    for col in range(width):
        lower = label(sub[col]) if col < len(sub) else ""
        upper = label(top[col]) if col < len(top) else ""
        name = lower or upper
        if name and name not in names:
            names[name] = col
    return names
