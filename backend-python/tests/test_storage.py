"""SQLite store: document round-trip, fact precedence across documents, market cache."""

from __future__ import annotations

import datetime as dt
import sqlite3
from decimal import Decimal
from pathlib import Path

from spinx_backend.documents.assemble import RESTATED_NOTE
from spinx_backend.documents.ingest import ingest_pages
from spinx_backend.rag.chunking import Chunk
from spinx_backend.rag.store import ChunkStore
from spinx_backend.storage.db import SCHEMA_VERSION, Database, database_path
from spinx_contracts.common import ApiSource, DocumentSource, Exchange, VerificationStatus
from spinx_contracts.documents import DocumentMeta, IngestStatus
from spinx_contracts.financials import (
    AccountingRegime,
    AuditStatus,
    FinancialFact,
    FinancialStatement,
    LineItem,
    ReportScope,
    StatementType,
    Unit,
)
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from tests.synthetic_report import enterprise_report

NOW = dt.datetime(2026, 12, 16, tzinfo=dt.UTC)


def _meta(doc_id: str, period: str, audit: AuditStatus, uploaded: int = 0) -> DocumentMeta:
    return DocumentMeta(
        id=doc_id,
        file_name=f"{doc_id[:4]}.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        ticker="ABC",
        period=period,
        audit_status=audit,
        ingest_status=IngestStatus.DONE,
        uploaded_at=NOW + dt.timedelta(minutes=uploaded),
    )


def _statement(
    doc_id: str,
    period: str,
    value: int,
    *,
    status: VerificationStatus = VerificationStatus.VERIFIED,
    restated: bool = False,
) -> FinancialStatement:
    fact = FinancialFact(
        id=f"{doc_id[:12]}-IS.NET_PROFIT-{period}",
        ticker="ABC",
        period=period,
        statement_type=StatementType.INCOME_STATEMENT,
        scope=ReportScope.CONSOLIDATED,
        regime=AccountingRegime.TT200_2014,
        line_item=LineItem(canonical_code="IS.NET_PROFIT", label_vi="LNST"),
        value=Decimal(value),
        unit=Unit.VND,
        status=status,
        sources=[DocumentSource(document_id=doc_id, file_name="x.pdf", page=3)],
        validation_notes=[RESTATED_NOTE] if restated else [],
    )
    return FinancialStatement(
        ticker="ABC",
        period=period,
        statement_type=StatementType.INCOME_STATEMENT,
        scope=ReportScope.CONSOLIDATED,
        regime=AccountingRegime.TT200_2014,
        facts=[fact],
    )


def _best(db: Database, period: str) -> Decimal | None:
    return db.best_facts("ABC")[("IS.NET_PROFIT", period)].value


def test_ingested_document_round_trip(tmp_path: Path) -> None:
    pages = enterprise_report()
    result = ingest_pages(
        pages, document_id="ef" * 32, file_name="ABC.pdf", size_bytes=9, page_count=6, ticker="ABC"
    )
    db = Database(database_path(tmp_path))
    db.save_document(result.meta, result.assembly.statements, result.warnings)
    assert db.get_document("ef" * 32) == result.meta
    facts = db.document_facts("ef" * 32)
    assert len(facts) == result.assembly.fact_count
    assert db.tickers() == ["ABC"]
    best = db.best_facts("ABC")
    assert best[("BS.TOTAL_ASSETS", "2025FY")].value == Decimal(1_500_000_000)
    # re-ingest replaces instead of duplicating
    db.save_document(result.meta, result.assembly.statements, result.warnings)
    assert len(db.document_facts("ef" * 32)) == len(facts)
    assert db.delete_document("ef" * 32)
    assert db.document_facts("ef" * 32) == []
    db.close()


def test_fact_precedence(tmp_path: Path) -> None:
    db = Database(tmp_path / "x.sqlite")
    quarterly, annual, next_year = "a1" * 32, "b2" * 32, "c3" * 32
    # Q4 report (unaudited) and the audited annual report both report 2025FY
    db.save_document(
        _meta(quarterly, "2025FY", AuditStatus.UNAUDITED), [_statement(quarterly, "2025FY", 90)]
    )
    db.save_document(
        _meta(annual, "2025FY", AuditStatus.AUDITED, 1), [_statement(annual, "2025FY", 100)]
    )
    assert _best(db, "2025FY") == 100  # audited wins
    # next year's comparative column, not restated: the primary-period document still wins
    db.save_document(
        _meta(next_year, "2026FY", AuditStatus.AUDITED, 2), [_statement(next_year, "2025FY", 95)]
    )
    assert _best(db, "2025FY") == 100
    # ... unless it is marked restated
    db.save_document(
        _meta(next_year, "2026FY", AuditStatus.AUDITED, 2),
        [_statement(next_year, "2025FY", 97, restated=True)],
    )
    assert _best(db, "2025FY") == 97
    # a conflict never beats a usable value
    db.save_document(
        _meta(next_year, "2026FY", AuditStatus.AUDITED, 2),
        [_statement(next_year, "2025FY", 1, status=VerificationStatus.CONFLICT, restated=True)],
    )
    assert _best(db, "2025FY") == 100


def test_market_cache(tmp_path: Path) -> None:
    db = Database(tmp_path / "x.sqlite")
    source = ApiSource(provider="dnse", dataset="price/ohlc", fetched_at=NOW)
    bars = [
        PriceBarEOD(
            ticker="ABC",
            date=dt.date(2026, 12, d),
            open=Decimal(1),
            high=Decimal(2),
            low=Decimal(1),
            close=Decimal(2),
            volume=10,
            traded_value=None,
            adjusted=None,
            sources=[source],
        )
        for d in (1, 2, 3)
    ]
    db.upsert_prices(bars)
    db.upsert_prices(bars[:1])
    assert db.prices("ABC", dt.date(2026, 12, 2), dt.date(2026, 12, 31)) == bars[1:]
    row = ForeignTradingDay(
        ticker="ABC",
        date=dt.date(2026, 12, 1),
        buy_volume=5,
        sell_volume=2,
        buy_value=Decimal(10),
        sell_value=Decimal(4),
        net_volume=3,
        net_value=Decimal(6),
        sources=[source],
    )
    db.upsert_foreign([row])
    assert db.foreign("ABC", dt.date(2026, 12, 1), dt.date(2026, 12, 1)) == [row]
    profile = CompanyProfile(ticker="ABC", name_vi="ABC", exchange=Exchange.HOSE, sources=[source])
    db.save_profile(profile, NOW)
    assert db.profile("ABC") == (profile, NOW)
    assert db.profile("XYZ") is None


def test_later_reporting_period_wins_chronologically(tmp_path: Path) -> None:
    """Tier 5 compares period ends, not strings ("2025Q1" > "2025H1" as text)."""
    db = Database(tmp_path / "x.sqlite")
    q1, h1, nine = "d4" * 32, "e5" * 32, "f6" * 32
    # 2024FY appears only as a comparative column in each of them (same status and audit)
    db.save_document(_meta(q1, "2025Q1", AuditStatus.UNAUDITED), [_statement(q1, "2024FY", 1)])
    db.save_document(_meta(h1, "2025H1", AuditStatus.UNAUDITED), [_statement(h1, "2024FY", 2)])
    assert _best(db, "2024FY") == 2  # H1 (ends 30/06) is newer than Q1 (ends 31/03)
    db.save_document(_meta(nine, "20259M", AuditStatus.UNAUDITED), [_statement(nine, "2024FY", 3)])
    assert _best(db, "2024FY") == 3  # 9M (ends 30/09) is newer than H1
    assert [d.period for d in db.list_documents("ABC")] == ["20259M", "2025H1", "2025Q1"]
    db.close()


def _index(db: Database, document_id: str) -> None:
    ChunkStore(db).replace_chunks(
        document_id,
        "ABC",
        [Chunk(seq=0, page=1, printed_page=None, heading=None, text="doanh thu")],
    )


def _fts_rows(db: Database) -> int:
    return int(db.query("SELECT COUNT(*) AS n FROM chunks_fts")[0]["n"])


def test_reingest_leaves_no_stale_keyword_index_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / "x.sqlite")
    doc = "a7" * 32
    for _ in range(2):  # ingest, then re-ingest the same file
        db.save_document(_meta(doc, "2025FY", AuditStatus.AUDITED), [_statement(doc, "2025FY", 1)])
        _index(db, doc)
    assert _fts_rows(db) == 1
    assert len(ChunkStore(db).keyword_ranking("doanh thu", None, None)) == 1
    db.delete_document(doc)
    assert _fts_rows(db) == 0
    db.close()


def test_old_database_is_upgraded_in_place(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    db = Database(path)
    doc = "b8" * 32
    db.save_document(_meta(doc, "2025FY", AuditStatus.AUDITED), [_statement(doc, "2025FY", 7)])
    _index(db, doc)
    db.close()
    # what a build before versioning left behind: version unset, stale duplicate index rows
    raw = sqlite3.connect(path)
    raw.execute(
        "INSERT INTO chunks_fts (chunk_id, folded) VALUES (?, 'cu')", (f"{doc[:16]}-00000",)
    )
    raw.execute("INSERT INTO chunks_fts (chunk_id, folded) VALUES ('gone-00001', 'mat')")
    raw.execute("PRAGMA user_version = 0")
    raw.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    raw.commit()
    raw.close()

    db = Database(path)
    assert db.schema_version() == SCHEMA_VERSION
    assert db.query("SELECT value FROM meta WHERE key = 'schema_version'")[0]["value"] == str(
        SCHEMA_VERSION
    )
    assert _fts_rows(db) == 1  # rebuilt from the chunks
    assert _best(db, "2025FY") == 7  # data untouched
    assert db.get_document(doc) is not None
    db.close()


def test_database_from_a_newer_build_still_opens(tmp_path: Path) -> None:
    path = tmp_path / "new.sqlite"
    Database(path).close()
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 99")
    raw.commit()
    raw.close()
    db = Database(path)
    assert db.schema_version() == 99  # never downgraded
    db.close()


def test_a_version_4_database_gains_the_portfolio_tables(tmp_path: Path) -> None:
    path = tmp_path / "v4.sqlite"
    db = Database(path)
    doc = "c9" * 32
    db.save_document(_meta(doc, "2025FY", AuditStatus.AUDITED), [_statement(doc, "2025FY", 7)])
    db.close()
    raw = sqlite3.connect(path)  # what the build before the portfolio left behind
    for table in ("portfolio_transactions", "portfolio_imports", "portfolios"):
        raw.execute(f"DROP TABLE {table}")
    raw.execute("PRAGMA user_version = 4")
    raw.commit()
    raw.close()

    db = Database(path)
    assert db.schema_version() == SCHEMA_VERSION == 5
    tables = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"portfolios", "portfolio_imports", "portfolio_transactions"} <= tables
    assert _best(db, "2025FY") == 7  # data untouched
    db.close()
