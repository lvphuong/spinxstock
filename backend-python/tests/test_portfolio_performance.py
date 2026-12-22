"""Portfolio performance and aggregated fundamentals (ADR 0012, docs/portfolio.md §4–5).

Returns are worked out by hand from small ledgers and a few closes; the API tests use the fake
market provider (40 000 đ every weekday).
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import httpx
import pytest

from spinx_backend.portfolio.fundamentals import HoldingFigures, aggregate
from spinx_backend.portfolio.performance import performance, xirr
from spinx_backend.runtime import Runtime
from spinx_backend.services.portfolio import NO_MARKET
from spinx_contracts.analytics import Metric, MetricCategory
from spinx_contracts.common import ApiSource, VerificationStatus
from spinx_contracts.financials import Unit
from spinx_contracts.market import PriceBarEOD
from spinx_contracts.portfolio import PerformanceView, Transaction
from tests.test_api_data import FakeProvider
from tests.test_api_portfolio import _add, _portfolio
from tests.test_portfolio_ledger import K, d, tx

PID = "pf_" + "0" * 16
SOURCE = ApiSource(
    provider="fake", dataset="ohlc", fetched_at=dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
)


def bars(ticker: str, closes: dict[str, int]) -> list[PriceBarEOD]:
    return [
        PriceBarEOD(
            ticker=ticker,
            date=d(day),
            open=Decimal(close),
            high=Decimal(close),
            low=Decimal(close),
            close=Decimal(close),
            volume=0,
            adjusted=None,
            sources=[SOURCE],
        )
        for day, close in closes.items()
    ]


def run(
    ledger: list[Transaction],
    prices: dict[str, list[PriceBarEOD]],
    *,
    track_cash: bool = False,
    start: str | None = None,
    end: str = "2026-12-21",
    today: str | None = None,
) -> PerformanceView:
    return performance(
        PID,
        ledger,
        prices,
        track_cash=track_cash,
        start=d(start) if start else None,
        end=d(end),
        today=d(today or end),
    )


# ---------------------------------------------------------------------- XIRR


def test_xirr_matches_worked_examples() -> None:
    assert xirr([(d("2025-01-01"), -1000.0), (d("2026-01-01"), 1100.0)]) == pytest.approx(0.10)
    # the example in Excel's XIRR documentation: 37.34%
    flows = [
        (d("2008-01-01"), -10000.0),
        (d("2008-03-01"), 2750.0),
        (d("2008-10-30"), 4250.0),
        (d("2009-02-15"), 3250.0),
        (d("2009-04-01"), 2750.0),
    ]
    assert xirr(flows) == pytest.approx(0.373362535, abs=1e-6)
    # 334 days: 0.4 = (1 + r) ** (334 / 365)
    loss = xirr([(d("2025-01-01"), -1000.0), (d("2025-12-01"), 400.0)])
    assert loss == pytest.approx(0.4 ** (365 / 334) - 1)
    assert xirr([(d("2025-01-01"), -1000.0)]) is None  # no money back
    assert xirr([(d("2025-01-01"), 1000.0), (d("2025-06-01"), 5.0)]) is None


# ---------------------------------------------------------------------- NAV and TWR

D1, D2, D3, D4 = "2026-01-05", "2026-02-02", "2026-03-02", "2026-04-01"
AAA = {"AAA": bars("AAA", {D1: 10000, D2: 11000, D3: 11000, D4: 12100})}


def _with_deposits() -> list[Transaction]:
    return [
        tx(K.DEPOSIT, D1, 1, amount="1000000"),
        tx(K.BUY, D1, 2, ticker="AAA", quantity=100, price="10000"),
        tx(K.DEPOSIT, D3, 1, amount="1100000"),
        tx(K.BUY, D3, 2, ticker="AAA", quantity=100, price="11000"),
    ]


def test_a_deposit_mid_way_does_not_count_as_return() -> None:
    view = run(_with_deposits(), AAA, track_cash=True, end=D4)
    assert [(str(p.date), str(p.nav), p.twr_pct) for p in view.points] == [
        (D1, "1000000", 0.0),
        (D2, "1100000", 10.0),
        (D3, "2200000", 10.0),  # 1.1 M of new money, no gain
        (D4, "2420000", 21.0),
    ]
    assert [str(p.net_invested) for p in view.points] == [
        "1000000",
        "1000000",
        "2100000",
        "2100000",
    ]
    assert (view.twr_pct, view.twr_annualized_pct) == (21.0, None)
    assert (str(view.flow_in), str(view.flow_out), str(view.profit)) == ("2100000", "0", "320000")
    assert str(view.nav_start) == "0"
    money_weighted = xirr([(d(D1), -1_000_000.0), (d(D3), -1_100_000.0), (d(D4), 2_420_000.0)])
    assert money_weighted is not None
    assert view.xirr_pct == round(money_weighted * 100, 2)
    assert [(m.month, m.return_pct, m.partial) for m in view.months] == [
        ("2026-01", 0.0, True),  # the ledger starts that month
        ("2026-02", 10.0, False),
        ("2026-03", 0.0, False),
        ("2026-04", 10.0, True),  # still running
    ]
    assert "TWR chưa năm hoá vì khoảng ngắn hơn một năm." in view.notes
    assert view.warnings == []


def test_a_range_starts_from_the_session_before_it() -> None:
    view = run(_with_deposits(), AAA, track_cash=True, start=D2, end=D4)
    assert (str(view.start), str(view.nav_start)) == (D2, "1000000")
    assert [p.twr_pct for p in view.points] == [10.0, 10.0, 21.0]
    assert (str(view.flow_in), str(view.profit)) == ("1100000", "320000")
    later = run(_with_deposits(), AAA, track_cash=True, start=D3, end=D4)
    assert [p.twr_pct for p in later.points] == [0.0, 10.0]
    assert str(later.nav_start) == "1100000"


def test_without_cash_purchases_dividends_and_sales_are_the_flows() -> None:
    ledger = [
        tx(K.BUY, D1, ticker="AAA", quantity=100, price="10000", fee="15000"),
        tx(K.DIVIDEND_CASH, D3, ticker="AAA", amount="50000", tax="2500", ex_date=D2),
        tx(K.SELL, D4, ticker="AAA", quantity=100, price="13000", fee="19500", tax="13000"),
    ]
    prices = {"AAA": bars("AAA", {D1: 10000, D2: 12000, D3: 12000, D4: 13000})}
    view = run(ledger, prices, end=D4)
    # the receivable dividend is part of the NAV from the ex-date; paid, it leaves the portfolio
    assert [str(p.nav) for p in view.points] == ["1000000", "1247500", "1200000", "0"]
    assert [(str(p.flow_in), str(p.flow_out)) for p in view.points] == [
        ("1015000", "0"),
        ("0", "0"),
        ("0", "47500"),
        ("0", "1267500"),
    ]
    expected = (1_000_000 / 1_015_000) * 1.2475 * 1.0 * (1_267_500 / 1_200_000) - 1
    assert view.twr_pct == round(expected * 100, 2)
    assert str(view.profit) == "300000"
    assert view.xirr_pct is not None
    assert view.xirr_pct > 0


def test_a_suspended_ticker_keeps_its_last_close_and_a_long_gap_is_unknown() -> None:
    prices = {
        "AAA": bars(
            "AAA",
            dict.fromkeys(
                ["2026-01-05", "2026-01-06", "2026-01-07", "2026-02-16", "2026-03-02"], 10000
            ),
        ),
        "BBB": bars(
            "BBB", dict.fromkeys(["2026-01-05", "2026-01-07", "2026-02-16", "2026-03-02"], 20000)
        ),
        "CCC": bars("CCC", {"2026-01-05": 5000, "2026-03-02": 5500}),
    }
    ledger = [
        tx(K.OPENING, "2026-01-05", 1, ticker="AAA", quantity=100, price="10000"),
        tx(K.OPENING, "2026-01-05", 2, ticker="BBB", quantity=10, price="20000"),
        tx(K.OPENING, "2026-01-05", 3, ticker="CCC", quantity=100, price="5000"),
    ]
    view = run(ledger, prices, end="2026-03-02")
    assert [(str(p.date), p.nav and str(p.nav), p.carried, p.twr_pct) for p in view.points] == [
        ("2026-01-05", "1700000", [], 0.0),
        ("2026-01-06", "1700000", ["BBB", "CCC"], 0.0),
        ("2026-01-07", "1700000", ["CCC"], 0.0),
        ("2026-02-16", None, [], None),  # CCC's last close is 42 days old: never valued at 0
        ("2026-03-02", "1750000", [], 2.94),  # bridged from 7 January
    ]
    assert view.missing_prices == ["CCC"]
    assert "Thiếu giá đóng cửa khi đang nắm: CCC (1 phiên)." in view.notes[0]
    assert any("tạm ngừng): BBB, CCC." in n for n in view.notes)
    # opening balances are valued at that session's close: no gain on the first day
    assert str(view.points[0].flow_in) == "1700000"


def test_a_fall_beyond_the_daily_limit_asks_for_a_missing_stock_dividend() -> None:
    prices = {"AAA": bars("AAA", {"2026-05-04": 20000, "2026-05-05": 10000, "2026-05-06": 10000})}
    opening = tx(K.OPENING, "2026-05-04", ticker="AAA", quantity=100, price="15000")
    view = run([opening], prices, end="2026-05-06")
    assert view.twr_pct == -50.0
    assert len(view.warnings) == 1
    assert view.warnings[0].startswith(
        "AAA: giá đóng cửa ngày 05/05/2026 thấp hơn phiên trước 50,0%, vượt biên độ dao động."
    )

    bonus = tx(K.DIVIDEND_STOCK, "2026-05-20", ticker="AAA", quantity=100, ex_date="2026-05-05")
    fixed = run([opening, bonus], prices, end="2026-05-06")
    assert fixed.warnings == []
    assert [str(p.nav) for p in fixed.points] == ["2000000", "2000000", "2000000"]
    assert fixed.twr_pct == 0.0


def test_what_cannot_be_measured_is_said() -> None:
    assert run([], {}).notes[0] == "Sổ chưa có giao dịch."
    buy = tx(K.BUY, D1, ticker="AAA", quantity=100, price="10000")
    nothing = run([buy], {})
    assert (nothing.points, nothing.missing_prices) == ([], ["AAA"])
    assert nothing.notes[0].startswith("Chưa có giá đóng cửa lịch sử")
    late = tx(K.BUY, "2026-04-10", ticker="AAA", quantity=10, price="12000")
    view = run([buy, late], AAA, end="2026-04-10")
    assert str(view.end) == D4
    assert "1 giao dịch sau phiên cuối có giá (01/04/2026) chưa được tính." in view.notes
    short = run([buy], {"AAA": bars("AAA", {D1: 10000, "2026-01-06": 10100})}, end="2026-01-06")
    assert short.xirr_pct is None
    assert "Chưa tính XIRR: khoảng dòng tiền ngắn hơn 30 ngày." in short.notes


# ---------------------------------------------------------------------- aggregated fundamentals


def metric(ticker: str, metric_id: str, value: str, unit: Unit = Unit.TIMES) -> Metric:
    return Metric(
        id=f"{ticker}-{metric_id}-2025FY",
        ticker=ticker,
        metric_id=metric_id,
        label_vi=metric_id,
        category=MetricCategory.VALUATION,
        period="2025FY",
        value=Decimal(value),
        unit=unit,
        status=VerificationStatus.VERIFIED,
        formula="x",
    )


def figures(ticker: str, value: int | None, **ratios: str) -> HoldingFigures:
    ids = {"pe": "valuation.pe_ttm", "pb": "valuation.pb", "roe": "profitability.roe_ttm"}
    metrics = {
        ids[k]: metric(ticker, ids[k], v, Unit.RATIO if k == "roe" else Unit.TIMES)
        for k, v in ratios.items()
    }
    loss = (
        {}
        if "pe" in ratios
        else {"valuation.pe_ttm": "mẫu số âm hoặc bằng 0, chỉ số không có ý nghĩa"}
    )
    return HoldingFigures(
        ticker=ticker,
        value=Decimal(value) if value is not None else None,
        metrics=metrics,
        has_statements=bool(ratios),
        missing_reasons=loss,
    )


def test_portfolio_ratios_are_value_weighted_and_say_what_they_cover() -> None:
    holdings = [
        figures("AAA", 600, pe="10", pb="2", roe="0.2"),
        figures("BBB", 400, pe="20", pb="1", roe="0.1"),
        figures("CCC", 500, pb="0.5", roe="-0.05"),  # loss-making: no P/E
        figures("DDD", None, pe="8", pb="1", roe="0.1"),  # no close
        figures("EEE", 100),  # no statements
    ]
    pe, pb, roe = aggregate(holdings)

    assert pe.metric_id == "portfolio.pe_weighted"
    assert pe.value == Decimal("12.5")  # 1000 / (600/10 + 400/20), not (10 + 20) / 2
    assert (pe.included, pe.coverage_pct) == (["AAA", "BBB"], 62.5)
    assert [(e.ticker, e.reason) for e in pe.excluded] == [
        ("CCC", "lỗ 4 quý gần nhất (EPS ≤ 0)"),
        ("DDD", "chưa có giá"),
        ("EEE", "chưa có BCTC đã bóc tách"),
    ]
    assert pe.sources[0].kind == "computed"
    assert pe.sources[0].input_fact_ids == [
        "AAA-valuation.pe_ttm-2025FY",
        "BBB-valuation.pe_ttm-2025FY",
    ]
    assert any("Chưa có giá của DDD" in n for n in pe.notes)

    assert pb.value == Decimal("0.88")  # 1500 / (300 + 400 + 1000)
    assert pb.included == ["AAA", "BBB", "CCC"]
    assert roe.value == Decimal("0.09")  # (120 + 40 − 25) / 1500: a negative ROE counts
    assert roe.unit is Unit.RATIO

    [none, *_] = aggregate([figures("EEE", 100)])
    assert (none.value, none.included, none.coverage_pct) == (None, [], None)


# ---------------------------------------------------------------------- API


async def _ledger(client: httpx.AsyncClient) -> str:
    pid = await _portfolio(client)
    for fields in (
        {
            "kind": "opening",
            "trade_date": "2026-01-05",
            "ticker": "ABC",
            "quantity": 1000,
            "price": "30000",
        },
        {
            "kind": "buy",
            "trade_date": "2026-02-03",
            "ticker": "ABC",
            "quantity": 500,
            "price": "36000",
            "fee": "27000",
        },
    ):
        assert (await _add(client, pid, **fields)).status_code == 201
    return pid


async def _performance(client: httpx.AsyncClient, pid: str, **params: Any) -> PerformanceView:
    response = await client.get(f"/v1/portfolios/{pid}/performance", params=params)
    assert response.status_code == 200, response.text
    return PerformanceView.model_validate(response.json())


async def test_performance_fetches_history_only_when_asked(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    provider = FakeProvider()
    runtime.market_provider = provider
    pid = await _ledger(client)

    cached = await _performance(client, pid)
    assert (cached.points, provider.calls) == ([], [])

    view = await _performance(client, pid, refresh=True)
    # from the start of the quarter before the first trade, never a trade's own date
    assert [(kind, str(start)) for kind, start, _ in provider.calls] == [("prices", "2025-10-01")]
    assert str(view.start) == "2026-01-05"
    assert str(view.nav_end) == "60000000"
    assert str(view.profit) == str(60_000_000 - 40_000_000 - 18_027_000)
    assert view.twr_pct == round((60_000_000 / 58_027_000 - 1) * 100, 2)
    assert view.xirr_pct is not None

    calls = len(provider.calls)
    ranged = await _performance(client, pid, **{"from": "2026-02-03"})
    assert len(provider.calls) == calls  # the cache is enough
    assert (str(ranged.start), str(ranged.nav_start)) == ("2026-02-03", "40000000")
    assert ranged.twr_pct == view.twr_pct

    assert (await client.get(f"/v1/portfolios/{PID}/performance")).status_code == 404


async def test_performance_without_market_data_says_why(client: httpx.AsyncClient) -> None:
    pid = await _ledger(client)
    view = await _performance(client, pid, refresh=True)
    assert view.notes[0] == NO_MARKET
    assert view.points == []
    assert view.missing_prices == ["ABC"]


async def test_the_company_screen_sees_each_portfolios_position(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    runtime.market_provider = FakeProvider()
    pid = await _ledger(client)
    other = await _portfolio(client, "Đã bán")
    await _add(
        client, other, kind="buy", trade_date="2026-01-05", ticker="ABC", quantity=10, price="30000"
    )
    await _add(
        client,
        other,
        kind="sell",
        trade_date="2026-01-06",
        ticker="ABC",
        quantity=10,
        price="31000",
    )

    unpriced = (await client.get("/v1/portfolios/positions/ABC")).json()
    assert [(p["portfolio_id"], p["quantity"], p["market_value"]) for p in unpriced] == [
        (pid, 1500, None)
    ]

    await client.get(f"/v1/portfolios/{pid}", params={"refresh": True})
    [position] = (await client.get("/v1/portfolios/positions/ABC")).json()
    assert (position["portfolio_name"], position["avg_cost"]) == ("DNSE", "32018")
    assert (position["market_value"], position["unrealized_pl"]) == ("60000000", "11973000")
    assert (await client.get("/v1/portfolios/positions/XYZ")).json() == []
    assert (await client.get("/v1/portfolios/positions/ab")).status_code == 422
