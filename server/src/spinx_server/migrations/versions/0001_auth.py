"""Extensions and the sign-in tables: users, device tokens, login attempts, audit log.

Revision ID: 0001
Revises:
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0001"
down_revision = None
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
    # In production the init script creates these as superuser; here they are a no-op then.
    for extension in ("citext", "unaccent", "vector"):
        op.execute(f"CREATE EXTENSION IF NOT EXISTS {extension}")

    op.create_table(
        "users",
        sa.Column(
            "id",
            pg.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("username", pg.CITEXT(), nullable=False, unique=True),
        sa.Column("display_name", sa.Text()),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        _tstz("created_at", nullable=False, now=True),
        _tstz("password_changed_at", nullable=False, now=True),
        _tstz("disabled_at"),
        sa.CheckConstraint("role IN ('admin', 'member', 'reader')", name="users_role_check"),
    )
    op.create_table(
        "device_tokens",
        sa.Column(
            "id",
            pg.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False, unique=True),
        sa.Column("device_name", sa.Text(), nullable=False),
        _tstz("created_at", nullable=False, now=True),
        _tstz("last_used_at", nullable=False, now=True),
        _tstz("expires_at", nullable=False),
        _tstz("revoked_at"),
    )
    op.create_index("ix_device_tokens_user_id", "device_tokens", ["user_id"])
    op.create_table(
        "login_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("username", pg.CITEXT(), nullable=False),
        sa.Column("ip", pg.INET()),
        _tstz("at", nullable=False, now=True),
        sa.Column("ok", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_login_attempts_username_at", "login_attempts", ["username", "at"])
    op.create_index("ix_login_attempts_ip_at", "login_attempts", ["ip", "at"])
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        _tstz("at", nullable=False, now=True),
        sa.Column("user_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("object_type", sa.Text()),
        sa.Column("object_id", sa.Text()),
        sa.Column("ip", pg.INET()),
        sa.Column("detail", pg.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_audit_log_at", "audit_log", ["at"])
    op.create_index("ix_audit_log_user_id_at", "audit_log", ["user_id", "at"])
    # The API role may append to the audit log but not rewrite it. (Its other rights come from
    # the default privileges the init script grants; the role is absent in test databases.)
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'spinx_app') THEN
                REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM spinx_app;
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    for table in ("audit_log", "login_attempts", "device_tokens", "users"):
        op.drop_table(table)
