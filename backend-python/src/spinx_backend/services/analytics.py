"""Metrics for one ticker from the stored facts plus, for valuation, the latest close."""

from __future__ import annotations

import datetime as dt

from spinx_backend.analytics.engine import AnalyticsResult, compute_metrics
from spinx_backend.contracts.financials import ReportScope
from spinx_backend.contracts.market import PriceBarEOD
from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.services.market import MarketService
from spinx_backend.storage.db import Database

PRICE_LOOKBACK = dt.timedelta(days=14)


async def metrics_for(
    db: Database,
    market: MarketService,
    ticker: str,
    scope: ReportScope = ReportScope.CONSOLIDATED,
    *,
    valuation: bool = True,
) -> AnalyticsResult:
    facts = db.best_facts(ticker, scope)
    prices: list[PriceBarEOD] | None = None
    price_error: str | None = None
    if valuation:
        today = dt.date.today()
        try:
            prices = await market.prices(ticker, today - PRICE_LOOKBACK, today)
        except MarketDataError as exc:
            prices = db.prices(ticker, today - PRICE_LOOKBACK, today)
            price_error = f"không lấy được giá đóng cửa ({exc})"
        if not prices:
            price_error = price_error or "chưa có giá đóng cửa trong 14 ngày gần nhất"
    return compute_metrics(ticker, facts, prices=prices or None, price_error=price_error)
