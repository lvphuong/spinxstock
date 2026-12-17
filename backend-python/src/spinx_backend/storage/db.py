"""Local SQLite store (``<data_dir>/db/spinx.sqlite``): documents, extracted facts, market cache.

Contract models are stored as their JSON next to a few indexed columns, so what the API serves
is exactly what was validated on the way in.

When several documents report the same line for the same period (a quarterly report, the
annual report, next year's comparative column), :meth:`Database.best_facts` picks one by:

1. usable status (verified, then unverified) over conflict/missing;
2. a restated comparative over the figure originally published;
3. the document whose own reporting period it is over a comparative column;
4. audited, then reviewed, over unaudited;
5. the most recent document.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

from spinx_backend.contracts.common import VerificationStatus
from spinx_backend.contracts.documents import DocumentMeta
from spinx_backend.contracts.financials import (
    AuditStatus,
    FinancialFact,
    FinancialStatement,
    ReportScope,
)
from spinx_backend.contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_backend.contracts.report import Report
from spinx_backend.documents.assemble import RESTATED_NOTE

SCHEMA_VERSION = 1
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
            self._conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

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
        with self._tx() as conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (meta.id,))
            conn.execute(
                "INSERT INTO documents (id, ticker, period, audit_status, ingest_status, "
                "uploaded_at, meta_json, warnings_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    meta.id,
                    meta.ticker,
                    meta.period,
                    meta.audit_status.value,
                    meta.ingest_status.value,
                    meta.uploaded_at.isoformat(),
                    meta.model_dump_json(),
                    json.dumps(warnings or [], ensure_ascii=False),
                ),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO facts (id, document_id, ticker, period, statement_type, "
                "scope, canonical_code, status, restated, fact_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        fact.id,
                        meta.id,
                        fact.ticker,
                        fact.period,
                        fact.statement_type.value,
                        fact.scope.value,
                        fact.line_item.canonical_code,
                        fact.status.value,
                        int(RESTATED_NOTE in fact.validation_notes),
                        fact.model_dump_json(),
                    )
                    for statement in statements
                    for fact in statement.facts
                ],
            )

    def delete_document(self, document_id: str) -> bool:
        with self._tx() as conn:
            conn.execute(
                "DELETE FROM chunks_fts WHERE chunk_id IN "
                "(SELECT id FROM chunks WHERE document_id = ?)",
                (document_id,),
            )
            return conn.execute("DELETE FROM documents WHERE id = ?", (document_id,)).rowcount > 0

    # ------------------------------------------------------------------ reports

    def save_report(self, report: Report) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO reports (id, ticker, created_at, report_json) "
                "VALUES (?, ?, ?, ?)",
                (report.id, report.ticker, report.created_at.isoformat(), report.model_dump_json()),
            )

    def get_report(self, report_id: str) -> Report | None:
        rows = self._query("SELECT report_json FROM reports WHERE id = ?", (report_id,))
        return Report.model_validate_json(rows[0]["report_json"]) if rows else None

    def list_reports(self, ticker: str | None = None) -> list[Report]:
        sql = "SELECT report_json FROM reports"
        params: tuple[str, ...] = ()
        if ticker:
            sql += " WHERE ticker = ?"
            params = (ticker,)
        rows = self._query(sql + " ORDER BY created_at DESC", params)
        return [Report.model_validate_json(r["report_json"]) for r in rows]

    def delete_report(self, report_id: str) -> bool:
        with self._tx() as conn:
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
        rows = self._query(sql + " ORDER BY period DESC, uploaded_at DESC", params)
        return [DocumentMeta.model_validate_json(r["meta_json"]) for r in rows]

    def document_facts(self, document_id: str) -> list[FinancialFact]:
        rows = self._query(
            "SELECT fact_json FROM facts WHERE document_id = ? ORDER BY statement_type, period",
            (document_id,),
        )
        return [FinancialFact.model_validate_json(r["fact_json"]) for r in rows]

    def fact_counts(self) -> dict[str, int]:
        rows = self._query("SELECT document_id, COUNT(*) AS n FROM facts GROUP BY document_id")
        return {str(r["document_id"]): int(r["n"]) for r in rows}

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

        def rank(row: sqlite3.Row) -> tuple[int, int, int, int, str, str]:
            return (
                _STATUS_RANK[VerificationStatus(row["status"])],
                -int(row["restated"]),
                0 if row["fact_period"] in own_periods(row["doc_period"]) else 1,
                _AUDIT_RANK.get(AuditStatus(row["audit_status"]), 2),
                _neg(row["doc_period"] or ""),
                _neg(row["uploaded_at"]),
            )

        best: dict[tuple[str, str], tuple[tuple[int, int, int, int, str, str], str]] = {}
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
