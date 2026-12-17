"""Excel workbooks go through the same extraction pipeline as PDF pages."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook
from openpyxl.styles import Alignment

from spinx_backend.contracts.common import DocumentSource, VerificationStatus
from spinx_backend.contracts.financials import AuditStatus, FinancialFact
from spinx_backend.documents.excel import (
    EXCEL_MIME,
    ExcelError,
    format_number,
    read_excel_pages,
)
from spinx_backend.documents.ingest import ingest_pages
from spinx_backend.documents.layout import TextSource
from tests.pagebuilder import Row
from tests.synthetic_report import BALANCE_SHEET, CASH_FLOW, FRONT_PAGE, INCOME_STATEMENT


def _number(text: str | None) -> int | str | None:
    """'(1.234)' -> -1234; '-' stays a dash like a printed nil value."""
    if text is None or text == "-":
        return text
    negative = text.startswith("(")
    value = int(text.strip("()").replace(".", ""))
    return -value if negative else value


def _statement(
    ws: object,
    start: int,
    title: str,
    subtitle: str,
    headers: tuple[str, str],
    rows: list[Row],
    form: str,
) -> int:
    put = ws.cell  # type: ignore[attr-defined]
    put(start, 1, "CÔNG TY CỔ PHẦN ABC")
    put(start, 6, form)
    put(start + 2, 1, title).alignment = Alignment(horizontal="center")
    ws.merge_cells(start_row=start + 2, start_column=1, end_row=start + 2, end_column=6)  # type: ignore[attr-defined]
    put(start + 3, 1, subtitle).alignment = Alignment(horizontal="center")
    ws.merge_cells(start_row=start + 3, start_column=1, end_row=start + 3, end_column=6)  # type: ignore[attr-defined]
    put(start + 4, 6, "Đơn vị: VND")
    for col, text in enumerate(("CHỈ TIÊU", "Mã số", "Thuyết minh", headers[0], headers[1]), 1):
        put(start + 5, 1 if col == 1 else col + 1, text)
    r = start + 6
    for code, label, note, v0, v1 in rows:
        put(r, 1, label)
        put(r, 3, code)
        put(r, 4, note)
        put(r, 5, _number(v0))
        put(r, 6, _number(v1))
        r += 1
    return r + 2


def _workbook(path: Path, *, one_sheet: bool) -> Path:
    wb = Workbook()
    cover = wb.active
    assert cover is not None
    cover.title = "Bia"
    for i, line in enumerate(FRONT_PAGE, 1):
        cover.cell(i, 1, line)
    specs = [
        ("BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT", "Tại ngày 31 tháng 12 năm 2025",
         ("31/12/2025", "31/12/2024"), BALANCE_SHEET, "Mẫu số B 01 - DN/HN"),
        ("BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH HỢP NHẤT",
         "Cho năm tài chính kết thúc ngày 31 tháng 12 năm 2025",
         ("Năm 2025", "Năm 2024"), INCOME_STATEMENT, "Mẫu số B 02 - DN/HN"),
        ("BÁO CÁO LƯU CHUYỂN TIỀN TỆ HỢP NHẤT", "(Theo phương pháp gián tiếp)",
         ("Năm 2025", "Năm 2024"), CASH_FLOW, "Mẫu số B 03 - DN/HN"),
    ]  # fmt: skip
    ws = wb.create_sheet("BCTC") if one_sheet else None
    row = 1
    for i, spec in enumerate(specs):
        if not one_sheet:
            ws = wb.create_sheet(("CDKT", "KQKD", "LCTT")[i])
            row = 1
        sheet = ws
        assert sheet is not None
        sheet.column_dimensions["A"].width = 55
        for letter in "BCD":
            sheet.column_dimensions[letter].width = 7
        for letter in "EF":
            sheet.column_dimensions[letter].width = 20
        row = _statement(sheet, row, *spec)
    wb.save(path)
    return path


def _facts(path: Path) -> dict[tuple[str, str], FinancialFact]:
    pages = read_excel_pages(path)
    assert all(p.source is TextSource.EXCEL for p in pages)
    result = ingest_pages(
        pages,
        document_id="9f" * 32,
        file_name=path.name,
        size_bytes=path.stat().st_size,
        page_count=None,
        ticker="ABC",
        mime_type=EXCEL_MIME,
    )
    assert result.meta.audit_status is AuditStatus.AUDITED
    assert result.meta.period == "2025FY"
    return {
        (f.line_item.canonical_code, f.period): f
        for s in result.assembly.statements
        for f in s.facts
    }


@pytest.mark.parametrize("one_sheet", [False, True])
def test_workbook_statements_are_extracted_and_verified(tmp_path: Path, one_sheet: bool) -> None:
    facts = _facts(_workbook(tmp_path / "ABC_2025.xlsx", one_sheet=one_sheet))
    assert facts[("BS.TOTAL_ASSETS", "2025FY")].value == Decimal(1_500_000_000)
    assert facts[("BS.TOTAL_ASSETS", "2024FY")].value == Decimal(1_200_000_000)
    assert facts[("IS.NET_PROFIT", "2025FY")].value == Decimal(200_000_000)
    assert facts[("CF.CAPEX", "2025FY")].value == Decimal(-200_000_000)
    assert facts[("BS.TOTAL_ASSETS", "2025FY")].status is VerificationStatus.VERIFIED
    assert facts[("IS.NET_PROFIT", "2025FY")].status is VerificationStatus.VERIFIED
    source = facts[("BS.TOTAL_ASSETS", "2025FY")].sources[0]
    assert isinstance(source, DocumentSource)
    sheet = "BCTC" if one_sheet else "CDKT"
    assert source.printed_page is not None
    assert source.printed_page.startswith(f"Sheet '{sheet}', dòng ")
    statuses = {f.status for f in facts.values()}
    assert VerificationStatus.CONFLICT not in statuses


def test_citation_row_points_at_the_sheet_row(tmp_path: Path) -> None:
    facts = _facts(_workbook(tmp_path / "ABC_2025.xlsx", one_sheet=False))
    source = facts[("BS.TOTAL_ASSETS", "2025FY")].sources[0]
    assert isinstance(source, DocumentSource)
    # header block = 6 rows; total assets is the 13th line of the balance sheet
    index = next(i for i, r in enumerate(BALANCE_SHEET) if r[0] == "270")
    assert source.printed_page == f"Sheet 'CDKT', dòng {7 + index}"


def test_number_formatting() -> None:
    assert format_number(1234567) == "1.234.567"
    assert format_number(-1234567) == "(1.234.567)"
    assert format_number(0) == "0"
    assert format_number(1234.5) == "1.234,5"
    assert format_number(float("nan")) is None


def test_legacy_xls_is_refused_with_advice(tmp_path: Path) -> None:
    path = tmp_path / "old.xls"
    path.write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(ExcelError, match=r"\.xlsx"):
        read_excel_pages(path)
