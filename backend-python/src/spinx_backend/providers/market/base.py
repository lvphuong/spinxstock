"""Market-data interface: end-of-day prices, company identity and foreign-investor flows.

The first implementation calls the DNSE OpenAPI directly (``providers/market/dnse.py``) with the
user's own key. Financial statements do not come from here: they are extracted from the
companies' published reports (``documents/``), with page-level citations.

Every returned object carries an :class:`ApiSource` (provider, dataset, upstream, fetch time) so
the agent can cite it. Nothing is invented: an unknown value is ``None``.
"""

from __future__ import annotations

import datetime as dt
from typing import Protocol, runtime_checkable

from spinx_backend.contracts.common import Ticker
from spinx_backend.contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD


class MarketDataError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False, code: str | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.code = code


class MarketDataNotConfiguredError(MarketDataError):
    """The provider needs credentials the user has not entered yet."""


@runtime_checkable
class MarketDataProvider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def configured(self) -> bool: ...

    async def get_company_profile(self, ticker: Ticker) -> CompanyProfile: ...

    async def get_price_history(
        self, ticker: Ticker, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]: ...

    async def get_foreign_trading(
        self, ticker: Ticker, start: dt.date, end: dt.date
    ) -> list[ForeignTradingDay]: ...
