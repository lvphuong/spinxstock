"""Alembic migrations on fresh databases: they match ``db.py``, reverse cleanly, and keep the API
role from rewriting the audit log."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import asyncpg
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import Connection

from spinx_server.db import make_engine, metadata
from spinx_server.migrate import downgrade, upgrade
from tests.conftest import _plain, admin_execute, create_database, drop_database


@pytest.fixture
def fresh_url(admin_url: str) -> Iterator[str]:
    url = create_database(admin_url)
    try:
        yield url
    finally:
        drop_database(admin_url, url)


def _diff(url: str) -> list[object]:
    def compare(conn: Connection) -> list[object]:
        return list(compare_metadata(MigrationContext.configure(conn), metadata))

    async def run() -> list[object]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(compare)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _tables(url: str) -> set[str]:
    async def run() -> set[str]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
                return {r[0] for r in rows}
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_migrations_build_exactly_the_schema_module(fresh_url: str) -> None:
    upgrade(fresh_url)
    assert _diff(fresh_url) == []
    assert _tables(fresh_url) >= {"users", "device_tokens", "login_attempts", "audit_log"}


def test_migrations_reverse_and_reapply(fresh_url: str) -> None:
    upgrade(fresh_url)
    downgrade(fresh_url, "base")
    assert _tables(fresh_url) == {"alembic_version"}
    upgrade(fresh_url)
    assert _diff(fresh_url) == []


def test_api_role_can_append_to_the_audit_log_but_not_rewrite_it(
    admin_url: str, fresh_url: str
) -> None:
    async def prepare() -> None:
        # what deploy/initdb does: the API role gets row rights on the owner's future tables
        await admin_execute(
            admin_url,
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'spinx_app') "
            "THEN CREATE ROLE spinx_app NOLOGIN; END IF; END $$",
        )
        await admin_execute(
            fresh_url,
            "GRANT USAGE ON SCHEMA public TO spinx_app",
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO spinx_app",
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "GRANT USAGE, SELECT ON SEQUENCES TO spinx_app",
        )

    asyncio.run(prepare())
    upgrade(fresh_url)

    async def as_app_role() -> None:
        conn = await asyncpg.connect(_plain(fresh_url))
        try:
            await conn.execute("SET ROLE spinx_app")
            await conn.execute("INSERT INTO audit_log (actor, action) VALUES ('t', 'test')")
            await conn.execute("UPDATE users SET display_name = 'x'")  # other tables: allowed
            for statement in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log"):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(statement)
        finally:
            await conn.close()

    asyncio.run(as_app_role())
