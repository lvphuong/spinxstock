"""What the app knows about one ticker, from local storage: profile, latest close, key metrics.

Shared by the watchlist and the portfolio. :func:`refresh_market` is the only part that goes
over the network, and only when the caller asks for it: the market service decides where from
(the DNSE key, or the team server when signed in).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING

import structlog

from spinx_backend.analytics.engine import compute_metrics, period_order
from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.services.analytics import PRICE_LOOKBACK
from spinx_contracts.analytics import Metric
from spinx_contracts.common import Exchange
from spinx_contracts.financials import FinancialFact, ReportScope
from spinx_contracts.market import PriceBarEOD
from spinx_contracts.watchlist import LastClose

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


def missing_key_metrics(metrics: list[Metric]) -> dict[str, str]:
    """Why each key metric without any value is missing, from the newest period's note."""
    have = {m.metric_id for m in metrics if m.value is not None}
    newest: dict[str, Metric] = {}
    for metric in metrics:
        if metric.metric_id not in KEY_METRICS or metric.metric_id in have:
            continue
        current = newest.get(metric.metric_id)
        if current is None or period_order(metric.period) > period_order(current.period):
            newest[metric.metric_id] = metric
    reasons: dict[str, str] = {}
    for mid, metric in newest.items():
        note = next((n for n in metric.notes if n.startswith("Chưa có dữ liệu:")), "")
        reasons[mid] = note.removeprefix("Chưa có dữ liệu:").strip().rstrip(".")
    return reasons


def stored_facts(runtime: Runtime, ticker: str) -> dict[tuple[str, str], FinancialFact]:
    db = runtime.database()
    return db.best_facts(ticker, ReportScope.CONSOLIDATED) or db.best_facts(
        ticker, ReportScope.SEPARATE
    )


def can_refresh(runtime: Runtime) -> bool:
    """A market data key, or a team server that shares what members fetched."""
    return runtime.provider().configured or runtime.market().available


async def refresh_market(runtime: Runtime, ticker: str, notes: list[str]) -> None:
    """Fetch the profile (subject to its TTL) and the last two weeks of closes."""
    market = runtime.market()
    today = dt.date.today()
    try:
        await market.profile(ticker)
        await market.prices(ticker, today - PRICE_LOOKBACK, today)
    except MarketDataError as exc:
        log.info("market_refresh_failed", ticker=ticker, error=str(exc))
        notes.append(f"Không cập nhật được dữ liệu thị trường: {exc}")


@dataclass(slots=True)
class TickerSnapshot:
    ticker: str
    name_vi: str | None
    exchange: Exchange | None
    industry: str | None
    last_close: LastClose | None
    key_metrics: list[Metric]
    latest_period: str | None
    document_count: int
    notes: list[str] = field(default_factory=list)
    has_statements: bool = False
    missing_reasons: dict[str, str] = field(default_factory=dict)


async def ticker_snapshot(runtime: Runtime, ticker: str) -> TickerSnapshot:
    """Everything from local storage only: no network."""
    db = runtime.database()
    notes: list[str] = []
    cached_profile = db.profile(ticker)
    profile = cached_profile[0] if cached_profile else None
    latest_bars = db.latest_prices(ticker, 2)
    if not latest_bars:
        configured = runtime.provider().configured
        notes.append(
            "Chưa có dữ liệu giá."
            + ("" if configured else " Nhập API key DNSE trong Cài đặt để lấy giá đóng cửa.")
        )

    facts = stored_facts(runtime, ticker)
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
    return TickerSnapshot(
        ticker=ticker,
        name_vi=profile.name_vi if profile else None,
        exchange=profile.exchange if profile else None,
        industry=profile.industry if profile else None,
        last_close=last_close(latest_bars),
        key_metrics=latest_key_metrics(result.metrics),
        latest_period=periods[-1] if periods else None,
        document_count=len(db.list_documents(ticker)),
        notes=notes,
        has_statements=bool(facts),
        missing_reasons=missing_key_metrics(result.metrics),
    )
