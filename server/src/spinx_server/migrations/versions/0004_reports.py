"""Analysis reports members shared, and the documents their citations point to.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _tstz(name: str, *, nullable: bool = True, now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        pg.TIMESTAMP(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if now else None,
    )


def upgrade() -> None:
    op.create_table(
        "reports",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("ticker", sa.Text()),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("author_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        _tstz("created_at", nullable=False),
        _tstz("shared_at", nullable=False, now=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("grounding_passed", sa.Boolean(), nullable=False),
        sa.Column("citation_count", sa.Integer(), nullable=False),
        sa.Column("report", pg.JSONB(), nullable=False),
        _tstz("withdrawn_at"),
        sa.Column(
            "withdrawn_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")
        ),
    )
    op.create_index("ix_reports_ticker_shared_at", "reports", ["ticker", "shared_at"])
    op.create_index("ix_reports_shared_at", "reports", ["shared_at"])
    op.create_table(
        "report_documents",
        sa.Column(
            "report_id",
            sa.Text(),
            sa.ForeignKey("reports.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "document_sha256", sa.Text(), sa.ForeignKey("documents.sha256"), primary_key=True
        ),
    )
    op.create_index("ix_report_documents_document", "report_documents", ["document_sha256"])


def downgrade() -> None:
    op.drop_table("report_documents")
    op.drop_table("reports")
