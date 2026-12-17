"""Market data, cache-first: SQLite holds what was fetched; the provider is called for the rest.

End-of-day only: a trading day is considered final after 15:30 Vietnam time. Today's bar is
fetched (and re-fetched) only after that.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from spinx_backend.contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_backend.providers.market.base import MarketDataProvider
from spinx_backend.storage.db import Database

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SESSION_CLOSE = dt.time(15, 30)
PROFILE_TTL = dt.timedelta(days=7)


def last_final_session(now: dt.datetime) -> dt.date:
    """The latest date whose end-of-day data is final (weekends roll back to Friday)."""
    local = now.astimezone(VN_TZ)
    day = local.date() if local.time() >= SESSION_CLOSE else local.date() - dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day


def _trading_days(start: dt.date, end: dt.date) -> int:
    days = 0
    day = start
    while day <= end:
        days += day.weekday() < 5
        day += dt.timedelta(days=1)
    return days


class MarketService:
    def __init__(
        self,
        db: Database,
        provider: MarketDataProvider,
        *,
        now: dt.datetime | None = None,
    ) -> None:
        self._db = db
        self._provider = provider
        self._now = now

    @property
    def provider_name(self) -> str:
        return self._provider.name

    def _clock(self) -> dt.datetime:
        return self._now or dt.datetime.now(dt.UTC)

    async def prices(
        self, ticker: str, start: dt.date, end: dt.date, *, refresh: bool = False
    ) -> list[PriceBarEOD]:
        end = min(end, last_final_session(self._clock()))
        if end < start:
            return []
        cached = self._db.prices(ticker, start, end)
        have = {b.date for b in cached}
        # holidays leave gaps, so fetch only when the cache is clearly short or stale at the end
        stale_tail = not cached or cached[-1].date < end - dt.timedelta(days=4)
        short = len(have) < 0.85 * _trading_days(start, end)
        if refresh or stale_tail or short:
            fetch_from = start if (refresh or short or not cached) else cached[-1].date
            fresh = await self._provider.get_price_history(ticker, fetch_from, end)
            self._db.upsert_prices(fresh)
            cached = self._db.prices(ticker, start, end)
        return cached

    async def foreign(
        self, ticker: str, start: dt.date, end: dt.date, *, refresh: bool = False
    ) -> list[ForeignTradingDay]:
        end = min(end, last_final_session(self._clock()))
        if end < start:
            return []
        cached = self._db.foreign(ticker, start, end)
        if refresh or not cached or cached[-1].date < end:
            fetch_from = (
                start if (refresh or not cached) else cached[-1].date + dt.timedelta(days=1)
            )
            if fetch_from <= end:
                self._db.upsert_foreign(
                    await self._provider.get_foreign_trading(ticker, fetch_from, end)
                )
            cached = self._db.foreign(ticker, start, end)
        return cached

    async def profile(self, ticker: str, *, refresh: bool = False) -> CompanyProfile:
        cached = self._db.profile(ticker)
        if cached and not refresh and self._clock() - cached[1] < PROFILE_TTL:
            return cached[0]
        profile = await self._provider.get_company_profile(ticker)
        self._db.save_profile(profile, self._clock())
        return profile
