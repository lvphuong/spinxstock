"""The spinxstock CSV: a backup of a ledger that can be imported again (docs/portfolio.md §5).

One transaction per line, oldest first, UTF-8 with a byte-order mark so that Excel shows the
Vietnamese notes correctly. Columns are named in the first line; their order does not matter on
import, and ``kind`` accepts either the code (``buy``) or the Vietnamese label (``Mua``).

``ref`` carries the key of a line imported from a broker statement, so that importing the same
statement again after a restore finds it already there. Lines without one are compared by content.
"""

from __future__ import annotations

import csv
import io
import unicodedata
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from spinx_backend.portfolio.statements.base import (
    ParsedRow,
    ParsedStatement,
    StatementReadError,
    blank,
    build,
    day,
    digest,
    label,
    number,
    whole,
)
from spinx_contracts.portfolio import (
    MAX_IMPORT_ROWS,
    TRANSACTION_LABELS,
    ImportRowStatus,
    StatementParser,
    Transaction,
    TransactionInput,
    TransactionKind,
)

COLUMNS = (
    "kind",
    "trade_date",
    "ex_date",
    "settle_date",
    "ticker",
    "quantity",
    "price",
    "amount",
    "fee",
    "tax",
    "note",
    "ref",
)
_DATES = ("trade_date", "ex_date", "settle_date")
_MONEY = ("price", "amount", "fee", "tax")
_REF_PREFIXES = ("dnse-order:", "dnse-cash:")

# Cells starting with these are formulas to a spreadsheet: written with a leading quote.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")

_KINDS: dict[str, TransactionKind] = {
    **{kind.value: kind for kind in TransactionKind},
    **{name.casefold(): kind for kind, name in TRANSACTION_LABELS.items()},
}


def _protect(value: str) -> str:
    return "'" + value if value.startswith(_FORMULA_START) else value


def _unprotect(value: str) -> str:
    return value[1:] if value.startswith("'") and value[1:].startswith(_FORMULA_START) else value


def _plain(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


def write_csv(rows: Iterable[tuple[Transaction, str | None]]) -> bytes:
    """The ledger as CSV bytes; ``rows`` are (transaction, dedup key) in replay order."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for tx, key in rows:
        writer.writerow(
            [
                tx.kind.value,
                tx.trade_date.isoformat(),
                tx.ex_date.isoformat() if tx.ex_date else "",
                tx.settle_date.isoformat() if tx.settle_date else "",
                tx.ticker or "",
                "" if tx.quantity is None else str(tx.quantity),
                _plain(tx.price),
                _plain(tx.amount),
                _plain(tx.fee),
                _plain(tx.tax),
                _protect(tx.note or ""),
                key if key and key.startswith(_REF_PREFIXES) else "",
            ]
        )
    return out.getvalue().encode("utf-8-sig")


def content_key(tx: TransactionInput) -> str:
    """What a transaction says, for finding the same line again in a ledger."""
    fields = set(TransactionInput.model_fields)
    data = TransactionInput.model_validate(tx.model_dump(include=fields)).model_dump(mode="json")
    return digest("content", *(f"{k}={data[k]}" for k in sorted(data)))


def detect(data: bytes) -> bool:
    try:
        first = data.decode("utf-8-sig").splitlines()[0]
    except (UnicodeDecodeError, IndexError):
        return False
    names = {label(cell) for cell in next(csv.reader([first]), [])}
    return {"kind", "trade_date"} <= names


def _row(row_no: int, cells: dict[str, str]) -> ParsedRow:
    source = ",".join(v for v in cells.values() if v)[:500] or None
    try:
        kind = _KINDS.get(cells.get("kind", "").strip().casefold())
        if kind is None:
            raise ValueError(f"Loại giao dịch “{cells.get('kind', '')}” không hợp lệ.")
        data: dict[str, Any] = {"kind": kind}
        for name in _DATES:
            raw = cells.get(name, "").strip()
            data[name] = day(raw) if raw else None
        ticker = cells.get("ticker", "").strip().upper()
        data["ticker"] = ticker or None
        quantity = number(cells.get("quantity"))
        data["quantity"] = whole(quantity, "số lượng") if quantity is not None else None
        for name in _MONEY:
            data[name] = number(cells.get(name))
        note = _unprotect(unicodedata.normalize("NFC", cells.get("note", "")).strip())
        data["note"] = note or None
        ref = cells.get("ref", "").strip()
        if ref and not (
            ref.startswith(_REF_PREFIXES)
            and len(ref.split(":", 1)[1]) == 32
            and all(c in "0123456789abcdef" for c in ref.split(":", 1)[1])
        ):
            raise ValueError(f"Mã tham chiếu “{ref[:40]}” không hợp lệ.")
    except ValueError as exc:
        return ParsedRow(row_no, ImportRowStatus.ERROR, source_text=source, message=str(exc))
    return build(
        row_no,
        data,
        dedup_key=ref or None,
        order_key=f"{row_no:08d}",
        source_text=source,
    )


def parse_csv(data: bytes) -> ParsedStatement:
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise StatementReadError("File CSV phải mã hoá UTF-8.") from exc
    reader = csv.reader(io.StringIO(content, newline=""))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise StatementReadError("File CSV trống.") from exc
    names = [label(cell) for cell in header]
    unknown = [n for n in names if n and n not in COLUMNS]
    statement = ParsedStatement(StatementParser.SPINX_CSV, rows=[])
    if unknown:
        statement.warnings.append("Bỏ qua các cột không dùng: " + ", ".join(unknown[:10]) + ".")

    dates = []
    for line_no, raw in enumerate(reader, start=2):
        if len(statement.rows) >= MAX_IMPORT_ROWS:
            raise StatementReadError(f"File có hơn {MAX_IMPORT_ROWS:,} dòng.")
        if blank(raw):
            continue
        cells = {name: raw[i] for i, name in enumerate(names) if name in COLUMNS and i < len(raw)}
        row = _row(line_no, cells)
        statement.rows.append(row)
        if row.transaction is not None:
            dates.append(row.transaction.trade_date)
    if dates:
        statement.period_start, statement.period_end = min(dates), max(dates)
    return statement
