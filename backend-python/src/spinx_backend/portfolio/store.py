"""Portfolios and their ledgers in the app's SQLite database (tables created by migration v5).

Every change to a ledger is checked by replaying the whole ledger inside the same database
transaction: if a sale would then take out more shares than are held, nothing is written.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import uuid
from collections.abc import Sequence

from spinx_backend.portfolio.ledger import replay
from spinx_backend.storage.db import Database
from spinx_contracts.portfolio import (
    Portfolio,
    PortfolioInput,
    Transaction,
    TransactionInput,
    TransactionSource,
)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _ledger(conn: sqlite3.Connection, portfolio_id: str) -> list[Transaction]:
    rows = conn.execute(
        "SELECT tx_json FROM portfolio_transactions WHERE portfolio_id = ? "
        "ORDER BY trade_date, seq, id",
        (portfolio_id,),
    ).fetchall()
    return [Transaction.model_validate_json(r["tx_json"]) for r in rows]


def _next_seq(ledger: Sequence[Transaction], day: dt.date) -> int:
    return 1 + max((t.seq for t in ledger if t.trade_date == day), default=0)


def _write(conn: sqlite3.Connection, tx: Transaction, dedup_key: str | None = None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO portfolio_transactions (id, portfolio_id, trade_date, seq, kind, "
        "ticker, dedup_key, import_id, tx_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            tx.id,
            tx.portfolio_id,
            tx.trade_date.isoformat(),
            tx.seq,
            tx.kind.value,
            tx.ticker,
            dedup_key,
            tx.import_id,
            tx.model_dump_json(),
        ),
    )


class PortfolioStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    # ------------------------------------------------------------------ portfolios

    def portfolios(self) -> list[Portfolio]:
        rows = self._db.query("SELECT portfolio_json FROM portfolios ORDER BY position, created_at")
        return [Portfolio.model_validate_json(r["portfolio_json"]) for r in rows]

    def get(self, portfolio_id: str) -> Portfolio | None:
        rows = self._db.query("SELECT portfolio_json FROM portfolios WHERE id = ?", (portfolio_id,))
        return Portfolio.model_validate_json(rows[0]["portfolio_json"]) if rows else None

    def name_taken(self, name: str, exclude: str | None = None) -> bool:
        wanted = name.strip().casefold()
        return any(p.name.casefold() == wanted and p.id != exclude for p in self.portfolios())

    def create(self, data: PortfolioInput, now: dt.datetime) -> Portfolio:
        portfolio = Portfolio(id=new_id("pf"), created_at=now, **data.model_dump())
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO portfolios (id, name, position, created_at, portfolio_json) VALUES "
                "(?, ?, (SELECT COALESCE(MAX(position), 0) + 1 FROM portfolios), ?, ?)",
                (portfolio.id, portfolio.name, now.isoformat(), portfolio.model_dump_json()),
            )
        return portfolio

    def update(self, portfolio_id: str, data: PortfolioInput) -> Portfolio | None:
        current = self.get(portfolio_id)
        if current is None:
            return None
        portfolio = Portfolio(id=current.id, created_at=current.created_at, **data.model_dump())
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE portfolios SET name = ?, portfolio_json = ? WHERE id = ?",
                (portfolio.name, portfolio.model_dump_json(), portfolio_id),
            )
        return portfolio

    def delete(self, portfolio_id: str) -> bool:
        """Delete a portfolio with its whole ledger (foreign keys cascade)."""
        with self._db.transaction() as conn:
            return conn.execute("DELETE FROM portfolios WHERE id = ?", (portfolio_id,)).rowcount > 0

    # ------------------------------------------------------------------ ledger

    def transactions(self, portfolio_id: str) -> list[Transaction]:
        """The ledger in replay order: trade date, then the order of entry."""
        with self._db.transaction() as conn:
            return _ledger(conn, portfolio_id)

    def transactions_with_keys(self, portfolio_id: str) -> list[tuple[Transaction, str | None]]:
        """The ledger in replay order, each transaction with its import key (for the CSV)."""
        rows = self._db.query(
            "SELECT tx_json, dedup_key FROM portfolio_transactions WHERE portfolio_id = ? "
            "ORDER BY trade_date, seq, id",
            (portfolio_id,),
        )
        return [(Transaction.model_validate_json(r["tx_json"]), r["dedup_key"]) for r in rows]

    def dedup_keys(self, portfolio_id: str) -> set[str]:
        rows = self._db.query(
            "SELECT dedup_key FROM portfolio_transactions "
            "WHERE portfolio_id = ? AND dedup_key IS NOT NULL",
            (portfolio_id,),
        )
        return {r["dedup_key"] for r in rows}

    @staticmethod
    def _append(
        conn: sqlite3.Connection,
        portfolio_id: str,
        items: Sequence[TransactionInput],
        now: dt.datetime,
        source: TransactionSource,
        import_id: str | None,
    ) -> tuple[list[Transaction], list[Transaction]]:
        """(ledger, new transactions), the whole replayed: raises :class:`LedgerError`."""
        ledger = _ledger(conn, portfolio_id)
        added: list[Transaction] = []
        for item in items:
            added.append(
                Transaction(
                    **item.model_dump(),
                    id=new_id("tx"),
                    portfolio_id=portfolio_id,
                    seq=_next_seq([*ledger, *added], item.trade_date),
                    source=source,
                    import_id=import_id,
                    created_at=now,
                    updated_at=now,
                )
            )
        replay([*ledger, *added])
        return ledger, added

    def add(
        self,
        portfolio_id: str,
        items: Sequence[TransactionInput],
        now: dt.datetime,
        *,
        source: TransactionSource = TransactionSource.MANUAL,
        dry_run: bool = False,
    ) -> list[Transaction]:
        """Append transactions (all or none). Raises :class:`LedgerError` when the ledger would
        no longer replay. ``dry_run`` only checks."""
        with self._db.transaction() as conn:
            _, added = self._append(conn, portfolio_id, items, now, source, None)
            if not dry_run:
                for tx in added:
                    _write(conn, tx)
        return added

    def import_rows(
        self,
        portfolio_id: str,
        items: Sequence[TransactionInput],
        dedup_keys: Sequence[str | None],
        now: dt.datetime,
        *,
        file_name: str,
        file_sha256: str,
        parser: str,
        skipped: int,
    ) -> tuple[str, list[Transaction]]:
        """Record an import and its transactions together (all or none)."""
        import_id = new_id("imp")
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO portfolio_imports (id, portfolio_id, file_name, file_sha256, parser, "
                "imported_at, added, skipped) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    import_id,
                    portfolio_id,
                    file_name,
                    file_sha256,
                    parser,
                    now.isoformat(),
                    len(items),
                    skipped,
                ),
            )
            _, added = self._append(
                conn, portfolio_id, items, now, TransactionSource.IMPORT, import_id
            )
            for tx, key in zip(added, dedup_keys, strict=True):
                _write(conn, tx, key)
        return import_id, added

    def update_transaction(
        self, portfolio_id: str, transaction_id: str, data: TransactionInput, now: dt.datetime
    ) -> Transaction | None:
        with self._db.transaction() as conn:
            ledger = _ledger(conn, portfolio_id)
            current = next((t for t in ledger if t.id == transaction_id), None)
            if current is None:
                return None
            others = [t for t in ledger if t.id != transaction_id]
            seq = (
                current.seq
                if data.trade_date == current.trade_date
                else _next_seq(others, data.trade_date)
            )
            updated = Transaction(
                **data.model_dump(),
                id=current.id,
                portfolio_id=portfolio_id,
                seq=seq,
                source=current.source,
                import_id=current.import_id,
                created_at=current.created_at,
                updated_at=now,
            )
            replay([*others, updated])
            key = conn.execute(
                "SELECT dedup_key FROM portfolio_transactions WHERE id = ?", (transaction_id,)
            ).fetchone()["dedup_key"]
            _write(conn, updated, key)
        return updated

    def delete_transaction(self, portfolio_id: str, transaction_id: str) -> bool:
        """Raises :class:`LedgerError` when a later sale depends on this transaction."""
        with self._db.transaction() as conn:
            ledger = _ledger(conn, portfolio_id)
            if not any(t.id == transaction_id for t in ledger):
                return False
            replay([t for t in ledger if t.id != transaction_id])
            conn.execute("DELETE FROM portfolio_transactions WHERE id = ?", (transaction_id,))
        return True
