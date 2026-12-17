"""Regression tests on real financial statements (samples/bctc + the OCR page cache).

Skipped when the samples or their cached OCR pages are not present: the PDFs are public
documents downloaded by the developer, not part of the repository. OCR never runs here.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest

from spinx_backend.contracts.common import VerificationStatus
from spinx_backend.documents.ingest import IngestResult, ingest_pdf
from spinx_backend.documents.layout import TextBox
from spinx_backend.documents.ocr import RapidOcrEngine
from spinx_backend.documents.pdf import DirPageCache

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
CACHE = SAMPLES / ".ocr-cache"


class _CacheOnlyOcr:
    """Same engine id as the real OCR so cached pages are found; never recognises anything."""

    engine_id = RapidOcrEngine().engine_id

    def recognize(self, image: npt.NDArray[np.uint8], scale: float) -> list[TextBox]:
        pytest.skip("OCR cache incomplete for this sample")


def _ingest(relative: str) -> IngestResult:
    folder = SAMPLES / "bctc" / relative
    pdfs = sorted(folder.glob("*.pdf")) if folder.is_dir() else []
    if not pdfs or not CACHE.is_dir():
        pytest.skip(f"sample {relative} not available")
    return ingest_pdf(pdfs[0], ticker=None, ocr=_CacheOnlyOcr(), cache=DirPageCache(CACHE))


def _value(result: IngestResult, canonical: str, period: str, code: str | None = None) -> Decimal:
    for statement in result.assembly.statements:
        for fact in statement.facts:
            if (
                fact.line_item.canonical_code == canonical
                and fact.period == period
                and (code is None or fact.line_item.source_code == code)
            ):
                assert fact.status is VerificationStatus.VERIFIED or canonical.endswith("EPS_BASIC")
                assert fact.value is not None
                return fact.value
    raise AssertionError(f"{canonical} {period} not found")


CASES = [
    ("FPT/2025FY", "IS.GROSS_REVENUE", "2025FY", Decimal("70207688944553")),
    ("FPT/2025FY", "IS.NET_PROFIT", "2025FY", Decimal("11232339450734")),
    ("FPT/2025FY", "IS.EPS_BASIC", "2025FY", Decimal("5216")),
    ("FPT/2025FY", "BS.TOTAL_ASSETS", "2025FY", Decimal("88141991634625")),
    ("FPT/2026Q3", "BS.CURRENT_ASSETS", "2026Q3", Decimal("45976740865120")),
    ("FPT/2026Q3", "IS.GROSS_REVENUE", "2026Q3", Decimal("13823172315922")),
    ("FPT/2026Q3", "IS.GROSS_REVENUE", "20269M", Decimal("40119350007425")),
    ("HPG/2026Q3", "IS.GROSS_REVENUE", "2026Q3", Decimal("62669083327239")),
    ("HPG/2026Q3", "IS.GROSS_REVENUE", "20269M", Decimal("171539239621771")),
    ("HPG/2026Q3", "CF.CASH_ENDING", "20269M", Decimal("6852876731299")),
    ("TCB/2025FY", "BS.TOTAL_ASSETS", "2025FY", Decimal("1192344137000000")),
    ("TCB/2025FY", "IS.NET_INTEREST_INCOME", "2025FY", Decimal("38155091000000")),
    ("TCB/2025FY", "IS.PROFIT_BEFORE_TAX", "2025FY", Decimal("32538066000000")),
    ("VCB/2026Q3", "BS.TOTAL_ASSETS", "2026Q3", Decimal("2682408935000000")),
    ("VCB/2026Q3", "IS.NET_INTEREST_INCOME", "2026Q3", Decimal("20385955000000")),
    ("VCB/2026Q3", "IS.NET_INTEREST_INCOME", "20269M", Decimal("57178799000000")),
    # Phase 5: the four remaining samples (each value verified by the statement identities and
    # printed verbatim in the page's OCR text)
    ("HPG/2025FY", "IS.NET_REVENUE", "2025FY", Decimal("156116094618482")),
    ("HPG/2025FY", "IS.NET_PROFIT", "2025FY", Decimal("15514931571606")),
    ("HPG/2025FY", "BS.TOTAL_ASSETS", "2025FY", Decimal("257899200817547")),
    ("VCB/2025FY", "BS.TOTAL_ASSETS", "2025FY", Decimal("2442279166000000")),
    ("VCB/2025FY", "IS.NET_INTEREST_INCOME", "2025FY", Decimal("58771410000000")),
    ("VCB/2025FY", "IS.PROFIT_BEFORE_TAX", "2025FY", Decimal("44019637000000")),
    ("TCB/2026Q3", "BS.TOTAL_ASSETS", "2026Q3", Decimal("1318165136000000")),
    ("TCB/2026Q3", "IS.NET_INTEREST_INCOME", "20269M", Decimal("31985081000000")),
    ("TCB/2026Q3", "IS.PROFIT_BEFORE_TAX", "2026Q3", Decimal("10375368000000")),
    ("FPT/2025Q3", "IS.GROSS_REVENUE", "2025Q3", Decimal("17225507121683")),
    ("FPT/2025Q3", "IS.NET_PROFIT", "20259M", Decimal("8237374633637")),
    ("FPT/2025Q3", "BS.TOTAL_ASSETS", "2025Q3", Decimal("82738304930449")),
]

_cache: dict[str, IngestResult] = {}


def _cached(relative: str) -> IngestResult:
    if relative not in _cache:
        _cache[relative] = _ingest(relative)
    return _cache[relative]


@pytest.mark.parametrize(("sample", "canonical", "period", "expected"), CASES)
def test_known_values(sample: str, canonical: str, period: str, expected: Decimal) -> None:
    assert _value(_cached(sample), canonical, period) == expected


@pytest.mark.parametrize(
    "sample",
    [
        "FPT/2025Q3",
        "FPT/2026Q3",
        "HPG/2025FY",
        "HPG/2026Q3",
        "TCB/2025FY",
        "TCB/2026Q3",
        "VCB/2025FY",
        "VCB/2026Q3",
    ],
)
def test_all_identities_hold(sample: str) -> None:
    result = _cached(sample)
    assert result.assembly.status_counts().get("conflict", 0) == 0
    assert all(check.failed == 0 for check in result.assembly.checks)


SAMPLES_BY_TICKER = {
    "FPT": ["FPT/2025FY", "FPT/2025Q3", "FPT/2026Q3"],
    "HPG": ["HPG/2025FY", "HPG/2026Q3"],
    "TCB": ["TCB/2025FY", "TCB/2026Q3"],
    "VCB": ["VCB/2025FY", "VCB/2026Q3"],
}
MIN_SHARED = {"FPT": 200, "HPG": 60, "TCB": 50, "VCB": 50}


@pytest.mark.parametrize("ticker", sorted(SAMPLES_BY_TICKER))
def test_same_figure_read_from_two_documents_agrees(ticker: str) -> None:
    """A figure printed in two reports (this year's column, next report's comparative) is read
    independently from each PDF: the readings must agree. Only an opening balance sheet may
    differ, because companies reclassify or restate it after the audit."""
    seen: dict[tuple[str, str, str], dict[str, Decimal]] = {}
    for sample in SAMPLES_BY_TICKER[ticker]:
        for statement in _cached(sample).assembly.statements:
            for fact in statement.facts:
                if fact.status is VerificationStatus.VERIFIED and fact.value is not None:
                    key = (statement.scope, fact.line_item.canonical_code, fact.period)
                    seen.setdefault(key, {}).setdefault(sample, fact.value)
    shared = {key: values for key, values in seen.items() if len(values) > 1}
    assert len(shared) >= MIN_SHARED[ticker]
    differing = [key for key, values in shared.items() if len(set(values.values())) > 1]
    assert all(code.startswith("BS.") and period.endswith("FY") for _, code, period in differing)


@pytest.mark.parametrize(
    ("sample", "restated"),
    [("HPG/2026Q3", True), ("VCB/2026Q3", True), ("FPT/2026Q3", False), ("TCB/2026Q3", False)],
)
def test_restated_opening_balance_is_flagged(sample: str, restated: bool) -> None:
    # HPG: "01/01/2026 (Số điều chỉnh lại)"; VCB: 2025 restated after the State Audit Office.
    # The flag makes Database.best_facts prefer these figures over the originally published ones.
    from spinx_backend.documents.assemble import RESTATED_NOTE

    flagged = {
        fact.period
        for statement in _cached(sample).assembly.statements
        for fact in statement.facts
        if RESTATED_NOTE in fact.validation_notes
    }
    assert flagged == ({"2025FY"} if restated else set())


def test_ocr_misread_is_flagged_not_hidden() -> None:
    # FPT FY2025, comparative 2024 cash flow: "236.283.758.374.630" printed as 36.283...
    result = _cached("FPT/2025FY")
    failing = [c for c in result.assembly.checks if c.failed]
    assert [(c.statement_type.value, c.period) for c in failing] == [("cash_flow", "2024FY")]
