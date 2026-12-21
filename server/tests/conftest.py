"""Server tests run against a real PostgreSQL with pgvector (see deploy/docker-compose.test.yml).

``SPINX_SERVER_TEST_DATABASE_URL`` is a superuser URL of that server. The session gets its own
database, migrated to the latest revision, and every test starts from empty tables. Without the
variable, tests that need a database are skipped.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.team import CLIENT_VERSION_HEADER, PROTOCOL_HEADER, TeamRole
from spinx_server.app import create_app
from spinx_server.config import ServerSettings
from spinx_server.db import make_engine, metadata, users
from spinx_server.migrate import upgrade
from spinx_server.security import hash_password

ADMIN_URL_ENV = "SPINX_SERVER_TEST_DATABASE_URL"
CLIENT_HEADERS = {PROTOCOL_HEADER: "1", CLIENT_VERSION_HEADER: "0.1.0"}
CLIENT_IP = "203.0.113.5"
PASSWORD = "correct horse battery staple"


def _plain(url: str) -> str:
    """asyncpg wants postgresql://, SQLAlchemy postgresql+asyncpg://."""
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


async def admin_execute(admin_url: str, *statements: str) -> None:
    conn = await asyncpg.connect(_plain(admin_url))
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


async def create_database_async(admin_url: str) -> str:
    name = f"spinx_test_{secrets.token_hex(4)}"
    await admin_execute(admin_url, f'CREATE DATABASE "{name}"')
    return make_url(admin_url).set(database=name).render_as_string(hide_password=False)


async def drop_database_async(admin_url: str, url: str) -> None:
    name = make_url(url).database
    await admin_execute(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def create_database(admin_url: str) -> str:
    return asyncio.run(create_database_async(admin_url))


def drop_database(admin_url: str, url: str) -> None:
    asyncio.run(drop_database_async(admin_url, url))


@pytest.fixture(scope="session")
def admin_url() -> str:
    url = os.environ.get(ADMIN_URL_ENV)
    if not url:
        pytest.skip(f"{ADMIN_URL_ENV} is not set: no PostgreSQL to test against")
    return url


@pytest.fixture(scope="session")
def database_url(admin_url: str) -> Iterator[str]:
    url = create_database(admin_url)
    try:
        upgrade(url)
        yield url
    finally:
        drop_database(admin_url, url)


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(database_url)
    tables = ", ".join(t.name for t in metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield engine
    await engine.dispose()


def settings_for(database_url: str, **overrides: Any) -> ServerSettings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "login_delay_base_s": 0,
        "log_json": False,
        "log_level": "warning",
        "max_extractor_version": 10,  # tests use versions up to 10; the cap has its own test
    }
    values.update(overrides)
    # None: the server's own default (e.g. max_extractor_version=None)
    return ServerSettings(**{k: v for k, v in values.items() if v is not None})


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> ServerSettings:
    return settings_for(database_url, blob_dir=tmp_path / "blobs")


@pytest.fixture
async def app(settings: ServerSettings, engine: AsyncEngine) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def client_for(app: FastAPI, ip: str = CLIENT_IP, **kwargs: Any) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    kwargs.setdefault("headers", CLIENT_HEADERS)
    return httpx.AsyncClient(transport=transport, base_url="http://test", **kwargs)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(app) as client:
        yield client


async def make_user(
    engine: AsyncEngine,
    username: str = "alice",
    *,
    password: str = PASSWORD,
    role: TeamRole = TeamRole.MEMBER,
    password_hash: str | None = None,
) -> uuid.UUID:
    async with engine.begin() as conn:
        user_id: uuid.UUID = (
            await conn.execute(
                insert(users)
                .values(
                    username=username,
                    display_name=username.title(),
                    password_hash=password_hash or hash_password(password),
                    role=role.value,
                )
                .returning(users.c.id)
            )
        ).scalar_one()
    return user_id


async def login(
    client: httpx.AsyncClient,
    username: str = "alice",
    password: str = PASSWORD,
    device_name: str = "Máy A",
) -> httpx.Response:
    return await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password, "device_name": device_name},
    )


async def token_for(client: httpx.AsyncClient, username: str = "alice") -> str:
    response = await login(client, username)
    assert response.status_code == 200, response.text
    token: str = response.json()["token"]
    return token


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
