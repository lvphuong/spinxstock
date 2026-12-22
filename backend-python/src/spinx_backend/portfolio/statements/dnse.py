"""DNSE (EntradeX) Excel exports: "Lịch sử lệnh" and "Giao dịch tiền".

Both sheets start with a block about the account (number, holder's name) that is never read,
then a two-row header whose first cell is "STT". Observed on exports of 2025–2026:

* Lịch sử lệnh: one row per order, newest first. What counts is the matched quantity, not the
  status: an order partly matched before it expired says "Hết hiệu lực" with "KL khớp" > 0.
  "Giá trị khớp" is sometimes 0 on matched orders, and there is no order number; "Thời gian đặt"
  (to the millisecond) identifies the order. Prices are in dong, the fee is "Phí trả Sở" +
  "Phí DNSE".
* Giao dịch tiền: one row per cash movement, oldest first, with the running balance. Payments for
  buys and their exchange fees repeat what the order history says, so they are skipped here;
  dividends, interest, custody fees and the tax on interest are imported.

The price unit is never guessed: a row confirms it when quantity × price matches the value column,
or, when that is empty, the fee column at the row's fee rate.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from spinx_backend.portfolio.statements.base import (
    ParsedRow,
    ParsedStatement,
    blank,
    build,
    column_map,
    day,
    digest,
    find_header,
    label,
    number,
    text,
    tidy,
    vnd,
    whole,
)
from spinx_contracts.portfolio import ImportRowStatus, StatementParser, TransactionKind

ZERO = Decimal(0)
TOLERANCE = Decimal(1)  # dong: exchange fees are rounded to the dong

_ORDER_COLUMNS = {
    "placed": "thời gian đặt",
    "date": "ngày giao dịch",
    "side": "lệnh",
    "ticker": "mã",
    "ordered": "kl đặt",
    "quantity": "kl khớp",
    "price": "giá khớp",
    "value": "giá trị khớp",
    "fee_rate": "tỷ lệ phí",
    "fee_exchange": "phí trả sở",
    "fee_broker": "phí dnse",
    "tax": "thuế",
}
_ORDER_REQUIRED = ("date", "side", "ticker", "quantity", "price", "fee_exchange", "fee_broker")

_CASH_COLUMNS = {
    "date": "ngày gd",
    "increase": "tăng",
    "decrease": "giảm",
    "balance": "số dư",
    "description": "mô tả",
}
_CASH_REQUIRED = ("date", "increase", "decrease", "description")


def _columns(
    rows: Sequence[Sequence[Any]], wanted: dict[str, str], required: Sequence[str]
) -> tuple[int, dict[str, int]] | None:
    header = find_header(rows)
    if header is None or header + 1 >= len(rows):
        return None
    names = column_map(rows[header], rows[header + 1])
    found = {key: names[name] for key, name in wanted.items() if name in names}
    if any(key not in found for key in required):
        return None
    return header, found


def detect(rows: Sequence[Sequence[Any]]) -> StatementParser | None:
    if _columns(rows, _ORDER_COLUMNS, _ORDER_REQUIRED) is not None:
        return StatementParser.DNSE_ORDERS
    if _columns(rows, _CASH_COLUMNS, _CASH_REQUIRED) is not None:
        return StatementParser.DNSE_CASH
    return None


def _cell(row: Sequence[Any], cols: dict[str, int], key: str) -> Any:
    col = cols.get(key)
    return row[col] if col is not None and col < len(row) else None


def _data_rows(rows: Sequence[Sequence[Any]], header: int) -> list[tuple[int, Sequence[Any]]]:
    """(Excel row number, row) of the numbered lines below a two-row header."""
    out = []
    for index in range(header + 2, len(rows)):
        row = rows[index]
        if blank(row):
            continue
        first = row[0] if row else None
        if isinstance(first, int | float) and not isinstance(first, bool):
            out.append((index + 1, row))
    return out


# --------------------------------------------------------------------------------------------
# Lịch sử lệnh
# --------------------------------------------------------------------------------------------


def _price_units(
    quantity: Decimal, price: Decimal, value: Decimal, fee: Decimal, rate: Decimal | None
) -> set[int] | None:
    """The units (1 = dong, 1000 = thousand dong) consistent with the row; None if the row
    has nothing to check against."""
    if value > 0:
        return {s for s in (1, 1000) if abs(value - quantity * price * s) <= TOLERANCE}
    if fee > 0 and rate:
        return {s for s in (1, 1000) if abs(fee - quantity * price * s * rate) <= TOLERANCE}
    return None


def parse_orders(rows: Sequence[Sequence[Any]]) -> ParsedStatement:
    found = _columns(rows, _ORDER_COLUMNS, _ORDER_REQUIRED)
    assert found is not None
    header, cols = found
    statement = ParsedStatement(StatementParser.DNSE_ORDERS, rows=[])

    filled: list[dict[str, Any]] = []
    unfilled = 0
    dates: list[dt.date] = []
    for row_no, row in _data_rows(rows, header):
        side_text = text(_cell(row, cols, "side"))
        ticker = text(_cell(row, cols, "ticker")).upper()
        source = f"{side_text} {ticker}".strip()
        try:
            trade_date = day(_cell(row, cols, "date"))
            dates.append(trade_date)
            quantity = number(_cell(row, cols, "quantity")) or ZERO
            if quantity == 0:
                unfilled += 1
                continue
            item = {
                "row_no": row_no,
                "date": trade_date,
                "placed": _cell(row, cols, "placed"),
                "side": label(side_text),
                "ticker": ticker,
                "quantity": whole(quantity, "khối lượng khớp"),
                "ordered": number(_cell(row, cols, "ordered")),
                "price": number(_cell(row, cols, "price")) or ZERO,
                "value": number(_cell(row, cols, "value")) or ZERO,
                "fee": (number(_cell(row, cols, "fee_exchange")) or ZERO)
                + (number(_cell(row, cols, "fee_broker")) or ZERO),
                "rate": number(_cell(row, cols, "fee_rate")),
                "tax": number(_cell(row, cols, "tax")) or ZERO,
                "source": f"{source} {vnd(quantity)} cp",
            }
        except ValueError as exc:
            statement.rows.append(
                ParsedRow(row_no, ImportRowStatus.ERROR, source_text=source, message=str(exc))
            )
            continue
        filled.append(item)

    # One price unit for the whole export, confirmed by the rows that can be checked.
    for item in filled:
        item["units"] = _price_units(
            Decimal(item["quantity"]), item["price"], item["value"], item["fee"], item["rate"]
        )
    confirmed = Counter(
        next(iter(item["units"]))
        for item in filled
        if item["units"] is not None and len(item["units"]) == 1
    )
    unit = confirmed.most_common(1)[0][0] if confirmed else None

    partial = 0
    for item in filled:
        row_no, source = item["row_no"], item["source"]
        checked = item["units"]
        if unit is None:
            statement.rows.append(
                ParsedRow(
                    row_no,
                    ImportRowStatus.ERROR,
                    source_text=source,
                    message=(
                        "Không xác định được đơn vị giá (đồng hay nghìn đồng): sao kê không có "
                        "giá trị khớp hay phí để đối chiếu."
                    ),
                )
            )
            continue
        if checked is not None and unit not in checked:
            statement.rows.append(
                ParsedRow(
                    row_no,
                    ImportRowStatus.ERROR,
                    source_text=source,
                    message="KL khớp × giá khớp không khớp với giá trị khớp hoặc phí trên sao kê.",
                )
            )
            continue
        kind = {"mua": TransactionKind.BUY, "bán": TransactionKind.SELL}.get(item["side"])
        if kind is None:
            statement.rows.append(
                ParsedRow(
                    row_no,
                    ImportRowStatus.ERROR,
                    source_text=source,
                    message=f"Không rõ lệnh mua hay bán (“{item['side']}”).",
                )
            )
            continue
        price = tidy(item["price"] * unit)
        fee, tax = item["fee"], item["tax"]
        notes = []
        if kind is TransactionKind.BUY and tax > 0:
            fee += tax
            tax = ZERO
            notes.append(f"phí gồm thuế {vnd(item['tax'])} đ")
        ordered = item["ordered"]
        if ordered is not None and ordered > item["quantity"]:
            partial += 1
            notes.append(f"khớp một phần {vnd(Decimal(item['quantity']))}/{vnd(ordered)} cp")
        placed = item["placed"]
        placed_key = placed.isoformat() if isinstance(placed, dt.datetime) else text(placed)
        data: dict[str, Any] = {
            "kind": kind,
            "trade_date": item["date"],
            "ticker": item["ticker"],
            "quantity": item["quantity"],
            "price": price,
            "fee": tidy(fee) if fee else None,
            "note": ("DNSE: " + "; ".join(notes) + ".") if notes else None,
        }
        if kind is TransactionKind.SELL:
            data["tax"] = tidy(tax) if tax else None
        statement.rows.append(
            build(
                row_no,
                data,
                dedup_key=digest(
                    "dnse-order",
                    placed_key or f"row{row_no}",
                    item["date"].isoformat(),
                    kind.value,
                    item["ticker"],
                    item["quantity"],
                    price,
                ),
                order_key=placed_key or f"{row_no:08d}",
                source_text=source,
            )
        )

    statement.rows.sort(key=lambda r: r.row_no)
    if dates:
        statement.period_start, statement.period_end = min(dates), max(dates)
    if unfilled:
        statement.warnings.append(
            f"Bỏ qua {unfilled} lệnh không khớp (hết hiệu lực hoặc đã huỷ, KL khớp = 0)."
        )
    if partial:
        statement.warnings.append(
            f"{partial} lệnh khớp một phần được nhập theo khối lượng đã khớp."
        )
    statement.warnings.append(
        "Lịch sử lệnh không có cổ tức, sự kiện quyền hay nộp/rút tiền: nhập thêm sao kê "
        "Giao dịch tiền, và nhập tay cổ tức bằng cổ phiếu hoặc quyền mua."
    )
    return statement


# --------------------------------------------------------------------------------------------
# Giao dịch tiền
# --------------------------------------------------------------------------------------------

_TICKER = r"(?P<ticker>[A-Za-z0-9]{3,10})"
_DATE = r"\d{1,2}/\d{1,2}/\d{4}"

_DIVIDEND = re.compile(
    rf"^cổ tức bằng tiền(?P<net> sau thuế(?: tncn)?)? {_TICKER} (?P<rate>[\d.,]+) ?đ/cp"
    rf"(?: ngày đkcc (?P<record>{_DATE}))?",
    re.IGNORECASE,
)
_TRADE_PAYMENT = re.compile(r"^trả tiền mua \S+ [A-Za-z0-9]{3,10}\b", re.IGNORECASE)
_TRADE_FEE = re.compile(r"^thu phí trả sở (?:mua|bán) ", re.IGNORECASE)
_INTEREST = re.compile(r"^(?:lãi tiền gửi|lãi tài khoản không ngủ)\b", re.IGNORECASE)
_INTEREST_TAX = re.compile(r"^thu thuế tncn từ lãi\b", re.IGNORECASE)
_CUSTODY_FEE = re.compile(r"^phí lưu ký\b", re.IGNORECASE)

_SKIP_TRADE = "Tiền của lệnh mua/bán: nhập từ file Lịch sử lệnh, không nhập lại từ sao kê tiền."
_SKIP_UNKNOWN = (
    "Chưa nhận diện được loại giao dịch này; nếu cần, hãy nhập tay (ví dụ Nộp tiền, Rút tiền)."
)


def _cash_row(
    row_no: int, when: dt.date, increase: Decimal, decrease: Decimal, description: str
) -> ParsedRow | dict[str, Any]:
    """A skipped/error row, or the fields of the transaction the line records."""

    def skipped(message: str) -> ParsedRow:
        return ParsedRow(row_no, ImportRowStatus.SKIPPED, source_text=description, message=message)

    def wrong_way() -> ParsedRow:
        return ParsedRow(
            row_no,
            ImportRowStatus.ERROR,
            source_text=description,
            message="Chiều tiền (tăng/giảm) không khớp với diễn giải.",
        )

    if _TRADE_PAYMENT.match(description) or _TRADE_FEE.match(description):
        return skipped(_SKIP_TRADE)
    if m := _DIVIDEND.match(description):
        if increase <= 0:
            return wrong_way()
        detail = f"{m['rate']} đ/cp"
        if m["record"]:
            detail += f", ĐKCC {m['record']}"
        after_tax = " sau thuế TNCN" if m["net"] else ""
        return {
            "kind": TransactionKind.DIVIDEND_CASH,
            "trade_date": when,
            "ticker": m["ticker"].upper(),
            "amount": increase,
            "note": f"DNSE: cổ tức {detail}; số tiền thực nhận{after_tax}.",
        }
    if _INTEREST.match(description):
        if increase <= 0:
            return wrong_way()
        return {
            "kind": TransactionKind.INTEREST,
            "trade_date": when,
            "amount": increase,
            "note": f"DNSE: {description}",
        }
    if _INTEREST_TAX.match(description) or _CUSTODY_FEE.match(description):
        if decrease <= 0:
            return wrong_way()
        return {
            "kind": TransactionKind.FEE,
            "trade_date": when,
            "amount": decrease,
            "note": f"DNSE: {description}",
        }
    return skipped(_SKIP_UNKNOWN)


def parse_cash(rows: Sequence[Sequence[Any]]) -> ParsedStatement:
    found = _columns(rows, _CASH_COLUMNS, _CASH_REQUIRED)
    assert found is not None
    header, cols = found
    statement = ParsedStatement(StatementParser.DNSE_CASH, rows=[])

    opening: Decimal | None = None
    for index in range(header + 2, min(header + 6, len(rows))):
        if label(_cell(rows[index], cols, "description")) == "dư đầu kỳ":
            opening = number(_cell(rows[index], cols, "balance"))
            break

    dates: list[dt.date] = []
    trade_lines = 0
    for row_no, row in _data_rows(rows, header):
        description = text(_cell(row, cols, "description"))
        try:
            when = day(_cell(row, cols, "date"))
            increase = abs(number(_cell(row, cols, "increase")) or ZERO)
            decrease = abs(number(_cell(row, cols, "decrease")) or ZERO)
            balance = number(_cell(row, cols, "balance"))
        except ValueError as exc:
            statement.rows.append(
                ParsedRow(row_no, ImportRowStatus.ERROR, source_text=description, message=str(exc))
            )
            continue
        dates.append(when)
        if increase and decrease:
            statement.rows.append(
                ParsedRow(
                    row_no,
                    ImportRowStatus.ERROR,
                    source_text=description,
                    message="Dòng có cả phát sinh tăng và giảm.",
                )
            )
            continue
        if not increase and not decrease:
            statement.rows.append(
                ParsedRow(
                    row_no,
                    ImportRowStatus.SKIPPED,
                    source_text=description,
                    message="Dòng không phát sinh tiền.",
                )
            )
            continue
        outcome = _cash_row(row_no, when, increase, decrease, description)
        if isinstance(outcome, ParsedRow):
            if outcome.message == _SKIP_TRADE:
                trade_lines += 1
            statement.rows.append(outcome)
            continue
        outcome = {k: (tidy(v) if isinstance(v, Decimal) else v) for k, v in outcome.items()}
        statement.rows.append(
            build(
                row_no,
                outcome,
                dedup_key=digest(
                    "dnse-cash",
                    when.isoformat(),
                    tidy(increase),
                    tidy(decrease),
                    tidy(balance) if balance is not None else "",
                    description,
                ),
                order_key=f"{row_no:08d}",
                source_text=description,
            )
        )

    if dates:
        statement.period_start, statement.period_end = min(dates), max(dates)
    if trade_lines:
        statement.warnings.append(
            f"Bỏ qua {trade_lines} dòng tiền của lệnh mua/bán và phí lệnh: các lệnh này nhập từ "
            "file Lịch sử lệnh."
        )
    if opening is not None and opening > 0 and statement.period_start is not None:
        statement.warnings.append(
            f"Số dư tiền đầu kỳ trên sao kê: {vnd(opening)} đ. Nếu danh mục theo dõi tiền mặt mà "
            "sổ chưa có khoản này, hãy thêm một giao dịch Nộp tiền trước ngày "
            f"{statement.period_start.strftime('%d/%m/%Y')}."
        )
    statement.warnings.append(
        "Cổ tức tiền được nhập theo số thực nhận (sau thuế TNCN) và tính vào ngày nhận tiền; "
        "sao kê không ghi ngày GDKHQ."
    )
    return statement
