"""Documents and what members derive from them: fact sets, chunk sets with vectors, OCR pages.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from spinx_server.db import Vector

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _tstz(name: str, *, nullable: bool = True, now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        pg.TIMESTAMP(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if now else None,
    )


def _uploader() -> sa.Column[object]:
    return sa.Column(
        "uploaded_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")
    )


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("sha256", sa.Text(), primary_key=True),
        sa.Column("ticker", sa.Text()),
        sa.Column("doc_type", sa.Text(), nullable=False),
        sa.Column("period", sa.Text()),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("page_count", sa.Integer()),
        sa.Column("meta", pg.JSONB(), nullable=False),
        _tstz("file_uploaded_at"),
        _uploader(),
        _tstz("uploaded_at", nullable=False, now=True),
        _tstz("withdrawn_at"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="documents_sha256_check"),
    )
    op.create_index("ix_documents_ticker_period", "documents", ["ticker", "period"])

    op.create_table(
        "fact_sets",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "document_sha256",
            sa.Text(),
            sa.ForeignKey("documents.sha256", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        sa.Column("payload_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("fact_count", sa.Integer(), nullable=False),
        sa.Column("warnings", pg.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        _uploader(),
        _tstz("uploaded_at", nullable=False, now=True),
        sa.UniqueConstraint(
            "document_sha256", "extractor_version", name="uq_fact_sets_document_version"
        ),
    )
    op.create_table(
        "facts",
        sa.Column(
            "fact_set_id",
            sa.BigInteger(),
            sa.ForeignKey("fact_sets.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("fact_id", sa.Text(), primary_key=True),
        sa.Column("ticker", sa.Text(), nullable=False),
        sa.Column("period", sa.Text(), nullable=False),
        sa.Column("statement_type", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("canonical_code", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("value", sa.Numeric()),
        sa.Column("fact", pg.JSONB(), nullable=False),
    )
    op.create_index("ix_facts_lookup", "facts", ["ticker", "scope", "canonical_code", "period"])

    op.create_table(
        "chunk_sets",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "document_sha256",
            sa.Text(),
            sa.ForeignKey("documents.sha256", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("chunker_version", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("params", pg.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        _uploader(),
        _tstz("uploaded_at", nullable=False, now=True),
    )
    op.create_table(
        "chunks",
        sa.Column(
            "chunk_set_id",
            sa.BigInteger(),
            sa.ForeignKey("chunk_sets.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("document_sha256", sa.Text(), nullable=False),
        sa.Column("ticker", sa.Text()),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("printed_page", sa.Text()),
        sa.Column("heading", sa.Text()),
        sa.Column("text", sa.Text(), nullable=False),
    )
    op.create_index("ix_chunks_ticker", "chunks", ["ticker"])
    op.create_table(
        "vector_sets",
        sa.Column(
            "chunk_set_id",
            sa.BigInteger(),
            sa.ForeignKey("chunk_sets.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("model_id", sa.Text(), primary_key=True),
        sa.Column("dim", sa.Integer(), nullable=False),
        _uploader(),
        _tstz("uploaded_at", nullable=False, now=True),
    )
    op.create_table(
        "chunk_vectors",
        sa.Column("chunk_set_id", sa.BigInteger(), primary_key=True),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("model_id", sa.Text(), primary_key=True),
        sa.Column("embedding", Vector(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chunk_set_id", "seq"],
            ["chunks.chunk_set_id", "chunks.seq"],
            ondelete="CASCADE",
            name="fk_chunk_vectors_chunk",
        ),
        sa.ForeignKeyConstraint(
            ["chunk_set_id", "model_id"],
            ["vector_sets.chunk_set_id", "vector_sets.model_id"],
            ondelete="CASCADE",
            name="fk_chunk_vectors_vector_set",
        ),
    )
    op.create_table(
        "document_pages",
        sa.Column(
            "document_sha256",
            sa.Text(),
            sa.ForeignKey("documents.sha256", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("page", sa.Integer(), primary_key=True),
        sa.Column("engine", sa.Text(), primary_key=True),
        sa.Column("data", pg.JSONB(), nullable=False),
        _uploader(),
        _tstz("uploaded_at", nullable=False, now=True),
    )


def downgrade() -> None:
    for table in (
        "document_pages",
        "chunk_vectors",
        "vector_sets",
        "chunks",
        "chunk_sets",
        "facts",
        "fact_sets",
        "documents",
    ):
        op.drop_table(table)
