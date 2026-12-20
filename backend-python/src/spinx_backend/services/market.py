"""Market data, cache-first: SQLite holds what was fetched; the provider is called for the rest.

End-of-day only: a trading day is considered final after 15:30 Vietnam time. Today's bar is
fetched (and re-fetched) only after that.

Signed in to a team server that shares market data, the server sits between the local cache and
the provider (ADR 0011, docs/team-server.md §3.3): what the cache lacks is asked from the server
first, the provider is called only for what is still missing, and what the provider returned is
queued for upload. Without a sign-in (``team is None``) every step below is exactly the local one.
"""

from __future__ import annotations

import datetime as dt
from typing import Protocol

from spinx_backend.providers.market.base import MarketDataProvider
from spinx_backend.storage.db import Database
from spinx_contracts.market import (
    SESSION_CLOSE,
    VN_TZ,
    CompanyProfile,
    ForeignTradingDay,
    PriceBarEOD,
    last_final_session,
)

__all__ = [
    "PROFILE_TTL",
    "SESSION_CLOSE",
    "VN_TZ",
    "MarketBridge",
    "MarketService",
    "last_final_session",
]

PROFILE_TTL = dt.timedelta(days=7)


def _trading_days(start: dt.date, end: dt.date) -> int:
    days = 0
    day = start
    while day <= end:
        days += day.weekday() < 5
        day += dt.timedelta(days=1)
    return days


class MarketBridge(Protocol):
    """The team server as a market-data cache (``spinx_backend.team.market.TeamMarket``).
    Reads never raise: a server that is down or refuses gives nothing and the provider is used."""

    @property
    def available(self) -> bool: ...

    async def prices(
        self, ticker: str, provider: str, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]: ...

    async def foreign(
        self, ticker: str, provider: str, start: dt.date, end: dt.date
    ) -> list[ForeignTradingDay]: ...

    async def profile(self, ticker: str) -> tuple[CompanyProfile, dt.datetime] | None: ...

    def share_prices(self, ticker: str, start: dt.date, end: dt.date) -> None: ...

    def share_foreign(self, ticker: str, start: dt.date, end: dt.date) -> None: ...

    def share_profile(self, ticker: str) -> None: ...


class MarketService:
    def __init__(
        self,
        db: Database,
        provider: MarketDataProvider,
        *,
        now: dt.datetime | None = None,
        team: MarketBridge | None = None,
    ) -> None:
        self._db = db
        self._provider = provider
        self._now = now
        self._team = team

    @property
    def provider_name(self) -> str:
        return self._provider.name

    @property
    def available(self) -> bool:
        """Whether market data can be had at all: the provider's key, or a team server that
        shares what members fetched. Without a sign-in this is the provider's ``configured``."""
        return self._provider.configured or (self._team is not None and self._team.available)

    def _clock(self) -> dt.datetime:
        return self._now or dt.datetime.now(dt.UTC)

    def _team_only(self) -> bool:
        """Signed in without a provider key: what the cache and the server hold is all there is."""
        return self._team is not None and not self._provider.configured

    def _ask_team(self, refresh: bool) -> bool:
        """A refresh means "from the provider", unless there is no key to call it with."""
        return self._team is not None and (not refresh or not self._provider.configured)

    async def prices(
        self, ticker: str, start: dt.date, end: dt.date, *, refresh: bool = False
    ) -> list[PriceBarEOD]:
        end = min(end, last_final_session(self._clock()))
        if end < start:
            return []
        cached = self._db.prices(ticker, start, end)

        def plan() -> dt.date | None:
            """Where a fetch starts, or None when the cache is good enough."""
            have = {b.date for b in cached}
            # holidays leave gaps, so fetch only when the cache is clearly short or stale at the end
            stale_tail = not cached or cached[-1].date < end - dt.timedelta(days=4)
            short = len(have) < 0.85 * _trading_days(start, end)
            if not (refresh or stale_tail or short):
                return None
            return start if (refresh or short or not cached) else cached[-1].date

        fetch_from = plan()
        if fetch_from is not None and self._team is not None and self._ask_team(refresh):
            shared = await self._team.prices(ticker, self._provider.name, fetch_from, end)
            if shared:
                self._db.add_missing_prices(shared)
                cached = self._db.prices(ticker, start, end)
                fetch_from = plan()
        if fetch_from is not None:
            if self._team_only() and cached:
                return cached
            fresh = await self._provider.get_price_history(ticker, fetch_from, end)
            self._db.upsert_prices(fresh)
            if fresh and self._team is not None:
                self._team.share_prices(ticker, fresh[0].date, fresh[-1].date)
            cached = self._db.prices(ticker, start, end)
        return cached

    async def foreign(
        self, ticker: str, start: dt.date, end: dt.date, *, refresh: bool = False
    ) -> list[ForeignTradingDay]:
        end = min(end, last_final_session(self._clock()))
        if end < start:
            return []
        cached = self._db.foreign(ticker, start, end)

        def plan() -> dt.date | None:
            if not (refresh or not cached or cached[-1].date < end):
                return None
            fetch_from = (
                start if (refresh or not cached) else cached[-1].date + dt.timedelta(days=1)
            )
            return fetch_from if fetch_from <= end else None

        fetch_from = plan()
        if fetch_from is not None and self._team is not None and self._ask_team(refresh):
            shared = await self._team.foreign(ticker, self._provider.name, fetch_from, end)
            if shared:
                self._db.add_missing_foreign(shared)
                cached = self._db.foreign(ticker, start, end)
                fetch_from = plan()
        if fetch_from is not None:
            if self._team_only() and cached:
                return cached
            fresh = await self._provider.get_foreign_trading(ticker, fetch_from, end)
            self._db.upsert_foreign(fresh)
            if fresh and self._team is not None:
                self._team.share_foreign(ticker, fresh[0].date, fresh[-1].date)
            cached = self._db.foreign(ticker, start, end)
        return cached

    async def profile(self, ticker: str, *, refresh: bool = False) -> CompanyProfile:
        cached = self._db.profile(ticker)
        if cached and not refresh and self._clock() - cached[1] < PROFILE_TTL:
            return cached[0]
        if self._team is not None and self._ask_team(refresh):
            shared = await self._team.profile(ticker)
            if shared is not None and (cached is None or shared[1] > cached[1]):
                self._db.save_profile(*shared)
                cached = shared
                if self._clock() - shared[1] < PROFILE_TTL:
                    return shared[0]
        if self._team_only() and cached:
            return cached[0]
        profile = await self._provider.get_company_profile(ticker)
        self._db.save_profile(profile, self._clock())
        if self._team is not None:
            self._team.share_profile(ticker)
        return profile
