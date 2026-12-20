"""The team server as a market-data cache, between the local database and the provider (DNSE).

:class:`TeamMarket` is what :class:`spinx_backend.services.market.MarketService` sees when the
user signed in (docs/team-server.md §3.3):

- reads ask the server for what the local cache lacks; they never raise, so a server that is down
  or refuses costs nothing but the provider call that would have been made anyway;
- what the provider returned is queued (``team_outbox``) and uploaded by the session's worker, when
  ``upload_market`` is on, the server shares market data and the account may upload.

What comes back is checked again here: the ticker, the dates asked for, and the provider.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import structlog

from spinx_backend.team.client import (
    TeamAuthError,
    TeamError,
    TeamIncompatibleError,
    TeamRejectedError,
    TeamUnavailableError,
)
from spinx_backend.team.store import MARKET_KINDS, OutboxItem, OutboxKind
from spinx_contracts.common import ApiSource, SourceRef
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_contracts.team import ProfileUpload, TeamRole

if TYPE_CHECKING:
    from spinx_backend.team.service import TeamService

log = structlog.get_logger(__name__)

#: Sessions per upload request (the server takes up to MAX_MARKET_ROWS within its 5 MB limit).
ROWS_PER_REQUEST = 1_000


def source_provider(sources: list[SourceRef]) -> str | None:
    """The one provider every source of a row names (as the server checks), else None."""
    providers = {s.provider for s in sources if isinstance(s, ApiSource)}
    if len(providers) != 1 or not all(isinstance(s, ApiSource) for s in sources):
        return None
    return providers.pop()


def range_id(ticker: str, start: dt.date, end: dt.date) -> str:
    return f"{ticker}:{start.isoformat()}:{end.isoformat()}"


def parse_range_id(object_id: str) -> tuple[str, dt.date, dt.date]:
    ticker, start, end = object_id.split(":")
    return ticker, dt.date.fromisoformat(start), dt.date.fromisoformat(end)


class TeamMarket:
    def __init__(self, service: TeamService) -> None:
        self._service = service

    @property
    def available(self) -> bool:
        """The server may have market data: the session works and the server did not switch
        market data off."""
        return self._service.usable and self._service.market_shared is not False

    def _may_upload(self) -> bool:
        service = self._service
        user = service.user
        return (
            service.settings.upload_market
            and self.available
            and (user is None or user.role is not TeamRole.READER)
        )

    def _failed(self, exc: TeamError, what: str) -> None:
        if isinstance(exc, TeamRejectedError) and exc.status == 403:
            self.switched_off()
        elif isinstance(exc, (TeamUnavailableError, TeamAuthError, TeamIncompatibleError)):
            self._service.note(exc)
        else:
            log.warning("team_market_read_refused", what=what, error=exc.message)

    def switched_off(self) -> None:
        """The server refused market data (switched off): stop asking and drop the queue."""
        self._service.market_shared = False
        self._service.store.drop(MARKET_KINDS)

    # ------------------------------------------------------------------ reads

    async def prices(
        self, ticker: str, provider: str, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]:
        if not self.available:
            return []
        try:
            bars = await self._service.client.market_eod(ticker, provider, start, end)
        except TeamError as exc:
            self._failed(exc, "eod")
            return []
        self._service.note_ok()
        return [
            b
            for b in bars
            if b.ticker == ticker
            and start <= b.date <= end
            and source_provider(b.sources) == provider
        ]

    async def foreign(
        self, ticker: str, provider: str, start: dt.date, end: dt.date
    ) -> list[ForeignTradingDay]:
        if not self.available:
            return []
        try:
            days = await self._service.client.market_foreign(ticker, provider, start, end)
        except TeamError as exc:
            self._failed(exc, "foreign")
            return []
        self._service.note_ok()
        return [
            d
            for d in days
            if d.ticker == ticker
            and start <= d.date <= end
            and source_provider(d.sources) == provider
        ]

    async def profile(self, ticker: str) -> tuple[CompanyProfile, dt.datetime] | None:
        if not self.available:
            return None
        try:
            found = await self._service.client.market_profile(ticker)
        except TeamError as exc:
            self._failed(exc, "profile")
            return None
        self._service.note_ok()
        if found is None or found.profile.ticker != ticker or found.fetched_at.tzinfo is None:
            return None
        return found.profile, found.fetched_at

    # ------------------------------------------------------------------ uploads

    def _queue(self, kind: OutboxKind, object_id: str) -> None:
        if not self._may_upload():
            return
        self._service.store.enqueue(kind, [object_id])
        self._service.wake()

    def share_prices(self, ticker: str, start: dt.date, end: dt.date) -> None:
        self._queue(OutboxKind.EOD, range_id(ticker, start, end))

    def share_foreign(self, ticker: str, start: dt.date, end: dt.date) -> None:
        self._queue(OutboxKind.FOREIGN, range_id(ticker, start, end))

    def share_profile(self, ticker: str) -> None:
        self._queue(OutboxKind.PROFILE, ticker)


async def upload_market_item(service: TeamService, item: OutboxItem) -> None:
    """Send what the local cache holds for a queued item (what the provider returned: the team
    server's own data only fills dates the cache lacked, and sending it back changes nothing)."""
    db = service.runtime.database()
    client = service.client
    if item.kind is OutboxKind.PROFILE:
        cached = db.profile(item.object_id)
        if cached is not None and source_provider(cached[0].sources) is not None:
            await client.put_market_profile(
                item.object_id, ProfileUpload(profile=cached[0], fetched_at=cached[1])
            )
        return
    ticker, start, end = parse_range_id(item.object_id)
    if item.kind is OutboxKind.EOD:
        bars = [b for b in db.prices(ticker, start, end) if source_provider(b.sources)]
        for i in range(0, len(bars), ROWS_PER_REQUEST):
            await client.put_market_eod(ticker, bars[i : i + ROWS_PER_REQUEST])
    elif item.kind is OutboxKind.FOREIGN:
        days = [d for d in db.foreign(ticker, start, end) if source_provider(d.sources)]
        for i in range(0, len(days), ROWS_PER_REQUEST):
            await client.put_market_foreign(ticker, days[i : i + ROWS_PER_REQUEST])
