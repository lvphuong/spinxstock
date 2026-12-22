"""A portfolio's ledger valued at the latest stored closes, with each holding's fundamentals.

Prices come from the same place as on every other screen (:mod:`ticker_snapshot`): the local
cache, refreshed on request through the market service. Only tickers and dates ever leave the
machine that way; quantities, costs and transactions never do (ADR 0012).

A holding without a close is never valued at zero: its value is ``null`` and the portfolio's
totals that depend on it are ``null`` too, with the ticker listed in ``missing_prices``.

Performance over time (:func:`performance_view`) reads the stored daily closes; asked to, it
first fetches what is missing for the days each ticker was held, through the same market
service (ticker and dates only).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal
from typing import TYPE_CHECKING

import structlog

from spinx_backend.portfolio.fundamentals import HoldingFigures, aggregate
from spinx_backend.portfolio.ledger import (
    ZERO,
    LedgerError,
    LedgerState,
    Position,
    first_date,
    format_date,
    money,
    replay,
    unit_price,
)
from spinx_backend.portfolio.performance import CARRY_INSIDE, performance
from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.services.ticker_snapshot import (
    TickerSnapshot,
    can_refresh,
    last_close,
    refresh_market,
    ticker_snapshot,
)
from spinx_contracts.market import PriceBarEOD
from spinx_contracts.portfolio import (
    ClosedPosition,
    Holding,
    PerformanceView,
    Portfolio,
    PortfolioTotals,
    PortfolioView,
    TickerPosition,
    Transaction,
)

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime

log = structlog.get_logger(__name__)

NO_MARKET = (
    "Chưa có API key DNSE (hoặc máy chủ nhóm chia sẻ giá) nên chưa tải được giá lịch sử. Nhập "
    "key ở mục Cài đặt."
)


def _pct(part: Decimal, whole: Decimal) -> float | None:
    return float(round(part / whole * 100, 2)) if whole > 0 else None


async def _refresh(runtime: Runtime, tickers: list[str]) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = {t: [] for t in tickers}
    if not tickers or not can_refresh(runtime):
        return notes
    limit = asyncio.Semaphore(runtime.settings.market.max_concurrency)

    async def one(ticker: str) -> None:
        async with limit:
            await refresh_market(runtime, ticker, notes[ticker])

    await asyncio.gather(*(one(t) for t in tickers))
    return notes


def _holding(
    position: Position,
    snapshot: TickerSnapshot,
    notes: list[str],
    total_value: Decimal | None,
    price_date: dt.date | None,
) -> Holding:
    close = snapshot.last_close
    value = position.quantity * close.close if close is not None else None
    unrealized = value - position.cost if value is not None else None
    notes = notes + snapshot.notes
    if close is not None and price_date is not None and close.date < price_date:
        notes.append(f"Giá đóng cửa ngày {format_date(close.date)}, cũ hơn các mã khác.")
    return Holding(
        ticker=position.ticker,
        name_vi=snapshot.name_vi,
        exchange=snapshot.exchange,
        quantity=position.quantity,
        pending_quantity=position.pending,
        avg_cost=unit_price(position.avg_cost),
        cost_value=money(position.cost),
        last_close=close,
        market_value=money(value) if value is not None else None,
        unrealized_pl=money(unrealized) if unrealized is not None else None,
        unrealized_pct=_pct(unrealized, position.cost) if unrealized is not None else None,
        weight_pct=_pct(value, total_value) if value is not None and total_value else None,
        realized_pl=money(position.realized),
        dividend_income=money(position.dividends),
        key_metrics=snapshot.key_metrics,
        latest_period=snapshot.latest_period,
        document_count=snapshot.document_count,
        notes=notes,
    )


def _totals(
    portfolio: Portfolio,
    state: LedgerState,
    snapshots: dict[str, TickerSnapshot],
    as_of: dt.date,
) -> tuple[PortfolioTotals, Decimal | None]:
    positions = state.open_positions
    missing = sorted(p.ticker for p in positions if snapshots[p.ticker].last_close is None)
    closes = [s.last_close for s in snapshots.values() if s.last_close is not None]
    cost = sum((p.cost for p in positions), ZERO)
    value: Decimal | None = None
    if not missing:
        value = ZERO
        for p in positions:
            close = snapshots[p.ticker].last_close
            assert close is not None
            value += p.quantity * close.close
    unrealized = value - cost if value is not None else None
    cash = state.cash if portfolio.track_cash else None
    nav = value + state.dividend_receivable + (cash or ZERO) if value is not None else None
    total = (
        unrealized + state.realized + state.dividends + state.interest_income - state.other_fees
        if unrealized is not None
        else None
    )
    totals = PortfolioTotals(
        as_of=as_of,
        price_date=max((c.date for c in closes), default=None),
        holding_count=len(positions),
        cost_value=money(cost),
        market_value=money(value) if value is not None else None,
        unrealized_pl=money(unrealized) if unrealized is not None else None,
        unrealized_pct=_pct(unrealized, cost) if unrealized is not None else None,
        realized_pl=money(state.realized),
        dividend_income=money(state.dividends),
        dividend_receivable=money(state.dividend_receivable),
        interest_income=money(state.interest_income),
        trading_fees=money(state.trading_fees),
        other_fees=money(state.other_fees),
        taxes=money(state.taxes),
        cash=money(cash) if cash is not None else None,
        net_deposits=money(state.net_deposits) if portfolio.track_cash else None,
        nav=money(nav) if nav is not None else None,
        total_pl=money(total) if total is not None else None,
        partial=bool(missing),
        missing_prices=missing,
    )
    return totals, value


async def portfolio_view(
    runtime: Runtime,
    portfolio: Portfolio,
    transactions: list[Transaction],
    *,
    refresh: bool,
    today: dt.date | None = None,
) -> PortfolioView:
    as_of = today or dt.date.today()
    state = replay(transactions, as_of=as_of)
    tickers = sorted(p.ticker for p in state.open_positions)
    refresh_notes = await _refresh(runtime, tickers) if refresh else {t: [] for t in tickers}
    snapshots = dict(
        zip(
            tickers,
            await asyncio.gather(*(ticker_snapshot(runtime, t) for t in tickers)),
            strict=True,
        )
    )
    totals, total_value = _totals(portfolio, state, snapshots, as_of)
    holdings = [
        _holding(p, snapshots[p.ticker], refresh_notes[p.ticker], total_value, totals.price_date)
        for p in state.open_positions
    ]
    holdings.sort(
        key=lambda h: (
            h.market_value is None,
            -(h.market_value or ZERO),
            -h.cost_value,
            h.ticker,
        )
    )

    db = runtime.database()
    closed = []
    for p in state.closed_positions:
        profile = db.profile(p.ticker)
        closed.append(
            ClosedPosition(
                ticker=p.ticker,
                name_vi=profile[0].name_vi if profile else None,
                realized_pl=money(p.realized),
                dividend_income=money(p.dividends),
                last_date=p.last_date or as_of,
            )
        )
    closed.sort(key=lambda c: (c.last_date, c.ticker), reverse=True)

    aggregates = (
        aggregate(
            [
                HoldingFigures(
                    ticker=h.ticker,
                    value=h.market_value,
                    metrics={m.metric_id: m for m in h.key_metrics},
                    has_statements=snapshots[h.ticker].has_statements,
                    missing_reasons=snapshots[h.ticker].missing_reasons,
                )
                for h in holdings
            ]
        )
        if holdings
        else []
    )

    notes = list(state.notes)
    if portfolio.track_cash and state.negative_cash_since is not None:
        notes.append(
            f"Tiền mặt âm từ ngày {format_date(state.negative_cash_since)}: có thể sổ còn thiếu "
            "giao dịch nộp tiền."
        )
    return PortfolioView(
        portfolio=portfolio,
        holdings=holdings,
        closed=closed,
        totals=totals,
        aggregates=aggregates,
        transaction_count=len(transactions),
        notes=notes,
    )


def _quarter_start(day: dt.date) -> dt.date:
    return dt.date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def _history_spans(
    transactions: list[Transaction], end: dt.date
) -> dict[str, tuple[dt.date, dt.date]]:
    """For each ticker, the days whose closes may be needed: from the start of the quarter
    holding its first event (less the carry window) to ``end``.

    The span never starts or ends on a transaction's date, so a price request sent to the team
    server shows the ticker and a quarter, not when it was bought or sold.
    """
    spans: dict[str, tuple[dt.date, dt.date]] = {}
    for ticker in sorted({tx.ticker for tx in transactions if tx.ticker}):
        first = first_date([tx for tx in transactions if tx.ticker == ticker])
        assert first is not None
        spans[ticker] = (_quarter_start(first - dt.timedelta(days=CARRY_INSIDE)), end)
    return spans


async def _fetch_history(
    runtime: Runtime, spans: dict[str, tuple[dt.date, dt.date]], notes: list[str]
) -> None:
    """Fill the price cache for each span (only what is missing: the market service decides)."""
    market = runtime.market()
    limit = asyncio.Semaphore(runtime.settings.market.max_concurrency)
    failed: list[str] = []

    async def one(ticker: str, start: dt.date, end: dt.date) -> None:
        async with limit:
            try:
                await market.prices(ticker, start, end)
            except MarketDataError as exc:
                log.info("portfolio_history_failed", ticker=ticker, error=str(exc))
                failed.append(f"{ticker} ({exc})")

    await asyncio.gather(*(one(t, a, b) for t, (a, b) in spans.items()))
    if failed:
        notes.append(f"Không tải được giá lịch sử của {', '.join(sorted(failed))}.")


async def performance_view(
    runtime: Runtime,
    portfolio: Portfolio,
    transactions: list[Transaction],
    *,
    start: dt.date | None,
    refresh: bool,
    today: dt.date | None = None,
) -> PerformanceView:
    end = today or dt.date.today()
    notes: list[str] = []
    bars: dict[str, list[PriceBarEOD]] = {}
    if transactions:
        spans = _history_spans(transactions, end)
        if refresh and spans:
            if can_refresh(runtime):
                await _fetch_history(runtime, spans, notes)
            else:
                notes.append(NO_MARKET)
        db = runtime.database()
        bars = {t: db.prices(t, a, end) for t, (a, _) in spans.items()}
    view = await asyncio.to_thread(
        performance,
        portfolio.id,
        transactions,
        bars,
        track_cash=portfolio.track_cash,
        start=start,
        end=end,
        today=end,
    )
    if notes:
        view = view.model_copy(update={"notes": [*notes, *view.notes]})
    return view


def ticker_positions(
    runtime: Runtime, ticker: str, today: dt.date | None = None
) -> list[TickerPosition]:
    """Every portfolio holding ``ticker`` now, valued at the latest stored close."""
    store = runtime.portfolios()
    close = last_close(runtime.database().latest_prices(ticker, 2))
    out: list[TickerPosition] = []
    for portfolio in store.portfolios():
        transactions = store.transactions(portfolio.id)
        if not any(tx.ticker == ticker for tx in transactions):
            continue
        try:
            position = replay(transactions, as_of=today or dt.date.today()).positions.get(ticker)
        except LedgerError:  # cannot happen for a stored ledger: every write replays it
            continue
        if position is None or position.quantity == 0:
            continue
        value = position.quantity * close.close if close is not None else None
        unrealized = value - position.cost if value is not None else None
        out.append(
            TickerPosition(
                portfolio_id=portfolio.id,
                portfolio_name=portfolio.name,
                quantity=position.quantity,
                pending_quantity=position.pending,
                avg_cost=unit_price(position.avg_cost),
                cost_value=money(position.cost),
                market_value=money(value) if value is not None else None,
                unrealized_pl=money(unrealized) if unrealized is not None else None,
                unrealized_pct=_pct(unrealized, position.cost) if unrealized is not None else None,
                realized_pl=money(position.realized),
                dividend_income=money(position.dividends),
                price_date=close.date if close is not None else None,
            )
        )
    return out
