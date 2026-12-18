"""PostgreSQL schema (SQLAlchemy Core) and engine helpers.

The tables here mirror the Alembic migrations in ``migrations/versions``; a test checks that the
two agree. Only parameterised Core statements touch the database.

Roles: the API connects as ``spinx_app`` (read/write rows, nothing else); migrations run as
``spinx_owner``, which owns the tables. ``spinx_app`` may not change or delete ``audit_log`` rows.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    MetaData,
    Table,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, INET, JSONB, TIMESTAMP, UUID
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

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


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)
