"""Readers for broker statements and the spinxstock CSV (docs/portfolio.md §5, P2)."""

from __future__ import annotations

from spinx_backend.portfolio.statements import dnse, template
from spinx_backend.portfolio.statements.base import (
    ParsedRow,
    ParsedStatement,
    StatementReadError,
    check_statement_path,
    read_bytes,
    sha256_hex,
    sheet_rows,
)
from spinx_contracts.portfolio import StatementParser

__all__ = [
    "ParsedRow",
    "ParsedStatement",
    "StatementReadError",
    "check_statement_path",
    "parse_statement",
    "read_bytes",
    "sha256_hex",
]


def parse_statement(data: bytes, suffix: str) -> ParsedStatement:
    """Recognise the file and read its rows. Raises :class:`StatementReadError`."""
    if suffix.lower() == ".csv":
        if not template.detect(data):
            raise StatementReadError(
                "Không nhận ra file CSV: dòng đầu phải có các cột kind, trade_date… như file "
                "spinxstock xuất ra."
            )
        return template.parse_csv(data)
    for rows in sheet_rows(data):
        parser = dnse.detect(rows)
        if parser is StatementParser.DNSE_ORDERS:
            return dnse.parse_orders(rows)
        if parser is StatementParser.DNSE_CASH:
            return dnse.parse_cash(rows)
    raise StatementReadError(
        "Không nhận ra file Excel. Hiện app đọc được báo cáo Lịch sử lệnh và Giao dịch tiền "
        "xuất từ DNSE EntradeX (định dạng .xlsx)."
    )
