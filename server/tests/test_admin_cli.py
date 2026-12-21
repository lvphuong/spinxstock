"""``spinx-admin`` against PostgreSQL. The CLI runs its own event loop, so it runs in a thread."""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_server.admin_cli import main
from spinx_server.db import audit_log, device_tokens, users
from spinx_server.migrate import head_revision
from tests.conftest import PASSWORD, bearer, login, token_for


@dataclass
class Result:
    code: int
    out: str
    err: str


@pytest.fixture
def cli_env(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPINX_SERVER_DATABASE_URL", database_url)


async def run(*argv: str, stdin: str = "") -> Result:
    out, err = io.StringIO(), io.StringIO()
    code = await asyncio.to_thread(main, list(argv), stdin=io.StringIO(stdin), out=out, err=err)
    return Result(code, out.getvalue(), err.getvalue())


async def create(name: str = "alice", *extra: str, password: str = PASSWORD) -> Result:
    return await run("create-user", name, "--password-stdin", *extra, stdin=password + "\n")


pytestmark = pytest.mark.usefixtures("cli_env")


async def test_created_user_can_sign_in(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    result = await create("alice", "--role", "admin", "--display-name", "Nguyễn Văn A")
    assert result.code == 0, result.err
    response = await login(client)
    assert response.status_code == 200
    assert response.json()["user"] == {
        "id": response.json()["user"]["id"],
        "username": "alice",
        "display_name": "Nguyễn Văn A",
        "role": "admin",
    }
    async with engine.connect() as conn:
        row = (await conn.execute(select(audit_log.c.actor, audit_log.c.detail))).first()
    assert row is not None
    assert row.actor == "admin-cli"
    assert PASSWORD not in str(row.detail)


async def test_create_user_refuses_bad_input(engine: AsyncEngine) -> None:
    assert (await create("alice")).code == 0
    duplicate = await create("ALICE")  # usernames are case-insensitive
    assert duplicate.code == 1
    assert "Đã có" in duplicate.err
    short = await create("bob", password="short")
    assert short.code == 1
    assert "12" in short.err
    bad_name = await create("bob smith")
    assert bad_name.code == 1
    async with engine.connect() as conn:
        assert (await conn.execute(select(users.c.username))).scalars().all() == ["alice"]


async def test_set_password_revokes_sessions_unless_asked_not_to(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await create()
    token = await token_for(client)
    new_password = "a much better passphrase"
    result = await run("set-password", "alice", "--password-stdin", stdin=new_password + "\n")
    assert result.code == 0, result.err
    assert "thu hồi 1" in result.out
    assert (await client.get("/api/v1/me", headers=bearer(token))).status_code == 401
    assert (await login(client)).status_code == 401
    kept = await token_for_password(client, new_password)
    again = await run(
        "set-password", "alice", "--password-stdin", "--keep-tokens", stdin=PASSWORD + "\n"
    )
    assert again.code == 0
    assert (await client.get("/api/v1/me", headers=bearer(kept))).status_code == 200


async def token_for_password(client: httpx.AsyncClient, password: str) -> str:
    response = await login(client, password=password)
    assert response.status_code == 200, response.text
    token: str = response.json()["token"]
    return token


async def test_disable_and_enable(client: httpx.AsyncClient) -> None:
    await create()
    token = await token_for(client)
    assert (await run("disable-user", "alice")).code == 0
    assert (await client.get("/api/v1/me", headers=bearer(token))).status_code == 401
    assert (await login(client)).status_code == 401
    assert (await run("enable-user", "alice")).code == 0
    assert (await login(client)).status_code == 200


async def test_set_role(client: httpx.AsyncClient) -> None:
    await create()
    assert (await run("set-role", "alice", "reader")).code == 0
    assert (await login(client)).json()["user"]["role"] == "reader"
    assert (await run("set-role", "nobody", "reader")).code == 1


async def test_unlock_user_lifts_a_lockout(client: httpx.AsyncClient) -> None:
    await create()
    for _ in range(5):
        await login(client, password="guess")
    assert (await login(client)).status_code == 429
    result = await run("unlock-user", "alice")
    assert result.code == 0
    assert "5" in result.out
    assert (await login(client)).status_code == 200


async def test_tokens_can_be_listed_and_revoked(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await create()
    first = await token_for(client)
    second = await token_for(client)
    listing = await run("list-tokens", "alice")
    assert listing.code == 0
    assert listing.out.count("Máy A") == 2
    async with engine.connect() as conn:
        token_id = (
            await conn.execute(
                select(device_tokens.c.id).order_by(device_tokens.c.created_at).limit(1)
            )
        ).scalar_one()
    assert (await run("revoke-token", str(token_id))).code == 0
    assert (await run("revoke-token", str(token_id))).code == 1  # already revoked
    assert (await run("revoke-token", "not-a-uuid")).code == 1
    assert (await client.get("/api/v1/me", headers=bearer(first))).status_code == 401
    assert (await client.get("/api/v1/me", headers=bearer(second))).status_code == 200
    assert (await run("list-tokens", "alice")).out.count("Máy A") == 1
    assert (await run("list-tokens", "alice", "--all")).out.count("Máy A") == 2
    assert "thu hồi 1" in (await run("revoke-tokens", "alice")).out
    assert (await client.get("/api/v1/me", headers=bearer(second))).status_code == 401


async def test_list_users_and_stats(client: httpx.AsyncClient) -> None:
    await create("alice")
    await create("bob", "--role", "reader")
    await token_for(client)
    await login(client, password="guess")
    await run("disable-user", "bob")
    users_out = (await run("list-users")).out
    assert "alice" in users_out
    assert "reader" in users_out
    assert "khoá" in users_out
    stats = (await run("stats")).out
    assert "2 (1 bị khoá)" in stats
    assert "1 thành công, 1 sai" in stats
    assert "báo cáo nhóm:        0 (0 đã rút)" in stats


async def test_check_reports_schema_and_pgvector(engine: AsyncEngine) -> None:
    result = await run("check")
    assert result.code == 0, result.out
    assert "pgvector: 0.8" in result.out
    assert "superuser!" in result.out  # tests connect as postgres


async def test_migrate_is_idempotent(engine: AsyncEngine) -> None:
    result = await run("migrate")
    assert result.code == 0
    assert head_revision() in result.out
    async with engine.connect() as conn:
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    assert version == head_revision()


async def test_missing_database_url_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPINX_SERVER_DATABASE_URL")
    result = await run("stats")
    assert result.code == 1
    assert "SPINX_SERVER_DATABASE_URL" in result.err


async def test_market_conflicts_and_purge(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    from tests.test_market import EOD, PROFILE, bar, profile

    await create("alice")
    await create("bob")
    alice = bearer(await token_for(client, "alice"))
    bob = bearer(await token_for(client, "bob"))
    await client.post(EOD, json={"bars": [bar()]}, headers=alice)
    await client.post(EOD, json={"bars": [bar(close="25100")]}, headers=bob)
    await client.put(PROFILE, json=profile(), headers=alice)

    listed = await run("market-conflicts", "--ticker", "hpg")
    assert listed.code == 0, listed.err
    assert "close 25000→25100" in listed.out
    assert "bob" in listed.out
    assert "1 / 0 / 1" in (await run("stats")).out

    dry = await run("market-purge", "HPG")
    assert "eod: 1, foreign: 0, profile: 1" in dry.out
    assert "--yes" in dry.out
    assert (await run("market-conflicts")).out.count("HPG") == 1  # nothing deleted yet

    purged = await run("market-purge", "HPG", "--dataset", "eod", "--yes")
    assert purged.code == 0, purged.err
    assert "Không có xung đột" in (await run("market-conflicts")).out
    stats = (await run("stats")).out
    assert "0 / 0 / 1" in stats
    assert "xung đột dữ liệu thị trường: 0" in stats
    async with engine.connect() as conn:
        actions = (await conn.execute(select(audit_log.c.action))).scalars().all()
    assert "market.purge" in actions


async def test_member_text_never_reaches_the_terminal_raw(client: httpx.AsyncClient) -> None:
    assert (await create("alice")).code == 0
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": PASSWORD, "device_name": "máy\x1b[2J\x07 A"},
    )
    assert response.status_code == 200
    listed = await run("list-tokens", "alice")
    assert listed.code == 0
    assert "\x1b" not in listed.out
    assert "\x07" not in listed.out
    assert "máy?[2J? A" in listed.out  # the rest stays readable
    refused = await run("vector-index", "bad\x1bmodel")
    assert refused.code == 1
    assert "\x1b" not in refused.err


async def test_a_bad_fact_set_can_be_dropped(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    from tests.test_documents import SHA, fact, register

    assert (await create("alice")).code == 0
    auth = bearer(await token_for(client, "alice"))
    await register(client, auth)
    url = f"/api/v1/documents/{SHA}/fact-sets"
    for version, value in ((1, "1000"), (2, "999999")):
        body = {"facts": [fact(value=value)], "warnings": []}
        assert (await client.put(f"{url}/{version}", json=body, headers=auth)).status_code == 201

    dry = await run("fact-set-drop", SHA, "2")
    assert dry.code == 0
    assert "1 chỉ tiêu" in dry.out
    assert "--yes" in dry.out
    assert (await client.get(f"{url}/latest", headers=auth)).json()["extractor_version"] == 2
    dropped = await run("fact-set-drop", SHA, "2", "--yes")
    assert dropped.code == 0, dropped.err
    latest = (await client.get(f"{url}/latest", headers=auth)).json()
    assert (latest["extractor_version"], latest["facts"][0]["value"]) == (1, "1000")
    assert (await run("fact-set-drop", SHA, "2", "--yes")).code == 1  # nothing left to drop
    async with engine.connect() as conn:
        actions = list((await conn.execute(select(audit_log.c.action))).scalars())
    assert actions.count("fact_set.drop") == 1
