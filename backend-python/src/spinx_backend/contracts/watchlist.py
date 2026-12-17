"""Watchlist: the tickers the user follows, with a cached snapshot for the home screen."""

from __future__ import annotations

import datetime as dt

from pydantic import Field

from spinx_backend.contracts.analytics import Metric
from spinx_backend.contracts.common import (
    ContractModel,
    DecimalStr,
    Exchange,
    PeriodId,
    SourceRef,
    Ticker,
)
from spinx_backend.contracts.report import ReportSummary


class LastClose(ContractModel):
    """Latest stored end-of-day close (no intraday data)."""

    date: dt.date
    close: DecimalStr = Field(description="Giá đóng cửa, VND.")
    previous_close: DecimalStr | None = None
    change_pct: float | None = Field(
        default=None, description="(close / previous_close - 1) × 100; null nếu thiếu phiên trước."
    )
    sources: list[SourceRef] = Field(min_length=1)


class WatchlistItem(ContractModel):
    ticker: Ticker
    added_at: dt.datetime
    name_vi: str | None = None
    exchange: Exchange | None = None
    industry: str | None = None
    last_close: LastClose | None = None
    key_metrics: list[Metric] = Field(
        default_factory=list,
        description="Giá trị kỳ gần nhất của P/E, P/B, ROE, ROA, tăng trưởng doanh thu/LNST, D/E.",
    )
    latest_period: PeriodId | None = None
    document_count: int = Field(default=0, ge=0)
    latest_report: ReportSummary | None = None
    notes: list[str] = Field(default_factory=list)
