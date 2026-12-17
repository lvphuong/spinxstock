"""Watchlist: list (with a cached snapshot per ticker), add, remove."""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.common import ErrorCode, Ticker
from spinx_backend.contracts.watchlist import WatchlistItem
from spinx_backend.errors import ApiError
from spinx_backend.services.watchlist import build_item, watchlist_items

router = APIRouter(prefix="/v1/watchlist", tags=["watchlist"])
MAX_TICKERS = 60


@router.get("", response_model=list[WatchlistItem])
async def list_watchlist(
    runtime: RuntimeDep,
    refresh: Annotated[
        bool, Query(description="Lấy hồ sơ và giá mới từ nhà cung cấp dữ liệu trước.")
    ] = False,
) -> list[WatchlistItem]:
    return await watchlist_items(runtime, refresh=refresh)


@router.put("/{ticker}", response_model=WatchlistItem)
async def add_ticker(
    ticker: Annotated[Ticker, Path()], runtime: RuntimeDep, response: Response
) -> WatchlistItem:
    db = runtime.database()
    listed = dict(db.watchlist())
    if ticker not in listed and len(listed) >= MAX_TICKERS:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, f"Watchlist tối đa {MAX_TICKERS} mã.")
    added_at = listed.get(ticker) or dt.datetime.now(dt.UTC)
    if db.add_to_watchlist(ticker, added_at):
        response.status_code = status.HTTP_201_CREATED
    return await build_item(runtime, ticker, added_at, refresh=True)


@router.delete("/{ticker}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_ticker(ticker: Annotated[Ticker, Path()], runtime: RuntimeDep) -> Response:
    if not runtime.database().remove_from_watchlist(ticker):
        raise ApiError(404, ErrorCode.NOT_FOUND, "Mã không có trong watchlist")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
