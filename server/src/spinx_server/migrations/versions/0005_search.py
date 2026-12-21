"""Keyword search: folded text and a tsvector for chunks and reports.

The folded text comes from the same function the app uses for its own index
(``spinx_contracts.text``), so existing rows are folded here in Python, in batches.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

from spinx_contracts.report import Report, report_search_text
from spinx_contracts.text import chunk_search_text

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

BATCH = 2_000
TABLES = ("chunks", "reports")


def _fold_chunks(bind: sa.Connection) -> None:
    last = (-1, -1)
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT chunk_set_id, seq, heading, text FROM chunks "
                "WHERE (chunk_set_id, seq) > (:c, :s) ORDER BY chunk_set_id, seq LIMIT :n"
            ),
            {"c": last[0], "s": last[1], "n": BATCH},
        ).all()
        if not rows:
            return
        bind.execute(
            sa.text("UPDATE chunks SET folded = :f WHERE chunk_set_id = :c AND seq = :s"),
            [
                {"f": chunk_search_text(r.heading, r.text), "c": r.chunk_set_id, "s": r.seq}
                for r in rows
            ],
        )
        last = (rows[-1].chunk_set_id, rows[-1].seq)


def _fold_reports(bind: sa.Connection) -> None:
    rows = bind.execute(sa.text("SELECT id, report::text AS body FROM reports")).all()
    if rows:
        bind.execute(
            sa.text("UPDATE reports SET folded = :f WHERE id = :id"),
            [
                {"f": report_search_text(Report.model_validate_json(r.body)), "id": r.id}
                for r in rows
            ],
        )


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table, sa.Column("folded", sa.Text(), nullable=False, server_default=sa.text("''"))
        )
    bind = op.get_bind()
    _fold_chunks(bind)
    _fold_reports(bind)
    for table in TABLES:
        op.add_column(
            table,
            sa.Column(
                "tsv",
                pg.TSVECTOR(),
                sa.Computed("to_tsvector('simple'::regconfig, folded)", persisted=True),
            ),
        )
        op.create_index(f"ix_{table}_tsv", table, ["tsv"], postgresql_using="gin")


def downgrade() -> None:
    for table in TABLES:
        op.drop_index(f"ix_{table}_tsv", table_name=table)
        op.drop_column(table, "tsv")
        op.drop_column(table, "folded")
