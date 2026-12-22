"""Watchlist rows for the home screen, built from what is stored locally.

Without ``refresh`` nothing goes over the network: the row shows the cached profile and the
latest stored close. With ``refresh`` the profile (subject to its TTL) and the last two weeks of
prices are fetched first, when a market data key is configured.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from spinx_backend.services.ticker_snapshot import can_refresh, refresh_market, ticker_snapshot
from spinx_contracts.report import ReportSummary
from spinx_contracts.watchlist import WatchlistItem

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime


async def build_item(
    runtime: Runtime, ticker: str, added_at: dt.datetime, *, refresh: bool
) -> WatchlistItem:
    notes: list[str] = []
    if refresh and can_refresh(runtime):  # a team server may have it
        await refresh_market(runtime, ticker, notes)
    snapshot = await ticker_snapshot(runtime, ticker)
    reports = runtime.database().list_reports(ticker)
    return WatchlistItem(
        ticker=ticker,
        added_at=added_at,
        name_vi=snapshot.name_vi,
        exchange=snapshot.exchange,
        industry=snapshot.industry,
        last_close=snapshot.last_close,
        key_metrics=snapshot.key_metrics,
        latest_period=snapshot.latest_period,
        document_count=snapshot.document_count,
        latest_report=ReportSummary.of(reports[0]) if reports else None,
        notes=notes + snapshot.notes,
    )


async def watchlist_items(runtime: Runtime, *, refresh: bool = False) -> list[WatchlistItem]:
    return [
        await build_item(runtime, ticker, added_at, refresh=refresh)
        for ticker, added_at in runtime.database().watchlist()
    ]
