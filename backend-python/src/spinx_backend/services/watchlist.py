"""Watchlist rows for the home screen, built from what is stored locally.

Without ``refresh`` nothing goes over the network: the row shows the cached profile and the
latest stored close. With ``refresh`` the profile (subject to its TTL) and the last two weeks of
prices are fetched first, when a market data key is configured.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal
from typing import TYPE_CHECKING

import structlog

from spinx_backend.analytics.engine import compute_metrics, period_order
from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.services.analytics import PRICE_LOOKBACK
from spinx_contracts.analytics import Metric
from spinx_contracts.financials import FinancialFact, ReportScope
from spinx_contracts.market import PriceBarEOD
from spinx_contracts.report import ReportSummary
from spinx_contracts.watchlist import LastClose, WatchlistItem

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime

log = structlog.get_logger(__name__)

KEY_METRICS: tuple[str, ...] = (
    "valuation.pe_ttm",
    "valuation.pb",
    "profitability.roe_ttm",
    "profitability.roa_ttm",
    "growth.revenue_yoy",
    "growth.net_profit_yoy",
    "leverage.debt_to_equity",
)


def last_close(bars_newest_first: list[PriceBarEOD]) -> LastClose | None:
    if not bars_newest_first:
        return None
    latest = bars_newest_first[0]
    previous = bars_newest_first[1] if len(bars_newest_first) > 1 else None
    change: float | None = None
    if previous is not None and previous.close > 0:
        change = float(round((latest.close / previous.close - Decimal(1)) * 100, 2))
    sources = list(latest.sources) + (list(previous.sources) if previous else [])
    return LastClose(
        date=latest.date,
        close=latest.close,
        previous_close=previous.close if previous else None,
        change_pct=change,
        sources=sources,
    )


def latest_key_metrics(metrics: list[Metric]) -> list[Metric]:
    """Most recent period with a value for each key metric (a missing one is left out)."""
    chosen: dict[str, Metric] = {}
    for metric in metrics:
        if metric.metric_id not in KEY_METRICS or metric.value is None:
            continue
        current = chosen.get(metric.metric_id)
        if current is None or period_order(metric.period) > period_order(current.period):
            chosen[metric.metric_id] = metric
    return [chosen[mid] for mid in KEY_METRICS if mid in chosen]


def _facts(runtime: Runtime, ticker: str) -> dict[tuple[str, str], FinancialFact]:
    db = runtime.database()
    return db.best_facts(ticker, ReportScope.CONSOLIDATED) or db.best_facts(
        ticker, ReportScope.SEPARATE
    )


async def _refresh(runtime: Runtime, ticker: str, notes: list[str]) -> None:
    market = runtime.market()
    today = dt.date.today()
    try:
        await market.profile(ticker)
        await market.prices(ticker, today - PRICE_LOOKBACK, today)
    except MarketDataError as exc:
        log.info("watchlist_refresh_failed", ticker=ticker, error=str(exc))
        notes.append(f"Không cập nhật được dữ liệu thị trường: {exc}")


async def build_item(
    runtime: Runtime, ticker: str, added_at: dt.datetime, *, refresh: bool
) -> WatchlistItem:
    db = runtime.database()
    notes: list[str] = []
    configured = runtime.provider().configured
    if refresh and (configured or runtime.market().available):  # a team server may have it
        await _refresh(runtime, ticker, notes)

    cached_profile = db.profile(ticker)
    profile = cached_profile[0] if cached_profile else None
    latest_bars = db.latest_prices(ticker, 2)
    if not latest_bars:
        notes.append(
            "Chưa có dữ liệu giá."
            + ("" if configured else " Nhập API key DNSE trong Cài đặt để lấy giá đóng cửa.")
        )

    facts = _facts(runtime, ticker)
    today = dt.date.today()
    window = db.prices(ticker, today - PRICE_LOOKBACK, today)
    result = await asyncio.to_thread(
        compute_metrics,
        ticker,
        facts,
        prices=window or None,
        price_error=None if window else "chưa có giá đóng cửa trong 14 ngày gần nhất",
    )
    periods = sorted({period for _, period in facts}, key=period_order)
    if not facts:
        notes.append("Chưa có BCTC đã bóc tách: nạp tài liệu ở mục Tài liệu.")

    reports = db.list_reports(ticker)
    return WatchlistItem(
        ticker=ticker,
        added_at=added_at,
        name_vi=profile.name_vi if profile else None,
        exchange=profile.exchange if profile else None,
        industry=profile.industry if profile else None,
        last_close=last_close(latest_bars),
        key_metrics=latest_key_metrics(result.metrics),
        latest_period=periods[-1] if periods else None,
        document_count=len(db.list_documents(ticker)),
        latest_report=ReportSummary.of(reports[0]) if reports else None,
        notes=notes,
    )


async def watchlist_items(runtime: Runtime, *, refresh: bool = False) -> list[WatchlistItem]:
    return [
        await build_item(runtime, ticker, added_at, refresh=refresh)
        for ticker, added_at in runtime.database().watchlist()
    ]
