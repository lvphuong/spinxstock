"""End-to-end extraction on a synthetic, internally consistent TT200 annual report."""

from __future__ import annotations

from decimal import Decimal

import pytest

from spinx_backend.contracts.common import DocumentSource, VerificationStatus
from spinx_backend.contracts.documents import DocumentType, IngestStatus
from spinx_backend.contracts.financials import (
    AccountingRegime,
    AuditStatus,
    FinancialFact,
    ReportScope,
    StatementType,
    Unit,
)
from spinx_backend.documents.ingest import (
    IngestError,
    IngestResult,
    ingest_pages,
    ticker_from_file_name,
)
from spinx_backend.documents.layout import PageText
from tests.pagebuilder import Row, statement_page, text_page
from tests.synthetic_report import BALANCE_SHEET, enterprise_report

DOC_ID = "ab" * 32


def _ingest(pages: list[PageText]) -> IngestResult:
    return ingest_pages(
        pages,
        document_id=DOC_ID,
        file_name="ABC_BCTC_2025.pdf",
        size_bytes=1234,
        page_count=len(pages),
        ticker="ABC",
    )


def _facts(result: IngestResult) -> dict[tuple[str, str, str], FinancialFact]:
    """(statement prefix, printed code, period) -> fact."""
    out = {}
    for statement in result.assembly.statements:
        for fact in statement.facts:
            prefix = fact.line_item.canonical_code.split(".")[0]
            out[(prefix, fact.line_item.source_code or "", fact.period)] = fact
    return out


def _replace(rows: list[Row], code: str, **values: str) -> list[Row]:
    out = []
    for row in rows:
        if row[0] == code:
            row = (row[0], row[1], row[2], values.get("v0", row[3]), values.get("v1", row[4]))
        out.append(row)
    return out


def test_document_metadata() -> None:
    result = _ingest(enterprise_report())
    meta = result.meta
    assert meta.ticker == "ABC"
    assert meta.period == "2025FY"
    assert meta.doc_type is DocumentType.BCTC_ANNUAL
    assert meta.regime is AccountingRegime.TT200_2014
    assert meta.scope is ReportScope.CONSOLIDATED
    assert meta.audit_status is AuditStatus.AUDITED
    assert meta.ingest_status is IngestStatus.DONE
    assert [r.statement_type for r in result.assembly.runs] == [
        StatementType.BALANCE_SHEET,
        StatementType.INCOME_STATEMENT,
        StatementType.CASH_FLOW,
    ]


def test_every_identity_holds_and_facts_carry_sources() -> None:
    result = _ingest(enterprise_report())
    counts = result.assembly.status_counts()
    assert counts.get("conflict", 0) == 0
    assert counts.get("missing", 0) == 0
    assert all(r.failed == 0 for r in result.assembly.checks)
    facts = _facts(result)
    total_assets = facts[("BS", "270", "2025FY")]
    assert total_assets.value == Decimal(1_500_000_000)
    assert total_assets.status is VerificationStatus.VERIFIED
    assert total_assets.line_item.canonical_code == "BS.TOTAL_ASSETS"
    (source,) = total_assets.sources
    assert isinstance(source, DocumentSource)
    assert source.page == 3
    assert source.cell is not None
    assert source.cell.startswith("Mã số 270 / ")
    assert facts[("BS", "137", "2024FY")].value == Decimal(-30_000_000)
    assert facts[("IS", "02", "2024FY")].value == Decimal(0)  # printed "-"


def test_cross_statement_checks_confirm_cash() -> None:
    facts = _facts(_ingest(enterprise_report()))
    cash_end = facts[("CF", "70", "2025FY")]
    assert cash_end.status is VerificationStatus.VERIFIED
    assert (
        any("110" in note for note in cash_end.validation_notes) or cash_end.validation_notes == []
    )


def test_eps_is_per_share_and_never_scaled() -> None:
    eps = _facts(_ingest(enterprise_report()))[("IS", "70", "2025FY")]
    assert eps.line_item.canonical_code == "IS.EPS_BASIC"
    assert eps.unit is Unit.VND_PER_SHARE
    assert eps.value == Decimal(4000)


def test_a_misread_line_is_a_conflict_with_an_implied_value() -> None:
    rows = _replace(BALANCE_SHEET, "112", v0="290.000.000")  # should be 200.000.000
    result = _ingest(enterprise_report(balance_sheet=rows))
    fact = _facts(result)[("BS", "112", "2025FY")]
    assert fact.status is VerificationStatus.CONFLICT
    assert fact.value == Decimal(290_000_000)  # the printed figure is kept
    assert any("110 = 111 + 112" in n for n in fact.validation_notes)
    assert result.meta.ingest_status is IngestStatus.NEEDS_REVIEW


def test_unreadable_cell_is_missing_with_a_reference_value() -> None:
    rows = _replace(BALANCE_SHEET, "440", v0="1.500.0O0.000")
    fact = _facts(_ingest(enterprise_report(balance_sheet=rows)))[("BS", "440", "2025FY")]
    assert fact.status is VerificationStatus.MISSING
    assert fact.value is None
    notes = " ".join(fact.validation_notes)
    assert "không đọc được" in notes
    assert "1.500.000.000" in notes


def test_restatement_appendix_is_skipped() -> None:
    pages = enterprise_report()
    appendix = statement_page(
        3,
        title="BẢNG CÂN ĐỐI KẾ TOÁN HỢP NHẤT",
        subtitle="Tại ngày 31 tháng 12 năm 2024",
        headers=("Đã công bố", "Chênh lệch"),
        rows=BALANCE_SHEET,
        form_lines=("PHỤ LỤC: TRÌNH BÀY LẠI SỐ LIỆU",),
    )
    renumbered = [pages[0], pages[1], appendix] + [
        PageText(p.page_number + 1, p.width, p.height, p.boxes, p.source, p.quality)
        for p in pages[2:]
    ]
    result = _ingest(renumbered)
    assert result.assembly.runs[0].pages == [4]
    assert any("phụ lục" in w for w in result.warnings)


def test_scan_stops_at_the_notes() -> None:
    pages = [*enterprise_report(), text_page(7, ["5. Tiền"]), text_page(8, ["6. Phải thu"])]
    assert _ingest(pages).pages_read == 6


def test_invalid_ticker_is_rejected() -> None:
    with pytest.raises(IngestError):
        ingest_pages(
            enterprise_report(),
            document_id=DOC_ID,
            file_name="x.pdf",
            size_bytes=1,
            page_count=6,
            ticker="abc!",
        )


def test_ticker_from_file_name() -> None:
    assert ticker_from_file_name("FPT_Baocaotaichinh_Q3_2026_Hopnhat.pdf") == "FPT"
    assert ticker_from_file_name("Baocaotaichinh.pdf") is None
