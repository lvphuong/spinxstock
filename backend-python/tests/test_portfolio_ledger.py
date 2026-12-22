"""The portfolio ledger (ADR 0012): replay rules worked out by hand, contract checks, storage."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from spinx_backend.portfolio.ledger import LedgerError, replay, unit_price
from spinx_backend.portfolio.store import PortfolioStore
from spinx_backend.storage.db import Database
from spinx_contracts.portfolio import (
    PortfolioInput,
    Transaction,
    TransactionInput,
    TransactionKind,
)

K = TransactionKind
NOW = dt.datetime(2026, 12, 21, tzinfo=dt.UTC)
_ids = count(1)


def d(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def tx(kind: TransactionKind, day: str, seq: int = 1, **fields: Any) -> Transaction:
    for name in ("price", "amount", "fee", "tax"):
        if name in fields:
            fields[name] = Decimal(fields[name])
    for name in ("ex_date", "settle_date"):
        if name in fields:
            fields[name] = d(fields[name])
    return Transaction(
        kind=kind,
        trade_date=d(day),
        id=f"tx_{next(_ids):016x}",
        portfolio_id="pf_" + "0" * 16,
        seq=seq,
        created_at=NOW,
        updated_at=NOW,
        **fields,
    )


# ---------------------------------------------------------------------- cost and profit


def test_average_cost_includes_buy_fees_and_a_sale_realizes_against_it() -> None:
    ledger = [
        tx(K.BUY, "2026-01-05", ticker="HPG", quantity=1000, price="25000", fee="37500"),
        tx(K.BUY, "2026-02-10", ticker="HPG", quantity=500, price="28000", fee="21000"),
    ]
    hpg = replay(ledger).positions["HPG"]
    assert (hpg.quantity, hpg.cost) == (1500, Decimal(39_058_500))
    assert unit_price(hpg.avg_cost) == Decimal(26_039)

    ledger.append(
        tx(
            K.SELL,
            "2026-03-02",
            ticker="HPG",
            quantity=600,
            price="30000",
            fee="27000",
            tax="18000",
        )
    )
    state = replay(ledger)
    hpg = state.positions["HPG"]
    # cost out = 39 058 500 × 600/1500 = 15 623 400; proceeds = 18 000 000 − 27 000 − 18 000
    assert hpg.realized == Decimal(2_331_600)
    assert (hpg.quantity, hpg.cost) == (900, Decimal(23_435_100))
    assert unit_price(hpg.avg_cost) == Decimal(26_039)  # a sale leaves the average unchanged
    assert (state.trading_fees, state.taxes) == (Decimal(85_500), Decimal(18_000))
    assert state.cash == Decimal(-21_103_500)  # no deposits recorded: allowed


def test_selling_everything_closes_the_position_exactly() -> None:
    ledger = [
        tx(K.BUY, "2026-01-05", ticker="MWG", quantity=300, price="51234", fee="23055"),
        tx(K.SELL, "2026-04-01", ticker="MWG", quantity=300, price="60000", fee="27000"),
    ]
    state = replay(ledger)
    mwg = state.positions["MWG"]
    assert (mwg.quantity, mwg.cost) == (0, Decimal(0))
    assert mwg.realized == Decimal(18_000_000 - 27_000) - Decimal(300 * 51_234 + 23_055)
    assert state.open_positions == []
    assert [p.ticker for p in state.closed_positions] == ["MWG"]


def test_a_transfer_out_takes_shares_at_average_cost_without_profit() -> None:
    ledger = [
        tx(K.OPENING, "2026-01-02", ticker="SSI", quantity=1000, price="20000"),
        tx(K.TRANSFER_OUT, "2026-02-02", ticker="SSI", quantity=400),
    ]
    ssi = replay(ledger).positions["SSI"]
    assert (ssi.quantity, ssi.cost, ssi.realized) == (600, Decimal(12_000_000), Decimal(0))
    assert replay(ledger).cash == 0  # an opening balance moves no cash


# ---------------------------------------------------------------------- corporate actions


def test_a_stock_dividend_counts_from_the_ex_date_and_lowers_the_average() -> None:
    ledger = [
        tx(K.OPENING, "2026-01-02", ticker="FPT", quantity=1000, price="100000"),
        tx(K.DIVIDEND_STOCK, "2026-07-01", ticker="FPT", quantity=150, ex_date="2026-06-10"),
    ]
    before = replay(ledger, as_of=d("2026-06-09")).positions["FPT"]
    assert before.quantity == 1000
    waiting = replay(ledger, as_of=d("2026-06-20")).positions["FPT"]
    assert (waiting.quantity, waiting.pending, waiting.cost) == (1150, 150, Decimal(100_000_000))
    assert unit_price(waiting.avg_cost) == Decimal("86956.52")
    arrived = replay(ledger, as_of=d("2026-07-01")).positions["FPT"]
    assert (arrived.quantity, arrived.pending) == (1150, 0)


def test_a_cash_dividend_is_income_and_receivable_until_paid() -> None:
    ledger = [
        tx(K.OPENING, "2026-01-02", ticker="VCB", quantity=2000, price="60000"),
        tx(
            K.DIVIDEND_CASH,
            "2026-06-01",
            ticker="VCB",
            amount="3600000",
            tax="180000",
            ex_date="2026-05-10",
        ),
    ]
    entitled = replay(ledger, as_of=d("2026-05-20"))
    assert entitled.positions["VCB"].dividends == Decimal(3_420_000)
    assert (entitled.dividend_receivable, entitled.cash) == (Decimal(3_420_000), Decimal(0))
    assert entitled.taxes == Decimal(180_000)
    assert entitled.positions["VCB"].cost == Decimal(120_000_000)  # cost not reduced
    paid = replay(ledger, as_of=d("2026-06-01"))
    assert (paid.dividend_receivable, paid.cash) == (Decimal(0), Decimal(3_420_000))
    assert paid.notes == []


def test_a_dividend_on_a_ticker_not_held_is_flagged() -> None:
    ledger = [tx(K.DIVIDEND_CASH, "2026-06-01", ticker="VNM", amount="500000")]
    state = replay(ledger)
    assert state.positions["VNM"].dividends == Decimal(500_000)
    assert [p.ticker for p in state.closed_positions] == ["VNM"]
    assert len(state.notes) == 1
    assert "sổ không có VNM" in state.notes[0]


def test_rights_shares_are_bought_and_wait_until_they_arrive() -> None:
    ledger = [
        tx(K.OPENING, "2026-01-02", ticker="SSI", quantity=1000, price="20000"),
        tx(
            K.RIGHTS,
            "2026-03-20",
            ticker="SSI",
            quantity=200,
            price="10000",
            ex_date="2026-03-01",
            settle_date="2026-04-15",
        ),
    ]
    waiting = replay(ledger, as_of=d("2026-04-01"))
    ssi = waiting.positions["SSI"]
    assert (ssi.quantity, ssi.pending, ssi.cost) == (1200, 200, Decimal(22_000_000))
    assert waiting.cash == Decimal(-2_000_000)
    assert replay(ledger, as_of=d("2026-04-15")).positions["SSI"].pending == 0


# ---------------------------------------------------------------------- cash


def test_cash_flows_and_a_negative_balance() -> None:
    ledger = [
        tx(K.DEPOSIT, "2026-01-02", amount="10000000"),
        tx(K.BUY, "2026-01-05", ticker="HPG", quantity=500, price="25000"),
        tx(K.DEPOSIT, "2026-01-10", amount="5000000"),
        tx(K.INTEREST, "2026-01-31", amount="50000", tax="2500"),
        tx(K.FEE, "2026-01-31", amount="20000"),
    ]
    short = replay(ledger, as_of=d("2026-01-06"))
    assert short.cash == Decimal(-2_500_000)
    assert short.negative_cash_since == d("2026-01-05")
    state = replay(ledger)
    assert state.cash == Decimal(2_527_500)
    assert state.negative_cash_since is None
    assert (state.net_deposits, state.interest_income) == (Decimal(15_000_000), Decimal(47_500))
    assert (state.other_fees, state.taxes) == (Decimal(20_000), Decimal(2_500))


# ---------------------------------------------------------------------- consistency


def test_selling_more_than_held_is_refused_with_the_details() -> None:
    ledger = [
        tx(K.BUY, "2026-01-05", ticker="HPG", quantity=1000, price="25000"),
        tx(K.SELL, "2026-03-02", ticker="HPG", quantity=1500, price="30000"),
    ]
    with pytest.raises(LedgerError) as caught:
        replay(ledger)
    assert caught.value.message == "Bán 1.500 HPG ngày 02/03/2026 vượt số đang nắm (1.000)."
    assert caught.value.transaction_id == ledger[1].id
    # the whole ledger must replay, even past the date asked for
    with pytest.raises(LedgerError):
        replay(ledger, as_of=d("2026-02-01"))


def test_on_one_day_buys_come_before_sells_and_entitlements_first() -> None:
    ledger = [
        tx(K.SELL, "2026-01-05", seq=1, ticker="HPG", quantity=100, price="26000"),
        tx(K.BUY, "2026-01-05", seq=2, ticker="HPG", quantity=100, price="25000"),
        # sold on the ex-date: the dividend is still due
        tx(K.BUY, "2026-02-01", ticker="FPT", quantity=100, price="100000"),
        tx(K.SELL, "2026-03-10", ticker="FPT", quantity=100, price="110000"),
        tx(K.DIVIDEND_STOCK, "2026-04-01", ticker="FPT", quantity=10, ex_date="2026-03-10"),
    ]
    state = replay(ledger)
    assert state.positions["HPG"].quantity == 0
    assert state.positions["FPT"].quantity == 10
    assert state.notes == []


# ---------------------------------------------------------------------- the contract


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"kind": "buy", "ticker": "HPG", "quantity": 100}, "Giao dịch Mua cần giá."),
        (
            {"kind": "buy", "ticker": "HPG", "quantity": 100, "price": "1", "amount": "5"},
            "Giao dịch Mua không dùng số tiền.",
        ),
        ({"kind": "deposit"}, "Giao dịch Nộp tiền cần số tiền."),
        ({"kind": "sell", "ticker": "HPG", "quantity": 1, "price": "0"}, "phải lớn hơn 0"),
        (
            {"kind": "dividend_cash", "ticker": "VCB", "amount": "100", "tax": "200"},
            "Thuế khấu trừ không được lớn hơn số tiền.",
        ),
        (
            {"kind": "dividend_stock", "ticker": "VCB", "quantity": 5, "ex_date": "2026-07-01"},
            "Ngày GDKHQ phải trước",
        ),
        ({"kind": "buy", "ticker": "HPG", "quantity": 1, "price": 25000.5}, "không dùng float"),
    ],
)
def test_each_kind_needs_its_own_fields(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError) as caught:
        TransactionInput.model_validate({"trade_date": "2026-06-01", **fields})
    assert message in str(caught.value)


def test_an_opening_balance_may_cost_nothing() -> None:
    opening = TransactionInput.model_validate(
        {"kind": "opening", "trade_date": "2026-01-02", "ticker": "HPG", "quantity": 10, "price": 0}
    )
    assert opening.price == 0


def test_fee_rates_are_bounded() -> None:
    with pytest.raises(ValidationError, match="0–10%"):
        PortfolioInput.model_validate({"name": "A", "sell_tax_pct": "15"})
    assert PortfolioInput.model_validate({"name": "  A  ", "broker": " "}).broker is None


# ---------------------------------------------------------------------- storage


def _input(**fields: Any) -> TransactionInput:
    return TransactionInput.model_validate(fields)


def test_the_store_checks_every_change_by_replaying(tmp_path: Path) -> None:
    db = Database(tmp_path / "spinx.sqlite")
    store = PortfolioStore(db)
    portfolio = store.create(PortfolioInput(name="DNSE"), NOW)
    pid = portfolio.id
    [buy] = store.add(
        pid,
        [_input(kind="buy", trade_date="2026-01-05", ticker="HPG", quantity=1000, price="25000")],
        NOW,
    )
    [sell] = store.add(
        pid,
        [_input(kind="sell", trade_date="2026-03-02", ticker="HPG", quantity=800, price="30000")],
        NOW,
    )
    assert [t.id for t in store.transactions(pid)] == [buy.id, sell.id]

    # deleting or shrinking the buy would leave the sale uncovered: refused, nothing changes
    with pytest.raises(LedgerError, match="vượt số đang nắm"):
        store.delete_transaction(pid, buy.id)
    smaller = _input(kind="buy", trade_date="2026-01-05", ticker="HPG", quantity=500, price="1")
    with pytest.raises(LedgerError):
        store.update_transaction(pid, buy.id, smaller, NOW)
    with pytest.raises(LedgerError):  # a batch is all or nothing
        store.add(
            pid,
            [
                _input(kind="deposit", trade_date="2026-03-03", amount="100"),
                _input(kind="sell", trade_date="2026-03-04", ticker="HPG", quantity=300, price="1"),
            ],
            NOW,
        )
    assert store.transactions(pid) == [buy, sell]

    # moving a transaction to another day puts it last on that day
    [deposit] = store.add(pid, [_input(kind="deposit", trade_date="2026-01-05", amount="9")], NOW)
    assert deposit.seq == 2
    moved = store.update_transaction(
        pid, deposit.id, _input(kind="deposit", trade_date="2026-03-02", amount="9"), NOW
    )
    assert moved is not None
    assert moved.seq == 2

    assert store.delete_transaction(pid, sell.id)
    assert store.delete_transaction(pid, buy.id)
    assert not store.delete_transaction(pid, buy.id)

    assert store.name_taken("dnse")
    assert not store.name_taken("dnse", exclude=pid)
    assert store.delete(pid)
    assert db.query("SELECT COUNT(*) AS n FROM portfolio_transactions")[0]["n"] == 0
    db.close()
