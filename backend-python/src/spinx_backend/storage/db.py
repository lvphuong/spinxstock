"""Local SQLite store (``<data_dir>/db/spinx.sqlite``): documents, extracted facts, market cache.

Contract models are stored as their JSON next to a few indexed columns, so what the API serves
is exactly what was validated on the way in.

When several documents report the same line for the same period (a quarterly report, the
annual report, next year's comparative column), :meth:`Database.best_facts` picks one by:

1. usable status (verified, then unverified) over conflict/missing;
2. a restated comparative over the figure originally published;
3. the document whose own reporting period it is over a comparative column;
4. audited, then reviewed, over unaudited;
5. the most recent document: the later end of its reporting period (so 9M beats H1 and an annual
   report ties with a Q4 report), then the later upload.

Schema version 1 is ``_SCHEMA`` as first released; every later change is a step in
``_MIGRATIONS``, recorded in ``PRAGMA user_version``. A step only adds (tables, columns, indexes)
or repairs data, never drops anything, so a database upgraded here still opens in older builds.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

from spinx_backend.documents.assemble import RESTATED_NOTE
from spinx_contracts.common import Period, VerificationStatus
from spinx_contracts.documents import DocumentMeta, DocumentOrigin
from spinx_contracts.financials import (
    AuditStatus,
    FinancialFact,
    FinancialStatement,
    ReportScope,
)
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_contracts.report import Report
from spinx_contracts.text import chunk_search_text

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    ticker TEXT,
    period TEXT,
    audit_status TEXT NOT NULL,
    ingest_status TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS documents_ticker ON documents (ticker, period);
CREATE TABLE IF NOT EXISTS facts (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    ticker TEXT NOT NULL,
    period TEXT NOT NULL,
    statement_type TEXT NOT NULL,
    scope TEXT NOT NULL,
    canonical_code TEXT NOT NULL,
    status TEXT NOT NULL,
    restated INTEGER NOT NULL,
    fact_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS facts_lookup ON facts (ticker, scope, canonical_code, period);
CREATE TABLE IF NOT EXISTS price_bars (
    ticker TEXT NOT NULL, date TEXT NOT NULL, bar_json TEXT NOT NULL,
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS foreign_trading (
    ticker TEXT NOT NULL, date TEXT NOT NULL, row_json TEXT NOT NULL,
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS profiles (
    ticker TEXT PRIMARY KEY, profile_json TEXT NOT NULL, fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    ticker TEXT,
    seq INTEGER NOT NULL,
    page INTEGER NOT NULL,
    printed_page TEXT,
    heading TEXT,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (document_id, seq);
CREATE INDEX IF NOT EXISTS chunks_ticker ON chunks (ticker);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED, folded, tokenize = 'unicode61'
);
CREATE TABLE IF NOT EXISTS chunk_vectors (
    chunk_id TEXT PRIMARY KEY REFERENCES chunks (id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS chunk_vectors_model ON chunk_vectors (model_id);
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    ticker TEXT,
    created_at TEXT NOT NULL,
    report_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_ticker ON reports (ticker, created_at);
CREATE TABLE IF NOT EXISTS watchlist (
    ticker TEXT PRIMARY KEY,
    added_at TEXT NOT NULL,
    position INTEGER NOT NULL
);
"""

_STATUS_RANK = {
    VerificationStatus.VERIFIED: 0,
    VerificationStatus.UNVERIFIED: 1,
    VerificationStatus.CONFLICT: 2,
    VerificationStatus.MISSING: 3,
}
_AUDIT_RANK = {AuditStatus.AUDITED: 0, AuditStatus.REVIEWED: 1}


def database_path(data_dir: Path) -> Path:
    return data_dir / "db" / "spinx.sqlite"


def fts_text(heading: str | None, text: str) -> str:
    """What the keyword index stores for a chunk: heading and body, folded (no diacritics)."""
    return chunk_search_text(heading, text)


def _rebuild_chunks_fts(conn: sqlite3.Connection) -> None:
    """v2: re-ingesting a document used to leave its old keyword-index rows behind (its chunks
    were already gone by cascade when the index was cleaned), so search could return duplicates.
    Rebuild the index from the chunks."""
    rows = conn.execute("SELECT id, heading, text FROM chunks").fetchall()
    conn.execute("DELETE FROM chunks_fts")
    conn.executemany(
        "INSERT INTO chunks_fts (chunk_id, folded) VALUES (?, ?)",
        [(r["id"], fts_text(r["heading"], r["text"])) for r in rows],
    )


def _team_tables(conn: sqlite3.Connection) -> None:
    """v3: the optional team server (ADR 0011). Where a document or report came from, the queue
    of uploads and when each ticker was last checked. Unused while the app runs on its own.
    Safe to repeat (a file whose recorded version was reset already has these)."""
    columns = {
        "origin": "TEXT NOT NULL DEFAULT 'local'",
        "contributed_by": "TEXT",
        "remote_synced_at": "TEXT",
    }
    for table in ("documents", "reports"):
        present = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS team_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            server_url TEXT NOT NULL,
            kind TEXT NOT NULL,
            object_id TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            next_attempt_at TEXT NOT NULL,
            last_error TEXT,
            UNIQUE (server_url, kind, object_id)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS team_sync_state (
            server_url TEXT NOT NULL,
            ticker TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            PRIMARY KEY (server_url, ticker)
        )"""
    )


def _report_shares(conn: sqlite3.Connection) -> None:
    """v4: which of this machine's reports are shared, per team server (signing in to another
    server must not show them as shared there). Unused while the app runs on its own."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS team_report_shares (
            server_url TEXT NOT NULL,
            report_id TEXT NOT NULL,
            shared_at TEXT NOT NULL,
            PRIMARY KEY (server_url, report_id)
        )"""
    )


def _portfolio_tables(conn: sqlite3.Connection) -> None:
    """v5: the portfolio ledger (ADR 0012). Only transactions are stored; positions and profit
    are recomputed from them. Kept on this machine: nothing here is ever queued for upload."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS portfolios (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            position INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            portfolio_json TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS portfolio_imports (
            id TEXT PRIMARY KEY,
            portfolio_id TEXT NOT NULL REFERENCES portfolios (id) ON DELETE CASCADE,
            file_name TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            parser TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            added INTEGER NOT NULL,
            skipped INTEGER NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS portfolio_transactions (
            id TEXT PRIMARY KEY,
            portfolio_id TEXT NOT NULL REFERENCES portfolios (id) ON DELETE CASCADE,
            trade_date TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            ticker TEXT,
            dedup_key TEXT,
            import_id TEXT REFERENCES portfolio_imports (id) ON DELETE SET NULL,
            tx_json TEXT NOT NULL,
            UNIQUE (portfolio_id, dedup_key)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS portfolio_tx_order "
        "ON portfolio_transactions (portfolio_id, trade_date, seq)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS portfolio_tx_ticker "
        "ON portfolio_transactions (portfolio_id, ticker)"
    )


#: Upgrade steps; step ``i`` (0-based) brings the database to version ``i + 2``.
_MIGRATIONS: tuple[Callable[[sqlite3.Connection], None], ...] = (
    _rebuild_chunks_fts,
    _team_tables,
    _report_shares,
    _portfolio_tables,
)
SCHEMA_VERSION = 1 + len(_MIGRATIONS)


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        # 0 = never set: a fresh file (just created as version 1 above) or one written before
        # versions were recorded, which is version 1 too.
        current = self.schema_version() or 1
        # A newer build may have upgraded the file; its steps only add, so keep going as is.
        for version in range(current + 1, SCHEMA_VERSION + 1):
            with self._tx() as conn:
                _MIGRATIONS[version - 2](conn)
                conn.execute(f"PRAGMA user_version = {int(version)}")
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(version),),
                )

    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(params)))

    # public helpers for stores that share this connection (rag/store.py)
    def transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        return self._tx()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return self._query(sql, params)

    # ------------------------------------------------------------------ documents and facts

    def save_document(
        self,
        meta: DocumentMeta,
        statements: list[FinancialStatement],
        warnings: list[str] | None = None,
    ) -> None:
        """Insert or replace a document and all of its facts (re-ingest replaces)."""
        self.save_document_facts(meta, [f for s in statements for f in s.facts], warnings)

    def save_document_facts(
        self,
        meta: DocumentMeta,
        facts: Iterable[FinancialFact],
        warnings: list[str] | None = None,
        *,
        origin: DocumentOrigin = DocumentOrigin.LOCAL,
        contributed_by: str | None = None,
        synced_at: dt.datetime | None = None,
    ) -> None:
        """Insert or replace a document and its facts. Replacing drops what was derived from the
        old row too (chunks, vectors), as a re-ingest rebuilds them."""
        with self._tx() as conn:
            _delete_document_rows(conn, meta.id)
            conn.execute(
                "INSERT INTO documents (id, ticker, period, audit_status, ingest_status, "
                "uploaded_at, meta_json, warnings_json, origin, contributed_by, "
                "remote_synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    meta.id,
                    meta.ticker,
                    meta.period,
                    meta.audit_status.value,
                    meta.ingest_status.value,
                    meta.uploaded_at.isoformat(),
                    meta.model_dump_json(),
                    json.dumps(warnings or [], ensure_ascii=False),
                    origin.value,
                    contributed_by,
                    synced_at.isoformat() if synced_at else None,
                ),
            )
            _insert_facts(conn, meta.id, facts)

    def replace_facts(
        self,
        meta: DocumentMeta,
        facts: Iterable[FinancialFact],
        warnings: list[str],
        *,
        synced_at: dt.datetime,
    ) -> bool:
        """Swap a stored document's facts for a newer fact set from the team server, keeping its
        origin, chunks and vectors. False when the document is not stored."""
        with self._tx() as conn:
            updated = conn.execute(
                "UPDATE documents SET ticker = ?, period = ?, audit_status = ?, meta_json = ?, "
                "warnings_json = ?, remote_synced_at = ? WHERE id = ?",
                (
                    meta.ticker,
                    meta.period,
                    meta.audit_status.value,
                    meta.model_dump_json(),
                    json.dumps(warnings, ensure_ascii=False),
                    synced_at.isoformat(),
                    meta.id,
                ),
            ).rowcount
            if not updated:
                return False
            conn.execute("DELETE FROM facts WHERE document_id = ?", (meta.id,))
            _insert_facts(conn, meta.id, facts)
            return True

    def document_origins(self) -> dict[str, tuple[DocumentOrigin, str | None]]:
        """``document_id → (origin, contributed_by)`` for every stored document."""
        rows = self._query("SELECT id, origin, contributed_by FROM documents")
        return {str(r["id"]): (DocumentOrigin(r["origin"]), r["contributed_by"]) for r in rows}

    def document_ids(self, origin: DocumentOrigin | None = None) -> list[str]:
        if origin is None:
            rows = self._query("SELECT id FROM documents ORDER BY uploaded_at")
        else:
            rows = self._query(
                "SELECT id FROM documents WHERE origin = ? ORDER BY uploaded_at", (origin.value,)
            )
        return [str(r["id"]) for r in rows]

    def delete_document(self, document_id: str) -> bool:
        with self._tx() as conn:
            return _delete_document_rows(conn, document_id)

    # ------------------------------------------------------------------ reports

    def save_report(
        self,
        report: Report,
        *,
        origin: DocumentOrigin = DocumentOrigin.LOCAL,
        contributed_by: str | None = None,
        synced_at: dt.datetime | None = None,
    ) -> None:
        """Insert or replace a report. ``origin = team``: a copy of a report another member
        shared, kept to read it offline (never listed with this machine's own)."""
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO reports (id, ticker, created_at, report_json, origin, "
                "contributed_by, remote_synced_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    report.id,
                    report.ticker,
                    report.created_at.isoformat(),
                    report.model_dump_json(),
                    origin.value,
                    contributed_by,
                    synced_at.isoformat() if synced_at else None,
                ),
            )

    def report_origin(self, report_id: str) -> DocumentOrigin | None:
        rows = self._query("SELECT origin FROM reports WHERE id = ?", (report_id,))
        return DocumentOrigin(rows[0]["origin"]) if rows else None

    def get_report(self, report_id: str) -> Report | None:
        rows = self._query("SELECT report_json FROM reports WHERE id = ?", (report_id,))
        return Report.model_validate_json(rows[0]["report_json"]) if rows else None

    def list_reports(
        self, ticker: str | None = None, origin: DocumentOrigin = DocumentOrigin.LOCAL
    ) -> list[Report]:
        """Newest first: this machine's reports, or (``origin = team``) the copies of team
        reports opened here."""
        sql = "SELECT report_json FROM reports WHERE origin = ?"
        params: tuple[str, ...] = (origin.value,)
        if ticker:
            sql += " AND ticker = ?"
            params = (origin.value, ticker)
        rows = self._query(sql + " ORDER BY created_at DESC", params)
        return [Report.model_validate_json(r["report_json"]) for r in rows]

    def delete_report(self, report_id: str) -> bool:
        """Delete the local copy. A shared report stays on the team server."""
        with self._tx() as conn:
            conn.execute("DELETE FROM team_report_shares WHERE report_id = ?", (report_id,))
            return conn.execute("DELETE FROM reports WHERE id = ?", (report_id,)).rowcount > 0

    # ------------------------------------------------------------------ watchlist

    def watchlist(self) -> list[tuple[str, dt.datetime]]:
        rows = self._query("SELECT ticker, added_at FROM watchlist ORDER BY position, ticker")
        return [(str(r["ticker"]), dt.datetime.fromisoformat(r["added_at"])) for r in rows]

    def add_to_watchlist(self, ticker: str, added_at: dt.datetime) -> bool:
        """Append ``ticker``; returns False when it is already listed."""
        with self._tx() as conn:
            return (
                conn.execute(
                    "INSERT OR IGNORE INTO watchlist (ticker, added_at, position) VALUES "
                    "(?, ?, (SELECT COALESCE(MAX(position), 0) + 1 FROM watchlist))",
                    (ticker, added_at.isoformat()),
                ).rowcount
                > 0
            )

    def remove_from_watchlist(self, ticker: str) -> bool:
        with self._tx() as conn:
            return conn.execute("DELETE FROM watchlist WHERE ticker = ?", (ticker,)).rowcount > 0

    # ------------------------------------------------------------------ documents

    def get_document(self, document_id: str) -> DocumentMeta | None:
        rows = self._query("SELECT meta_json FROM documents WHERE id = ?", (document_id,))
        return DocumentMeta.model_validate_json(rows[0]["meta_json"]) if rows else None

    def document_warnings(self, document_id: str) -> list[str]:
        rows = self._query("SELECT warnings_json FROM documents WHERE id = ?", (document_id,))
        return list(json.loads(rows[0]["warnings_json"])) if rows else []

    def list_documents(self, ticker: str | None = None) -> list[DocumentMeta]:
        sql = "SELECT meta_json FROM documents"
        params: tuple[str, ...] = ()
        if ticker:
            sql += " WHERE ticker = ?"
            params = (ticker,)
        rows = self._query(sql, params)
        docs = [DocumentMeta.model_validate_json(r["meta_json"]) for r in rows]
        # newest reporting period first (chronologically: 9M after H1), then newest upload
        docs.sort(key=lambda d: (period_order(d.period), d.uploaded_at), reverse=True)
        return docs

    def document_facts(self, document_id: str) -> list[FinancialFact]:
        rows = self._query(
            "SELECT fact_json FROM facts WHERE document_id = ? ORDER BY statement_type, period",
            (document_id,),
        )
        return [FinancialFact.model_validate_json(r["fact_json"]) for r in rows]

    def fact_counts(self) -> dict[str, int]:
        rows = self._query("SELECT document_id, COUNT(*) AS n FROM facts GROUP BY document_id")
        return {str(r["document_id"]): int(r["n"]) for r in rows}

    def fact_periods(self, ticker: str) -> list[str]:
        rows = self._query("SELECT DISTINCT period FROM facts WHERE ticker = ?", (ticker,))
        return [str(r["period"]) for r in rows]

    def tickers(self) -> list[str]:
        rows = self._query("SELECT DISTINCT ticker FROM facts ORDER BY ticker")
        return [str(r["ticker"]) for r in rows]

    def best_facts(
        self, ticker: str, scope: ReportScope = ReportScope.CONSOLIDATED
    ) -> dict[tuple[str, str], FinancialFact]:
        """One fact per (canonical code, period), chosen by the precedence in the module doc."""
        rows = self._query(
            "SELECT f.fact_json, f.period AS fact_period, f.status, f.restated, "
            "d.period AS doc_period, d.audit_status, d.uploaded_at "
            "FROM facts f JOIN documents d ON d.id = f.document_id "
            "WHERE f.ticker = ? AND f.scope = ?",
            (ticker, scope.value),
        )

        def rank(row: sqlite3.Row) -> tuple[int, int, int, int, int, str]:
            return (
                _STATUS_RANK[VerificationStatus(row["status"])],
                -int(row["restated"]),
                0 if row["fact_period"] in own_periods(row["doc_period"]) else 1,
                _AUDIT_RANK.get(AuditStatus(row["audit_status"]), 2),
                -period_order(row["doc_period"]),
                _neg(row["uploaded_at"]),
            )

        best: dict[tuple[str, str], tuple[tuple[int, int, int, int, int, str], str]] = {}
        for row in rows:
            fact = json.loads(row["fact_json"])
            key = (fact["line_item"]["canonical_code"], fact["period"])
            candidate = (rank(row), row["fact_json"])
            if key not in best or candidate[0] < best[key][0]:
                best[key] = candidate
        return {k: FinancialFact.model_validate_json(v[1]) for k, v in best.items()}

    # ------------------------------------------------------------------ market cache

    def upsert_prices(self, bars: list[PriceBarEOD]) -> None:
        with self._tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO price_bars (ticker, date, bar_json) VALUES (?, ?, ?)",
                [(b.ticker, b.date.isoformat(), b.model_dump_json()) for b in bars],
            )

    def add_missing_prices(self, bars: list[PriceBarEOD]) -> int:
        """Store bars for dates not cached yet (from the team server: what this machine fetched
        itself stays). Returns how many were added."""
        with self._tx() as conn:
            return sum(
                conn.execute(
                    "INSERT OR IGNORE INTO price_bars (ticker, date, bar_json) VALUES (?, ?, ?)",
                    (b.ticker, b.date.isoformat(), b.model_dump_json()),
                ).rowcount
                for b in bars
            )

    def prices(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBarEOD]:
        rows = self._query(
            "SELECT bar_json FROM price_bars WHERE ticker = ? AND date BETWEEN ? AND ? "
            "ORDER BY date",
            (ticker, start.isoformat(), end.isoformat()),
        )
        return [PriceBarEOD.model_validate_json(r["bar_json"]) for r in rows]

    def latest_prices(self, ticker: str, count: int = 2) -> list[PriceBarEOD]:
        """The ``count`` most recent stored bars, newest first (no network)."""
        rows = self._query(
            "SELECT bar_json FROM price_bars WHERE ticker = ? ORDER BY date DESC LIMIT ?",
            (ticker, count),
        )
        return [PriceBarEOD.model_validate_json(r["bar_json"]) for r in rows]

    def upsert_foreign(self, rows: list[ForeignTradingDay]) -> None:
        with self._tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO foreign_trading (ticker, date, row_json) VALUES (?, ?, ?)",
                [(r.ticker, r.date.isoformat(), r.model_dump_json()) for r in rows],
            )

    def add_missing_foreign(self, rows: list[ForeignTradingDay]) -> int:
        """Like :meth:`add_missing_prices`, for foreign trading."""
        with self._tx() as conn:
            return sum(
                conn.execute(
                    "INSERT OR IGNORE INTO foreign_trading (ticker, date, row_json) "
                    "VALUES (?, ?, ?)",
                    (r.ticker, r.date.isoformat(), r.model_dump_json()),
                ).rowcount
                for r in rows
            )

    def foreign(self, ticker: str, start: dt.date, end: dt.date) -> list[ForeignTradingDay]:
        rows = self._query(
            "SELECT row_json FROM foreign_trading WHERE ticker = ? AND date BETWEEN ? AND ? "
            "ORDER BY date",
            (ticker, start.isoformat(), end.isoformat()),
        )
        return [ForeignTradingDay.model_validate_json(r["row_json"]) for r in rows]

    def save_profile(self, profile: CompanyProfile, fetched_at: dt.datetime) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO profiles (ticker, profile_json, fetched_at) "
                "VALUES (?, ?, ?)",
                (profile.ticker, profile.model_dump_json(), fetched_at.isoformat()),
            )

    def profile(self, ticker: str) -> tuple[CompanyProfile, dt.datetime] | None:
        rows = self._query(
            "SELECT profile_json, fetched_at FROM profiles WHERE ticker = ?", (ticker,)
        )
        if not rows:
            return None
        return (
            CompanyProfile.model_validate_json(rows[0]["profile_json"]),
            dt.datetime.fromisoformat(rows[0]["fetched_at"]),
        )


def _insert_facts(
    conn: sqlite3.Connection, document_id: str, facts: Iterable[FinancialFact]
) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO facts (id, document_id, ticker, period, statement_type, "
        "scope, canonical_code, status, restated, fact_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                fact.id,
                document_id,
                fact.ticker,
                fact.period,
                fact.statement_type.value,
                fact.scope.value,
                fact.line_item.canonical_code,
                fact.status.value,
                int(RESTATED_NOTE in fact.validation_notes),
                fact.model_dump_json(),
            )
            for fact in facts
        ],
    )


def _delete_document_rows(conn: sqlite3.Connection, document_id: str) -> bool:
    """Delete a document with everything derived from it. Facts, chunks and vectors go by
    cascade; the keyword index is a virtual table without foreign keys, so it is cleaned first."""
    conn.execute(
        "DELETE FROM chunks_fts WHERE chunk_id IN (SELECT id FROM chunks WHERE document_id = ?)",
        (document_id,),
    )
    return conn.execute("DELETE FROM documents WHERE id = ?", (document_id,)).rowcount > 0


def period_order(period: str | None) -> int:
    """Chronological rank of a reporting period's end (later = larger); unknown sorts first."""
    if not period:
        return -1
    try:
        year, month = Period.parse(period).end_order
    except ValueError:
        return -1
    return year * 100 + month


def own_periods(doc_period: str | None) -> set[str]:
    """Periods a document reports as its own (not comparatives): a 9-month report owns Q3 and
    9M (and the balance sheet at 30/09, also keyed Q3); an annual report owns FY and Q4."""
    if not doc_period or len(doc_period) < 6:
        return set()
    year, kind = doc_period[:4], doc_period[4:]
    extra = {"9M": "Q3", "H1": "Q2", "FY": "Q4", "H2": "Q4"}.get(kind)
    return {doc_period} | ({f"{year}{extra}"} if extra else set())


def _neg(text: str) -> str:
    """Sort key that orders strings descending inside an ascending tuple sort."""
    return "".join(chr(0x10FFFF - ord(c)) for c in text)
