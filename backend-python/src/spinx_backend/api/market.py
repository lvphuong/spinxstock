"""End-of-day market data (cache-first, DNSE OpenAPI with the user's key)."""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Query

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.common import ErrorCode, Ticker
from spinx_backend.contracts.market import (
    CompanyProfile,
    ForeignTradingDay,
    MarketStatus,
    PriceBarEOD,
)
from spinx_backend.errors import ApiError
from spinx_backend.providers.market.base import MarketDataError, MarketDataNotConfiguredError

router = APIRouter(prefix="/v1/market", tags=["market"])
MAX_PRICE_DAYS = 366 * 10
MAX_FOREIGN_DAYS = 120


def market_error(exc: MarketDataError) -> ApiError:
    if isinstance(exc, MarketDataNotConfiguredError):
        return ApiError(409, ErrorCode.PROVIDER_UNAVAILABLE, str(exc))
    if exc.code == "OA-429" or "Rate Limit" in str(exc):
        return ApiError(429, ErrorCode.RATE_LIMITED, str(exc), retryable=True)
    return ApiError(502, ErrorCode.PROVIDER_UNAVAILABLE, str(exc), retryable=exc.retryable)


def _window(
    start: dt.date | None, end: dt.date | None, default_days: int, max_days: int
) -> tuple[dt.date, dt.date]:
    end = end or dt.date.today()
    start = start or end - dt.timedelta(days=default_days)
    if start > end:
        raise ApiError(400, ErrorCode.VALIDATION_ERROR, "Ngày bắt đầu sau ngày kết thúc")
    if (end - start).days > max_days:
        raise ApiError(400, ErrorCode.VALIDATION_ERROR, f"Khoảng thời gian tối đa {max_days} ngày")
    return start, end


@router.get("/status", response_model=MarketStatus)
async def market_status(runtime: RuntimeDep) -> MarketStatus:
    provider = runtime.provider()
    return MarketStatus(
        provider=provider.name,
        configured=provider.configured,
        message=None if provider.configured else "Chưa nhập API key/secret DNSE trong Cài đặt.",
    )


@router.get("/{ticker}/profile", response_model=CompanyProfile)
async def get_profile(
    ticker: Ticker, runtime: RuntimeDep, refresh: Annotated[bool, Query()] = False
) -> CompanyProfile:
    try:
        return await runtime.market().profile(ticker, refresh=refresh)
    except MarketDataError as exc:
        raise market_error(exc) from exc


@router.get("/{ticker}/prices", response_model=list[PriceBarEOD])
async def get_prices(
    ticker: Ticker,
    runtime: RuntimeDep,
    start: Annotated[dt.date | None, Query()] = None,
    end: Annotated[dt.date | None, Query()] = None,
    refresh: Annotated[bool, Query()] = False,
) -> list[PriceBarEOD]:
    start, end = _window(start, end, runtime.settings.market.history_days, MAX_PRICE_DAYS)
    try:
        return await runtime.market().prices(ticker, start, end, refresh=refresh)
    except MarketDataError as exc:
        raise market_error(exc) from exc


@router.get("/{ticker}/foreign", response_model=list[ForeignTradingDay])
async def get_foreign(
    ticker: Ticker,
    runtime: RuntimeDep,
    start: Annotated[dt.date | None, Query()] = None,
    end: Annotated[dt.date | None, Query()] = None,
    refresh: Annotated[bool, Query()] = False,
) -> list[ForeignTradingDay]:
    start, end = _window(start, end, 30, MAX_FOREIGN_DAYS)
    try:
        return await runtime.market().foreign(ticker, start, end, refresh=refresh)
    except MarketDataError as exc:
        raise market_error(exc) from exc
