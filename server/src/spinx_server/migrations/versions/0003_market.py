"""Market data members fetched with their own provider key, and the log of differing values.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _tstz(name: str, *, nullable: bool = True, now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        pg.TIMESTAMP(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if now else None,
    )


def _contributor() -> sa.Column[object]:
    return sa.Column(
        "contributed_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")
    )


def _session_key() -> list[sa.Column[object]]:
    return [
        sa.Column("ticker", sa.Text(), primary_key=True),
        sa.Column("provider", sa.Text(), primary_key=True),
        sa.Column("date", sa.Date(), primary_key=True),
    ]


def upgrade() -> None:
    op.create_table(
        "price_bars",
        *_session_key(),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=False),
        sa.Column("row", pg.JSONB(), nullable=False),
        _contributor(),
        _tstz("uploaded_at", nullable=False, now=True),
    )
    op.create_table(
        "foreign_trading",
        *_session_key(),
        sa.Column("buy_volume", sa.BigInteger(), nullable=False),
        sa.Column("sell_volume", sa.BigInteger(), nullable=False),
        sa.Column("net_volume", sa.BigInteger(), nullable=False),
        sa.Column("net_value", sa.Numeric()),
        sa.Column("row", pg.JSONB(), nullable=False),
        _contributor(),
        _tstz("uploaded_at", nullable=False, now=True),
    )
    op.create_table(
        "company_profiles",
        sa.Column("ticker", sa.Text(), primary_key=True),
        sa.Column("profile", pg.JSONB(), nullable=False),
        _tstz("fetched_at", nullable=False),
        _contributor(),
        _tstz("uploaded_at", nullable=False, now=True),
    )
    op.create_table(
        "market_conflicts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("ticker", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("existing", pg.JSONB(), nullable=False),
        sa.Column("incoming", pg.JSONB(), nullable=False),
        sa.Column("incoming_sha256", sa.Text(), nullable=False),
        _contributor(),
        _tstz("at", nullable=False, now=True),
        sa.CheckConstraint("dataset IN ('eod', 'foreign')", name="market_conflicts_dataset_check"),
        sa.UniqueConstraint(
            "dataset",
            "ticker",
            "provider",
            "date",
            "incoming_sha256",
            name="uq_market_conflicts_value",
        ),
    )
    op.create_index("ix_market_conflicts_at", "market_conflicts", ["at"])


def downgrade() -> None:
    for table in ("market_conflicts", "company_profiles", "foreign_trading", "price_bars"):
        op.drop_table(table)
