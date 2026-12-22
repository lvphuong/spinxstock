"""Replay a portfolio ledger into positions, cost, profit, dividends and cash (ADR 0012).

A pure function of the transactions: no I/O, no prices. Conventions (docs/portfolio.md §2):

* Moving weighted-average cost, buy fees included. Sell fees and tax come off the proceeds;
  realized profit = quantity × price − fee − tax − quantity × average cost.
* A cash dividend is income, not a cost reduction. A stock dividend adds shares at no cost, so
  the average cost falls.
* Dividends and rights are entitled from the ex-date (or the trade date when none is given):
  the shares count from then ("chờ về" until they arrive) and the cash is receivable until paid.
* Events are replayed by date; on one day entitlements come first, then inflows (deposits,
  opening balances, buys), then outflows (sells, transfers out, withdrawals, fees). Within that,
  by the order of the transactions (trade date, then the order they were entered in).
* No position may ever go below zero: :class:`LedgerError` names the offending transaction.
  Negative cash is allowed (deposits may simply not be recorded) and reported as a note.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import IntEnum

from spinx_contracts.portfolio import TRANSACTION_LABELS, Transaction, TransactionKind

ZERO = Decimal(0)


class LedgerError(ValueError):
    """The ledger cannot be replayed: a transaction takes out more shares than are held."""

    def __init__(self, message: str, transaction_id: str) -> None:
        super().__init__(message)
        self.message = message
        self.transaction_id = transaction_id


def format_quantity(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def format_date(value: dt.date) -> str:
    return value.strftime("%d/%m/%Y")


def money(value: Decimal) -> Decimal:
    """Round to a whole dong for display (sums are kept exact until then)."""
    return value.quantize(Decimal(1), rounding=ROUND_HALF_UP)


def unit_price(value: Decimal) -> Decimal:
    """A per-share price to the hundredth of a dong, without trailing zeros."""
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return rounded.normalize() if rounded else ZERO


@dataclass
class Position:
    ticker: str
    quantity: int = 0
    pending: int = 0
    cost: Decimal = ZERO
    realized: Decimal = ZERO
    dividends: Decimal = ZERO
    last_date: dt.date | None = None
    transaction_ids: list[str] = field(default_factory=list)

    @property
    def avg_cost(self) -> Decimal:
        return self.cost / self.quantity if self.quantity else ZERO

    def take_out(self, quantity: int) -> Decimal:
        """Remove ``quantity`` shares at the average cost; returns the cost removed."""
        cost = self.cost if quantity == self.quantity else self.cost * quantity / self.quantity
        self.quantity -= quantity
        self.cost -= cost
        if self.quantity == 0:
            self.cost = ZERO
        self.pending = min(self.pending, self.quantity)
        return cost


@dataclass
class LedgerState:
    as_of: dt.date | None
    positions: dict[str, Position] = field(default_factory=dict)
    cash: Decimal = ZERO
    net_deposits: Decimal = ZERO
    dividend_receivable: Decimal = ZERO
    interest_income: Decimal = ZERO
    trading_fees: Decimal = ZERO
    other_fees: Decimal = ZERO
    taxes: Decimal = ZERO
    negative_cash_since: dt.date | None = None
    notes: list[str] = field(default_factory=list)

    def position(self, ticker: str) -> Position:
        if ticker not in self.positions:
            self.positions[ticker] = Position(ticker)
        return self.positions[ticker]

    @property
    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.quantity > 0]

    @property
    def closed_positions(self) -> list[Position]:
        return [
            p for p in self.positions.values() if p.quantity == 0 and (p.realized or p.dividends)
        ]

    @property
    def realized(self) -> Decimal:
        return sum((p.realized for p in self.positions.values()), ZERO)

    @property
    def dividends(self) -> Decimal:
        return sum((p.dividends for p in self.positions.values()), ZERO)


class _Phase(IntEnum):
    ENTITLE = 0
    IN = 1
    OUT = 2


class _Action(IntEnum):
    MAIN = 0
    ENTITLE = 1  # dividend / stock dividend at the ex-date
    ARRIVE = 2  # stock dividend / rights shares land on the account
    PAY = 3  # cash dividend is paid


_OUTFLOWS = {
    TransactionKind.SELL,
    TransactionKind.TRANSFER_OUT,
    TransactionKind.WITHDRAW,
    TransactionKind.FEE,
}


@dataclass(frozen=True)
class _Event:
    date: dt.date
    phase: _Phase
    order: tuple[dt.date, int, str]
    action: _Action
    tx: Transaction


def _events(tx: Transaction) -> list[_Event]:
    order = (tx.trade_date, tx.seq, tx.id)
    kind = tx.kind
    if kind in (TransactionKind.DIVIDEND_CASH, TransactionKind.DIVIDEND_STOCK):
        ex_date = tx.ex_date or tx.trade_date
        second = _Action.PAY if kind is TransactionKind.DIVIDEND_CASH else _Action.ARRIVE
        return [
            _Event(ex_date, _Phase.ENTITLE, order, _Action.ENTITLE, tx),
            _Event(tx.trade_date, _Phase.IN, order, second, tx),
        ]
    events = [
        _Event(
            tx.trade_date,
            _Phase.OUT if kind in _OUTFLOWS else _Phase.IN,
            order,
            _Action.MAIN,
            tx,
        )
    ]
    if kind is TransactionKind.RIGHTS and tx.settle_date is not None:
        events.append(_Event(tx.settle_date, _Phase.IN, order, _Action.ARRIVE, tx))
    return events


def _d(value: Decimal | None) -> Decimal:
    return value if value is not None else ZERO


def _too_many(tx: Transaction, held: int) -> LedgerError:
    label = TRANSACTION_LABELS[tx.kind]
    message = (
        f"{label} {format_quantity(tx.quantity or 0)} {tx.ticker} ngày "
        f"{format_date(tx.trade_date)} vượt số đang nắm ({format_quantity(held)})."
    )
    return LedgerError(message, tx.id)


def _apply(state: LedgerState, event: _Event) -> None:
    tx = event.tx
    kind = tx.kind
    quantity = tx.quantity or 0
    price = _d(tx.price)
    fee = _d(tx.fee)
    tax = _d(tx.tax)
    amount = _d(tx.amount)
    position = state.position(tx.ticker) if tx.ticker else None
    if position is not None:
        position.last_date = max(position.last_date or event.date, event.date)
        if tx.id not in position.transaction_ids:
            position.transaction_ids.append(tx.id)

    match kind, event.action:
        case TransactionKind.BUY, _:
            assert position is not None
            position.quantity += quantity
            position.cost += quantity * price + fee
            state.cash -= quantity * price + fee
            state.trading_fees += fee
        case TransactionKind.SELL, _:
            assert position is not None
            if quantity > position.quantity:
                raise _too_many(tx, position.quantity)
            cost = position.take_out(quantity)
            proceeds = quantity * price - fee - tax
            position.realized += proceeds - cost
            state.cash += proceeds
            state.trading_fees += fee
            state.taxes += tax
        case TransactionKind.OPENING, _:
            assert position is not None
            position.quantity += quantity
            position.cost += quantity * price
        case TransactionKind.TRANSFER_OUT, _:
            assert position is not None
            if quantity > position.quantity:
                raise _too_many(tx, position.quantity)
            position.take_out(quantity)
        case TransactionKind.DIVIDEND_CASH, _Action.ENTITLE:
            assert position is not None
            if position.quantity == 0:
                state.notes.append(_unheld(tx, event.date))
            position.dividends += amount - tax
            state.taxes += tax
            state.dividend_receivable += amount - tax
        case TransactionKind.DIVIDEND_CASH, _Action.PAY:
            state.dividend_receivable -= amount - tax
            state.cash += amount - tax
        case TransactionKind.DIVIDEND_STOCK, _Action.ENTITLE:
            assert position is not None
            if position.quantity == 0:
                state.notes.append(_unheld(tx, event.date))
            position.quantity += quantity
            if tx.trade_date > event.date:
                position.pending += quantity
        case TransactionKind.DIVIDEND_STOCK, _Action.ARRIVE:
            assert position is not None
            if tx.trade_date > (tx.ex_date or tx.trade_date):
                position.pending = max(0, position.pending - quantity)
        case TransactionKind.RIGHTS, _Action.MAIN:
            assert position is not None
            position.quantity += quantity
            position.cost += quantity * price + fee
            state.cash -= quantity * price + fee
            state.trading_fees += fee
            if tx.settle_date is not None and tx.settle_date > tx.trade_date:
                position.pending += quantity
        case TransactionKind.RIGHTS, _Action.ARRIVE:
            assert position is not None
            if tx.settle_date is not None and tx.settle_date > tx.trade_date:
                position.pending = max(0, position.pending - quantity)
        case TransactionKind.DEPOSIT, _:
            state.cash += amount
            state.net_deposits += amount
        case TransactionKind.WITHDRAW, _:
            state.cash -= amount
            state.net_deposits -= amount
        case TransactionKind.FEE, _:
            state.cash -= amount
            state.other_fees += amount
        case TransactionKind.INTEREST, _:
            state.cash += amount - tax
            state.interest_income += amount - tax
            state.taxes += tax
        case _:  # pragma: no cover - every (kind, action) pair above
            msg = f"unhandled ledger event {kind} {event.action}"
            raise AssertionError(msg)

    if state.cash < 0:
        if state.negative_cash_since is None:
            state.negative_cash_since = event.date
    else:
        state.negative_cash_since = None


def _unheld(tx: Transaction, ex_date: dt.date) -> str:
    return (
        f"{TRANSACTION_LABELS[tx.kind]} {tx.ticker} ngày GDKHQ {format_date(ex_date)}: sổ không "
        f"có {tx.ticker} lúc đó — kiểm tra lại giao dịch mua trước ngày này."
    )


def _sorted_events(transactions: Iterable[Transaction]) -> list[_Event]:
    return sorted(
        (e for tx in transactions for e in _events(tx)),
        key=lambda e: (e.date, e.phase, e.order, e.action),
    )


def first_date(transactions: Iterable[Transaction]) -> dt.date | None:
    """The earliest day the ledger changes anything (an ex-date can precede a trade date)."""
    return min((e.date for tx in transactions for e in _events(tx)), default=None)


def replay(transactions: Iterable[Transaction], as_of: dt.date | None = None) -> LedgerState:
    """The state of the ledger at the end of ``as_of`` (every event when ``None``).

    Raises :class:`LedgerError` when a sale or transfer takes out more shares than are held at
    that point, even if it lies after ``as_of``: the whole ledger must be consistent.
    """
    events = _sorted_events(transactions)
    full = LedgerState(as_of=None)
    snapshot: LedgerState | None = None
    for event in events:
        if as_of is not None and snapshot is None and event.date > as_of:
            snapshot = _copy(full, as_of)
        _apply(full, event)
    if as_of is None:
        return full
    return snapshot if snapshot is not None else _copy(full, as_of)


def replay_days(transactions: Iterable[Transaction], days: Sequence[dt.date]) -> list[LedgerState]:
    """The state at the end of each of ``days`` (ascending), in one pass over the events.

    Events after the last day are not applied: call :func:`replay` to check the whole ledger.
    """
    events = _sorted_events(transactions)
    full = LedgerState(as_of=None)
    states: list[LedgerState] = []
    i = 0
    for day in days:
        while i < len(events) and events[i].date <= day:
            _apply(full, events[i])
            i += 1
        states.append(_copy(full, day))
    return states


def _copy(state: LedgerState, as_of: dt.date) -> LedgerState:
    return LedgerState(
        as_of=as_of,
        positions={
            t: Position(
                p.ticker,
                p.quantity,
                p.pending,
                p.cost,
                p.realized,
                p.dividends,
                p.last_date,
                list(p.transaction_ids),
            )
            for t, p in state.positions.items()
        },
        cash=state.cash,
        net_deposits=state.net_deposits,
        dividend_receivable=state.dividend_receivable,
        interest_income=state.interest_income,
        trading_fees=state.trading_fees,
        other_fees=state.other_fees,
        taxes=state.taxes,
        negative_cash_since=state.negative_cash_since,
        notes=list(state.notes),
    )
