"""Market-data interface. First implementation (Phase 2): ``vnstock`` with KBS, then VCI.

Every returned object carries an :class:`ApiSource` (provider, dataset, upstream, fetch time) so
the agent can cite it. Missing data is returned as ``status="missing"`` facts, never invented.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal, Protocol, runtime_checkable

from spinx_backend.contracts.common import Ticker
from spinx_backend.contracts.financials import FinancialStatement, ReportScope, StatementType
from spinx_backend.contracts.market import CompanyProfile, PriceBarEOD

StatementFrequency = Literal["quarter", "year"]


class MarketDataError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@runtime_checkable
class MarketDataProvider(Protocol):
    @property
    def name(self) -> str: ...

    async def get_company_profile(self, ticker: Ticker) -> CompanyProfile: ...

    async def get_price_history(
        self, ticker: Ticker, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]: ...

    async def get_financial_statements(
        self,
        ticker: Ticker,
        statement_type: StatementType,
        frequency: StatementFrequency,
        scope: ReportScope = ReportScope.CONSOLIDATED,
    ) -> list[FinancialStatement]: ...
