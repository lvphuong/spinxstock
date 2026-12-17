"""Analytics engine: formulas, period derivation, status propagation and missing data."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from spinx_backend.analytics.engine import FactTable, PeriodKey, compute_metrics
from spinx_backend.contracts.common import (
    ApiSource,
    ComputedSource,
    DocumentSource,
    VerificationStatus,
)
from spinx_backend.contracts.financials import (
    AccountingRegime,
    FinancialFact,
    LineItem,
    ReportScope,
    StatementType,
    Unit,
)
from spinx_backend.contracts.market import PriceBarEOD
from spinx_backend.documents.ingest import ingest_pages
from tests.synthetic_report import enterprise_report

DOC = "cd" * 32
_STATEMENT = {"BS": StatementType.BALANCE_SHEET, "IS": StatementType.INCOME_STATEMENT}
_STATEMENT["CF"] = StatementType.CASH_FLOW


def fact(
    code: str,
    period: str,
    value: float | None,
    status: VerificationStatus = VerificationStatus.VERIFIED,
    ticker: str = "ABC",
) -> FinancialFact:
    return FinancialFact(
        id=f"{ticker}-{code}-{period}",
        ticker=ticker,
        period=period,
        statement_type=_STATEMENT[code.split(".")[0]],
        scope=ReportScope.CONSOLIDATED,
        regime=AccountingRegime.TT200_2014,
        line_item=LineItem(canonical_code=code, label_vi=code),
        value=None if value is None else Decimal(str(value)),
        unit=Unit.VND,
        status=status,
        sources=[DocumentSource(document_id=DOC, file_name="x.pdf", page=1)],
    )


def _value(result: object, metric_id: str, period: str) -> Decimal | None:
    metric = result.get(metric_id, period)  # type: ignore[attr-defined]
    assert metric is not None, f"{metric_id} {period} not computed"
    return metric.value  # type: ignore[no-any-return]


def test_annual_metrics_from_the_synthetic_report() -> None:
    pages = enterprise_report()
    ingested = ingest_pages(
        pages,
        document_id=DOC,
        file_name="ABC.pdf",
        size_bytes=1,
        page_count=len(pages),
        ticker="ABC",
    )
    facts = [f for s in ingested.assembly.statements for f in s.facts]
    result = compute_metrics("ABC", facts)

    assert _value(result, "growth.revenue_yoy", "2025FY") == Decimal("0.32")  # 1.98bn / 1.5bn - 1
    assert _value(result, "profitability.gross_margin", "2025FY") == Decimal("0.292929")
    assert _value(result, "profitability.net_margin", "2025FY") == Decimal("0.10101")
    # ROE = 200m / ((900m + 700m) / 2)
    assert _value(result, "profitability.roe_ttm", "2025FY") == Decimal("0.25")
    assert _value(result, "profitability.roa_ttm", "2025FY") == Decimal("0.148148")
    assert _value(result, "liquidity.current_ratio", "2025FY") == Decimal("1.666667")
    assert _value(result, "leverage.liabilities_to_assets", "2025FY") == Decimal("0.4")
    assert _value(result, "cash_flow.free_cash_flow", "2025FY") == Decimal(100_000_000)
    assert _value(result, "cash_flow.ocf_to_net_profit", "2025FY") == Decimal("1.5")
    # shares = 500m / 10,000 = 50,000; EPS = 200m / 50,000
    eps = result.get("per_share.eps_ttm", "2025FY")
    assert eps is not None
    assert eps.value == Decimal(4000)
    assert any("mệnh giá" in n for n in eps.notes)

    roe = result.get("profitability.roe_ttm", "2025FY")
    assert roe is not None
    assert roe.status is VerificationStatus.VERIFIED
    computed = roe.sources[0]
    assert isinstance(computed, ComputedSource)
    assert "ABC" in computed.input_fact_ids[0] or computed.input_fact_ids
    assert len(computed.input_fact_ids) >= 3  # profit + two equity balances
    assert result.get("bank.nim_ttm", "2025FY") is None  # not a bank


def test_quarter_derived_from_year_to_date_and_ttm() -> None:
    facts = [
        fact("IS.NET_REVENUE", "2024FY", 400),
        fact("IS.NET_REVENUE", "2024H1", 180),
        fact("IS.NET_REVENUE", "2024Q3", 100),
        fact("IS.NET_REVENUE", "2025H1", 220),
        fact("IS.NET_REVENUE", "2025Q3", 130),
        fact("IS.NET_REVENUE", "2025Q2", 120),
    ]
    table = FactTable(facts)
    q1 = table.quarter("IS.NET_REVENUE", 2025, 1)  # H1 - Q2
    assert q1.amount == 100
    assert "suy ra" in q1.notes[0]
    ttm = table.ttm("IS.NET_REVENUE", PeriodKey(2025, 6))  # H1/25 + FY24 - H1/24
    assert ttm.amount == 220 + 400 - 180
    # 9M/2025 is not reported: Q1 (derived) + Q2 + Q3; 9M/2024 = H1 + Q3
    ttm = table.ttm("IS.NET_REVENUE", PeriodKey(2025, 9))
    assert ttm.amount == (100 + 120 + 130) + 400 - (180 + 100)
    result = compute_metrics("ABC", facts)
    assert _value(result, "growth.revenue_yoy", "2025Q3") == Decimal("0.3")
    assert _value(result, "growth.revenue_qoq", "2025Q3") == Decimal("0.083333")


def test_unverified_inputs_propagate_and_conflicts_are_excluded() -> None:
    facts = [
        fact("IS.NET_REVENUE", "2025FY", 1000),
        fact("IS.GROSS_PROFIT", "2025FY", 300, VerificationStatus.UNVERIFIED),
        fact("IS.NET_PROFIT", "2025FY", 100, VerificationStatus.CONFLICT),
    ]
    result = compute_metrics("ABC", facts)
    gross = result.get("profitability.gross_margin", "2025FY")
    assert gross is not None
    assert gross.status is VerificationStatus.UNVERIFIED
    assert gross.value == Decimal("0.3")
    net = result.get("profitability.net_margin", "2025FY")
    assert net is not None
    assert net.status is VerificationStatus.MISSING
    assert net.value is None
    assert any("conflict" in n for n in net.notes)


def test_missing_inputs_give_missing_metrics_never_numbers() -> None:
    result = compute_metrics("ABC", [fact("IS.NET_REVENUE", "2025FY", 1000)])
    growth = result.get("growth.revenue_yoy", "2025FY")
    assert growth is not None
    assert growth.status is VerificationStatus.MISSING
    assert growth.value is None
    assert growth.notes[-1].startswith("Chưa có dữ liệu")


def test_growth_from_a_negative_base_is_not_reported() -> None:
    facts = [fact("IS.NET_PROFIT", "2024FY", -50), fact("IS.NET_PROFIT", "2025FY", 100)]
    metric = compute_metrics("ABC", facts).get("growth.net_profit_yoy", "2025FY")
    assert metric is not None
    assert metric.value is None


def test_bank_metrics() -> None:
    facts = [
        fact("IS.NET_INTEREST_INCOME", "2025FY", 60),
        fact("IS.TOTAL_OPERATING_INCOME", "2025FY", 80),
        fact("IS.OPERATING_EXPENSES", "2025FY", -28),
        fact("IS.CREDIT_PROVISION_EXPENSE", "2025FY", -10),
        fact("BS.CUSTOMER_LOANS", "2025FY", 900),
        fact("BS.CUSTOMER_LOANS", "2024FY", 700),
        fact("BS.CUSTOMER_DEPOSITS", "2025FY", 1000),
        fact("BS.CUSTOMER_DEPOSITS", "2024FY", 800),
        fact("BS.INVESTMENT_SECURITIES_NET", "2025FY", 300),
        fact("BS.INVESTMENT_SECURITIES_NET", "2024FY", 300),
    ]
    result = compute_metrics("TCB", [f.model_copy(update={"ticker": "TCB"}) for f in facts])
    assert _value(result, "bank.cir", "2025FY") == Decimal("0.35")
    assert _value(result, "bank.ldr_simple", "2025FY") == Decimal("0.9")
    assert _value(result, "bank.credit_cost_ttm", "2025FY") == Decimal("0.0125")  # 10 / 800
    assert _value(result, "bank.nim_ttm", "2025FY") == Decimal("0.054545")  # 60 / 1100
    assert _value(result, "growth.customer_loans_ytd", "2025FY") == Decimal("0.285714")
    assert result.get("profitability.gross_margin", "2025FY") is None  # non-bank metric skipped


def test_valuation_uses_latest_close_and_cites_the_price() -> None:
    facts = [
        fact("IS.NET_PROFIT_PARENT", "2025FY", 200_000_000),
        fact("BS.CHARTER_CAPITAL", "2025FY", 500_000_000),
        fact("BS.EQUITY", "2025FY", 900_000_000),
    ]
    source = ApiSource(provider="dnse", dataset="price/ohlc", fetched_at=dt.datetime.now(dt.UTC))
    bars = [
        PriceBarEOD(
            ticker="ABC",
            date=dt.date(2026, 1, day),
            open=Decimal(40_000),
            high=Decimal(41_000),
            low=Decimal(39_000),
            close=Decimal(40_000 + day),
            volume=1,
            traded_value=None,
            adjusted=None,
            sources=[source],
        )
        for day in (5, 6)
    ]
    result = compute_metrics("ABC", facts, prices=bars)
    pe = result.get("valuation.pe_ttm", "2025FY")
    assert pe is not None
    assert pe.value == Decimal("10.0015")  # 40,006 / 4,000
    assert any(isinstance(s, ApiSource) for s in pe.sources)
    assert any("06/01/2026" in n for n in pe.notes)
    assert _value(result, "valuation.pb", "2025FY") == Decimal("2.222556")  # 40,006 / 18,000
    assert _value(result, "valuation.market_cap", "2025FY") == Decimal(40_006 * 50_000)


@pytest.mark.parametrize(
    ("period", "months"), [("2025Q1", 3), ("2025H1", 6), ("2025Q3", 9), ("2025FY", 12)]
)
def test_period_end_dates(period: str, months: int) -> None:
    result = compute_metrics(
        "ABC", [fact("BS.TOTAL_ASSETS", period, 1), fact("BS.LIABILITIES", period, 1)]
    )
    metric = result.get("leverage.liabilities_to_assets", period)
    assert metric is not None
    assert metric.period_end is not None
    assert metric.period_end.month == months
