"""PostgreSQL schema (SQLAlchemy Core) and engine helpers.

The tables here mirror the Alembic migrations in ``migrations/versions``; a test checks that the
two agree. Only parameterised Core statements touch the database.

Roles: the API connects as ``spinx_app`` (read/write rows, nothing else); migrations run as
``spinx_owner``, which owns the tables. ``spinx_app`` may not change or delete ``audit_log`` rows.

Market data members fetched with their own provider key is keyed by (ticker, provider, date):
the first upload of a session wins, a later one with other values goes to ``market_conflicts``.
A company profile is kept per ticker, the most recently fetched one.

Documents are keyed by the SHA-256 of their file. What members derive from a document is stored
per producing code version: a fact set per ``extractor_version``, one chunk set (the highest
``chunker_version`` wins) with vectors per embedding model, OCR pages per engine. Nothing is
edited in place; a newer version replaces an older one, a repeat of the same version is ignored.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, INET, JSONB, TIMESTAMP, UUID
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.types import UserDefinedType

from spinx_contracts.team import TeamRole

APP_ROLE = "spinx_app"

metadata = MetaData()


def _tstz(name: str, *, nullable: bool = True, now: bool = False) -> Column[object]:
    return Column(
        name,
        TIMESTAMP(timezone=True),
        nullable=nullable,
        server_default=func.now() if now else None,
    )


_ROLES = ", ".join(f"'{r.value}'" for r in TeamRole)

users = Table(
    "users",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column("username", CITEXT(), nullable=False, unique=True),
    Column("display_name", Text()),
    Column("password_hash", Text(), nullable=False),
    Column("role", Text(), nullable=False),
    _tstz("created_at", nullable=False, now=True),
    _tstz("password_changed_at", nullable=False, now=True),
    _tstz("disabled_at"),
    CheckConstraint(f"role IN ({_ROLES})", name="users_role_check"),
)

device_tokens = Table(
    "device_tokens",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")),
    Column(
        "user_id", UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    ),
    Column("token_hash", LargeBinary(), nullable=False, unique=True),  # SHA-256 of the token
    Column("device_name", Text(), nullable=False),
    _tstz("created_at", nullable=False, now=True),
    _tstz("last_used_at", nullable=False, now=True),
    _tstz("expires_at", nullable=False),
    _tstz("revoked_at"),
    Index("ix_device_tokens_user_id", "user_id"),
)

login_attempts = Table(
    "login_attempts",
    metadata,
    Column("id", BigInteger(), Identity(), primary_key=True),
    Column("username", CITEXT(), nullable=False),
    Column("ip", INET()),
    _tstz("at", nullable=False, now=True),
    Column("ok", Boolean(), nullable=False),
    Index("ix_login_attempts_username_at", "username", "at"),
    Index("ix_login_attempts_ip_at", "ip", "at"),
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", BigInteger(), Identity(), primary_key=True),
    _tstz("at", nullable=False, now=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")),
    Column("actor", Text(), nullable=False),  # username, or "admin-cli"
    Column("action", Text(), nullable=False),
    Column("object_type", Text()),
    Column("object_id", Text()),
    Column("ip", INET()),
    Column("detail", JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    Index("ix_audit_log_at", "at"),
    Index("ix_audit_log_user_id_at", "user_id", "at"),
)


class Vector(UserDefinedType[Any]):
    """pgvector's ``vector`` without a fixed dimension (several embedding models coexist).
    Values travel as text (``'[0.1,0.2]'``, cast in SQL), so no client-side codec is needed."""

    cache_ok = True

    def get_col_spec(self, **_kw: Any) -> str:
        return "vector"


ischema_names["vector"] = Vector  # so reflection (the migration test) knows the type


def _uploader() -> Column[object]:
    return Column("uploaded_by", UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))


def _document_fk() -> Column[object]:
    return Column(
        "document_sha256",
        Text(),
        ForeignKey("documents.sha256", ondelete="CASCADE"),
        nullable=False,
    )


documents = Table(
    "documents",
    metadata,
    Column("sha256", Text(), primary_key=True),
    Column("ticker", Text()),
    Column("doc_type", Text(), nullable=False),
    Column("period", Text()),
    Column("size_bytes", BigInteger(), nullable=False),
    Column("page_count", Integer()),
    Column("meta", JSONB(), nullable=False),  # DocumentMeta as the uploader sent it
    _tstz("file_uploaded_at"),  # null until the original is in the blob store
    _uploader(),
    _tstz("uploaded_at", nullable=False, now=True),
    _tstz("withdrawn_at"),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="documents_sha256_check"),
    Index("ix_documents_ticker_period", "ticker", "period"),
)

fact_sets = Table(
    "fact_sets",
    metadata,
    Column("id", BigInteger(), Identity(), primary_key=True),
    _document_fk(),
    Column("extractor_version", Integer(), nullable=False),
    Column("payload_sha256", LargeBinary(), nullable=False),  # tells a true repeat from a clash
    Column("fact_count", Integer(), nullable=False),
    Column("warnings", JSONB(), nullable=False, server_default=text("'[]'::jsonb")),
    _uploader(),
    _tstz("uploaded_at", nullable=False, now=True),
    UniqueConstraint("document_sha256", "extractor_version", name="uq_fact_sets_document_version"),
)

facts = Table(
    "facts",
    metadata,
    Column(
        "fact_set_id",
        BigInteger(),
        ForeignKey("fact_sets.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("fact_id", Text(), primary_key=True),
    Column("ticker", Text(), nullable=False),
    Column("period", Text(), nullable=False),
    Column("statement_type", Text(), nullable=False),
    Column("scope", Text(), nullable=False),
    Column("canonical_code", Text(), nullable=False),
    Column("status", Text(), nullable=False),
    Column("value", Numeric()),
    Column("fact", JSONB(), nullable=False),  # FinancialFact
    Index("ix_facts_lookup", "ticker", "scope", "canonical_code", "period"),
)

chunk_sets = Table(
    "chunk_sets",
    metadata,
    Column("id", BigInteger(), Identity(), primary_key=True),
    Column(
        "document_sha256",
        Text(),
        ForeignKey("documents.sha256", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    ),
    Column("chunker_version", Integer(), nullable=False),
    Column("content_sha256", Text(), nullable=False),  # chunk_set_digest, hex
    Column("params", JSONB(), nullable=False, server_default=text("'{}'::jsonb")),
    Column("chunk_count", Integer(), nullable=False),
    _uploader(),
    _tstz("uploaded_at", nullable=False, now=True),
)

chunks = Table(
    "chunks",
    metadata,
    Column(
        "chunk_set_id",
        BigInteger(),
        ForeignKey("chunk_sets.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("seq", Integer(), primary_key=True),
    Column("document_sha256", Text(), nullable=False),
    Column("ticker", Text()),
    Column("page", Integer(), nullable=False),
    Column("printed_page", Text()),
    Column("heading", Text()),
    Column("text", Text(), nullable=False),
    Index("ix_chunks_ticker", "ticker"),
)

vector_sets = Table(
    "vector_sets",
    metadata,
    Column(
        "chunk_set_id",
        BigInteger(),
        ForeignKey("chunk_sets.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("model_id", Text(), primary_key=True),
    Column("dim", Integer(), nullable=False),
    _uploader(),
    _tstz("uploaded_at", nullable=False, now=True),
)

chunk_vectors = Table(
    "chunk_vectors",
    metadata,
    Column("chunk_set_id", BigInteger(), primary_key=True),
    Column("seq", Integer(), primary_key=True),
    Column("model_id", Text(), primary_key=True),
    Column("embedding", Vector(), nullable=False),
    ForeignKeyConstraint(
        ["chunk_set_id", "seq"],
        ["chunks.chunk_set_id", "chunks.seq"],
        ondelete="CASCADE",
        name="fk_chunk_vectors_chunk",
    ),
    ForeignKeyConstraint(
        ["chunk_set_id", "model_id"],
        ["vector_sets.chunk_set_id", "vector_sets.model_id"],
        ondelete="CASCADE",
        name="fk_chunk_vectors_vector_set",
    ),
)

document_pages = Table(
    "document_pages",
    metadata,
    Column(
        "document_sha256",
        Text(),
        ForeignKey("documents.sha256", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("page", Integer(), primary_key=True),
    Column("engine", Text(), primary_key=True),
    Column("data", JSONB(), nullable=False),  # the client's page-cache JSON, opaque here
    _uploader(),
    _tstz("uploaded_at", nullable=False, now=True),
)


def _contributor() -> Column[object]:
    return Column("contributed_by", UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))


price_bars = Table(
    "price_bars",
    metadata,
    Column("ticker", Text(), primary_key=True),
    Column("provider", Text(), primary_key=True),
    Column("date", Date(), primary_key=True),
    Column("open", Numeric(), nullable=False),
    Column("high", Numeric(), nullable=False),
    Column("low", Numeric(), nullable=False),
    Column("close", Numeric(), nullable=False),
    Column("volume", BigInteger(), nullable=False),
    Column("row", JSONB(), nullable=False),  # PriceBarEOD, with the provider's ApiSource
    _contributor(),
    _tstz("uploaded_at", nullable=False, now=True),
)

foreign_trading = Table(
    "foreign_trading",
    metadata,
    Column("ticker", Text(), primary_key=True),
    Column("provider", Text(), primary_key=True),
    Column("date", Date(), primary_key=True),
    Column("buy_volume", BigInteger(), nullable=False),
    Column("sell_volume", BigInteger(), nullable=False),
    Column("net_volume", BigInteger(), nullable=False),
    Column("net_value", Numeric()),
    Column("row", JSONB(), nullable=False),  # ForeignTradingDay
    _contributor(),
    _tstz("uploaded_at", nullable=False, now=True),
)

company_profiles = Table(
    "company_profiles",
    metadata,
    Column("ticker", Text(), primary_key=True),
    Column("profile", JSONB(), nullable=False),  # CompanyProfile
    _tstz("fetched_at", nullable=False),
    _contributor(),
    _tstz("uploaded_at", nullable=False, now=True),
)

market_conflicts = Table(
    "market_conflicts",
    metadata,
    Column("id", BigInteger(), Identity(), primary_key=True),
    Column("dataset", Text(), nullable=False),  # eod | foreign
    Column("ticker", Text(), nullable=False),
    Column("provider", Text(), nullable=False),
    Column("date", Date(), nullable=False),
    Column("existing", JSONB(), nullable=False),
    Column("incoming", JSONB(), nullable=False),
    Column("incoming_sha256", Text(), nullable=False),  # one row per distinct differing value
    _contributor(),
    _tstz("at", nullable=False, now=True),
    CheckConstraint("dataset IN ('eod', 'foreign')", name="market_conflicts_dataset_check"),
    UniqueConstraint(
        "dataset", "ticker", "provider", "date", "incoming_sha256", name="uq_market_conflicts_value"
    ),
    Index("ix_market_conflicts_at", "at"),
)


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)
