"""Portfolios and their ledgers (ADR 0012). Everything stays on this machine."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Annotated

import structlog
from fastapi import APIRouter, Path, Query, Response, status

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.errors import ApiError
from spinx_backend.portfolio.ledger import LedgerError
from spinx_backend.portfolio.statements import StatementReadError
from spinx_backend.portfolio.store import PortfolioStore
from spinx_backend.services import portfolio_import
from spinx_backend.services.portfolio import performance_view, portfolio_view, ticker_positions
from spinx_contracts.common import ErrorCode, Ticker
from spinx_contracts.portfolio import (
    PerformanceView,
    Portfolio,
    PortfolioId,
    PortfolioInput,
    PortfolioView,
    StatementCommitRequest,
    StatementCommitResult,
    StatementPreview,
    StatementPreviewRequest,
    TickerPosition,
    Transaction,
    TransactionId,
    TransactionInput,
    TransactionKind,
)

log = structlog.stdlib.get_logger(__name__)

router = APIRouter(prefix="/v1/portfolios", tags=["portfolio"])
MAX_PORTFOLIOS = 50

PortfolioPath = Annotated[PortfolioId, Path()]
TransactionPath = Annotated[TransactionId, Path()]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _existing(store: PortfolioStore, portfolio_id: str) -> Portfolio:
    portfolio = store.get(portfolio_id)
    if portfolio is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy danh mục")
    return portfolio


def _name_free(store: PortfolioStore, name: str, exclude: str | None = None) -> None:
    if store.name_taken(name, exclude):
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, f"Đã có danh mục tên “{name}”.")


def _rejected(exc: LedgerError, prefix: str = "") -> ApiError:
    return ApiError(422, ErrorCode.VALIDATION_ERROR, prefix + exc.message)


@router.get("", response_model=list[Portfolio])
async def list_portfolios(runtime: RuntimeDep) -> list[Portfolio]:
    return runtime.portfolios().portfolios()


@router.post("", response_model=Portfolio, status_code=status.HTTP_201_CREATED)
async def create_portfolio(data: PortfolioInput, runtime: RuntimeDep) -> Portfolio:
    store = runtime.portfolios()
    if len(store.portfolios()) >= MAX_PORTFOLIOS:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, f"Tối đa {MAX_PORTFOLIOS} danh mục.")
    _name_free(store, data.name)
    portfolio = store.create(data, _now())
    log.info("portfolio_created", portfolio_id=portfolio.id)
    return portfolio


@router.get("/positions/{ticker}", response_model=list[TickerPosition])
async def positions_in(
    ticker: Annotated[Ticker, Path()], runtime: RuntimeDep
) -> list[TickerPosition]:
    """Every portfolio holding ``ticker`` now (the company screen's "Vị thế của bạn")."""
    return ticker_positions(runtime, ticker)


@router.put("/{portfolio_id}", response_model=Portfolio)
async def update_portfolio(
    portfolio_id: PortfolioPath, data: PortfolioInput, runtime: RuntimeDep
) -> Portfolio:
    store = runtime.portfolios()
    _existing(store, portfolio_id)
    _name_free(store, data.name, exclude=portfolio_id)
    portfolio = store.update(portfolio_id, data)
    assert portfolio is not None
    return portfolio


@router.delete("/{portfolio_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_portfolio(portfolio_id: PortfolioPath, runtime: RuntimeDep) -> Response:
    if not runtime.portfolios().delete(portfolio_id):
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy danh mục")
    log.info("portfolio_deleted", portfolio_id=portfolio_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{portfolio_id}", response_model=PortfolioView)
async def get_portfolio(
    portfolio_id: PortfolioPath,
    runtime: RuntimeDep,
    refresh: Annotated[
        bool, Query(description="Lấy giá mới cho các mã đang nắm trước khi tính.")
    ] = False,
) -> PortfolioView:
    store = runtime.portfolios()
    portfolio = _existing(store, portfolio_id)
    return await portfolio_view(
        runtime, portfolio, store.transactions(portfolio_id), refresh=refresh
    )


@router.get("/{portfolio_id}/performance", response_model=PerformanceView)
async def get_performance(
    portfolio_id: PortfolioPath,
    runtime: RuntimeDep,
    start: Annotated[
        dt.date | None, Query(alias="from", description="Tính từ ngày này (mặc định: đầu sổ).")
    ] = None,
    refresh: Annotated[
        bool,
        Query(description="Tải giá đóng cửa còn thiếu cho những ngày từng nắm mỗi mã."),
    ] = False,
) -> PerformanceView:
    store = runtime.portfolios()
    portfolio = _existing(store, portfolio_id)
    view = await performance_view(
        runtime, portfolio, store.transactions(portfolio_id), start=start, refresh=refresh
    )
    log.info(
        "portfolio_performance",
        portfolio_id=portfolio_id,
        points=len(view.points),
        refresh=refresh,
    )
    return view


@router.get("/{portfolio_id}/transactions", response_model=list[Transaction])
async def list_transactions(
    portfolio_id: PortfolioPath,
    runtime: RuntimeDep,
    ticker: Annotated[Ticker | None, Query()] = None,
    kind: Annotated[TransactionKind | None, Query()] = None,
    start: Annotated[dt.date | None, Query(alias="from")] = None,
    end: Annotated[dt.date | None, Query(alias="to")] = None,
) -> list[Transaction]:
    """Newest first."""
    store = runtime.portfolios()
    _existing(store, portfolio_id)
    rows = [
        t
        for t in store.transactions(portfolio_id)
        if (ticker is None or t.ticker == ticker)
        and (kind is None or t.kind is kind)
        and (start is None or t.trade_date >= start)
        and (end is None or t.trade_date <= end)
    ]
    rows.reverse()
    return rows


@router.post(
    "/{portfolio_id}/transactions",
    response_model=Transaction,
    status_code=status.HTTP_201_CREATED,
)
async def add_transaction(
    portfolio_id: PortfolioPath, data: TransactionInput, runtime: RuntimeDep
) -> Transaction:
    store = runtime.portfolios()
    _existing(store, portfolio_id)
    try:
        [added] = store.add(portfolio_id, [data], _now())
    except LedgerError as exc:
        raise _rejected(exc) from exc
    log.info("portfolio_transaction_added", portfolio_id=portfolio_id, transaction_id=added.id)
    return added


@router.put("/{portfolio_id}/transactions/{transaction_id}", response_model=Transaction)
async def update_transaction(
    portfolio_id: PortfolioPath,
    transaction_id: TransactionPath,
    data: TransactionInput,
    runtime: RuntimeDep,
) -> Transaction:
    store = runtime.portfolios()
    _existing(store, portfolio_id)
    try:
        updated = store.update_transaction(portfolio_id, transaction_id, data, _now())
    except LedgerError as exc:
        raise _rejected(exc, "Không sửa được: ") from exc
    if updated is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy giao dịch")
    return updated


@router.post("/{portfolio_id}/imports/preview", response_model=StatementPreview)
async def preview_import(
    portfolio_id: PortfolioPath, data: StatementPreviewRequest, runtime: RuntimeDep
) -> StatementPreview:
    """Read a statement and say, line by line, what importing it would add."""
    store = runtime.portfolios()
    portfolio = _existing(store, portfolio_id)
    try:
        result = await asyncio.to_thread(portfolio_import.preview, store, portfolio, data.path)
    except StatementReadError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    log.info(
        "portfolio_import_preview",
        portfolio_id=portfolio_id,
        parser=result.parser.value,
        new=result.new_count,
        duplicate=result.duplicate_count,
        skipped=result.skipped_count,
        error=result.error_count,
    )
    return result


@router.post(
    "/{portfolio_id}/imports",
    response_model=StatementCommitResult,
    status_code=status.HTTP_201_CREATED,
)
async def commit_import(
    portfolio_id: PortfolioPath, data: StatementCommitRequest, runtime: RuntimeDep
) -> StatementCommitResult:
    store = runtime.portfolios()
    portfolio = _existing(store, portfolio_id)
    try:
        result = await asyncio.to_thread(portfolio_import.commit, store, portfolio, data, _now())
    except StatementReadError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    except LedgerError as exc:
        raise _rejected(exc, "Không nhập được: ") from exc
    log.info(
        "portfolio_import_committed",
        portfolio_id=portfolio_id,
        import_id=result.import_id,
        added=result.added,
        skipped=result.skipped,
    )
    return result


@router.get("/{portfolio_id}/export.csv", response_class=Response)
async def export_portfolio(portfolio_id: PortfolioPath, runtime: RuntimeDep) -> Response:
    """The ledger as the spinxstock CSV. Called by the Rust core only (it writes the file); the
    webview's route allowlist does not include it."""
    store = runtime.portfolios()
    portfolio = _existing(store, portfolio_id)
    content = portfolio_import.export_csv(store, portfolio)
    log.info("portfolio_exported", portfolio_id=portfolio_id)
    return Response(content=content, media_type="text/csv; charset=utf-8")


@router.delete(
    "/{portfolio_id}/transactions/{transaction_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_transaction(
    portfolio_id: PortfolioPath, transaction_id: TransactionPath, runtime: RuntimeDep
) -> Response:
    store = runtime.portfolios()
    _existing(store, portfolio_id)
    try:
        deleted = store.delete_transaction(portfolio_id, transaction_id)
    except LedgerError as exc:
        raise _rejected(exc, "Không xoá được: ") from exc
    if not deleted:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy giao dịch")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
