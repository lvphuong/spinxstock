from __future__ import annotations

import datetime as dt

import pytest

from spinx_backend.contracts.documents import DocumentType
from spinx_backend.contracts.financials import (
    AccountingRegime,
    AuditStatus,
    ReportScope,
    StatementType,
)
from spinx_backend.documents.classify import (
    ReportPeriod,
    detect_audit_status,
    detect_document_type,
    detect_regime,
    detect_report_period,
    detect_scope,
    find_dates,
    match_title,
    period_id_for,
    point_period_id,
)
from spinx_backend.documents.layout import group_rows
from spinx_backend.documents.text import fold
from tests.pagebuilder import HEIGHT, box, text_box


def _title(*boxes_text: tuple[float, str]) -> StatementType | None:
    boxes = [text_box(x, 80, t) for x, t in boxes_text]
    match = match_title(group_rows(boxes), HEIGHT)
    return match.statement_type if match else None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT", StatementType.BALANCE_SHEET),
        ("BÁO CÁO TÌNH HÌNH TÀI CHÍNH", StatementType.BALANCE_SHEET),  # TT99
        ("BÁO CÁO KẾT QUẢ HOẠT ĐỘNG KINH DOANH", StatementType.INCOME_STATEMENT),
        ("Báo cáo kết quả hoạt động hợp nhất", StatementType.INCOME_STATEMENT),  # banks
        ("BÁO CÁO LUU CHUYÉN TIÈN TÉ HQP NHÁT", StatementType.CASH_FLOW),  # OCR noise
        ("THUYẾT MINH BÁO CÁO TÀI CHÍNH", StatementType.NOTES),
    ],
)
def test_match_title(text: str, expected: StatementType) -> None:
    assert _title((150, text)) is expected


def test_title_sharing_a_line_with_the_form_reference() -> None:
    assert (
        _title(
            (60, "Báo cáo kết quả hoạt động hợp nhất giữa niên độ"),
            (330, "ngày 31 tháng 12 năm 2014 của Thống đốc NHNN"),
        )
        is StatementType.INCOME_STATEMENT
    )


def test_prose_mentioning_a_statement_is_not_a_title() -> None:
    prose = (
        "Chúng tôi đã kiểm toán bảng cân đối kế toán hợp nhất kèm theo của Công ty tại ngày "
        "31 tháng 12 năm 2025 và các báo cáo liên quan"
    )
    assert _title((60, prose)) is None


def test_title_below_the_top_zone_is_ignored() -> None:
    rows = group_rows([box(150, 300, HEIGHT * 0.8, "BẢNG CÂN ĐỐI KẾ TOÁN")])
    assert match_title(rows, HEIGHT) is None


def test_scope_from_title() -> None:
    rows = group_rows([text_box(150, 80, "BẢNG CÂN ĐỐI KẾ TOÁN HQ'P NHÂT")])
    match = match_title(rows, HEIGHT)
    assert match is not None
    assert match.scope is ReportScope.CONSOLIDATED


def test_find_dates_words_slash_and_folded() -> None:
    assert find_dates(fold("Tại ngày 31 tháng 12 năm 2025")) == [dt.date(2025, 12, 31)]
    assert find_dates("30/09/2026 31/12/2025") == [dt.date(2026, 9, 30), dt.date(2025, 12, 31)]
    assert find_dates(fold("01/01/2026")) == [dt.date(2026, 1, 1)]


def test_detect_report_period_from_range_over_two_lines() -> None:
    report = detect_report_period(
        ["Cho giai đoạn từ ngày 01 tháng 01 năm 2026", "đến ngày 30 tháng 09 năm 2026"]
    )
    assert report == ReportPeriod(dt.date(2026, 9, 30), 9)


def test_detect_report_period_annual() -> None:
    report = detect_report_period(["Cho năm tài chính kết thúc ngày 31 tháng 12 năm 2025"])
    assert report == ReportPeriod(dt.date(2025, 12, 31), 12)
    assert detect_document_type(report) is DocumentType.BCTC_ANNUAL


@pytest.mark.parametrize(
    ("end", "months", "expected"),
    [
        (dt.date(2025, 12, 31), 12, "2025FY"),
        (dt.date(2026, 9, 30), 3, "2026Q3"),
        (dt.date(2026, 9, 30), 9, "20269M"),
        (dt.date(2026, 6, 30), 6, "2026H1"),
    ],
)
def test_period_id_for(end: dt.date, months: int, expected: str) -> None:
    assert period_id_for(end, months) == expected


def test_point_period_opening_balance_is_previous_year_end() -> None:
    report = ReportPeriod(dt.date(2026, 9, 30), 9)
    assert point_period_id(dt.date(2026, 1, 1), report, False) == "2025FY"
    assert point_period_id(dt.date(2025, 12, 31), report, False) == "2025FY"
    assert point_period_id(dt.date(2026, 9, 30), report, False) == "2026Q3"


def test_detect_regime() -> None:
    annual_2025 = ReportPeriod(dt.date(2025, 12, 31), 12)
    annual_2026 = ReportPeriod(dt.date(2026, 12, 31), 12)
    assert (
        detect_regime(["Mẫu B02a/TCTD-HN", "Ban hành theo Thông tư 49/2014/TT-NHNN"], annual_2025)
        is AccountingRegime.BANK_SBV
    )
    assert (
        detect_regime(["(Ban hành theo Thông tư số 99/2025/TT-BTC)"], annual_2025)
        is AccountingRegime.TT99_2025
    )
    assert (
        detect_regime(["(Ban hành theo Thông tư số 200/2014/TT-BTC)"], annual_2025)
        is AccountingRegime.TT200_2014
    )
    assert detect_regime(["Bảng cân đối kế toán"], annual_2026) is AccountingRegime.TT99_2025


def test_detect_audit_status() -> None:
    assert detect_audit_status(["BÁO CÁO KIỂM TOÁN ĐỘC LẬP"]) is AuditStatus.AUDITED
    assert detect_audit_status(["Báo cáo kiêm toán dc lâp"]) is AuditStatus.AUDITED  # OCR
    assert (
        detect_audit_status(["BÁO CÁO KẾT QUẢ CÔNG TÁC SOÁT XÉT THÔNG TIN TÀI CHÍNH"])
        is AuditStatus.REVIEWED
    )
    assert detect_audit_status(["Báo cáo tài chính quý 3"]) is AuditStatus.UNAUDITED
    assert detect_audit_status([]) is AuditStatus.UNKNOWN


def test_detect_scope() -> None:
    assert detect_scope(["BÁO CÁO TÀI CHÍNH HỢP NHẤT"]) is ReportScope.CONSOLIDATED
    assert detect_scope(["BÁO CÁO TÀI CHÍNH RIÊNG"]) is ReportScope.SEPARATE
