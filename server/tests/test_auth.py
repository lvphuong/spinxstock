"""Sign-in, tokens, brute-force protection, protocol and roles, over HTTP against PostgreSQL."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import Depends, FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.common import ErrorBody, ErrorCode
from spinx_contracts.team import (
    CLIENT_VERSION_HEADER,
    PROTOCOL_HEADER,
    LoginResponse,
    TeamRole,
    TeamServerInfo,
    TeamSession,
)
from spinx_server.app import create_app
from spinx_server.db import audit_log, device_tokens, login_attempts, users
from spinx_server.deps import require_role
from spinx_server.security import is_token, needs_rehash, token_hash
from tests.conftest import (
    CLIENT_HEADERS,
    CLIENT_IP,
    PASSWORD,
    bearer,
    client_for,
    create_database_async,
    drop_database_async,
    login,
    make_user,
    settings_for,
    token_for,
)


def error(response: httpx.Response) -> ErrorBody:
    return ErrorBody.model_validate(response.json())


async def audit_actions(engine: AsyncEngine) -> list[tuple[str, str, str | None]]:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                select(audit_log.c.action, audit_log.c.actor, audit_log.c.ip).order_by(
                    audit_log.c.id
                )
            )
        ).all()
    return [(r.action, r.actor, str(r.ip) if r.ip else None) for r in rows]


# ----------------------------------------------------------------------------- public surface


async def test_meta_is_public_and_describes_the_server(app: FastAPI) -> None:
    async with client_for(app, headers={}) as client:  # no protocol header needed
        response = await client.get("/api/v1/meta")
    assert response.status_code == 200
    info = TeamServerInfo.model_validate(response.json())
    assert info.protocol == 1
    assert info.min_client_version == "0.1.0"
    assert info.features.share_market_data is True
    assert info.limits.max_file_mb == 300
    assert response.headers[PROTOCOL_HEADER] == "1"


async def test_meta_reports_the_market_data_switch(database_url: str, engine: AsyncEngine) -> None:
    app = create_app(settings_for(database_url, share_market_data=False, name="Nhóm A"))
    async with app.router.lifespan_context(app), client_for(app) as client:
        info = TeamServerInfo.model_validate((await client.get("/api/v1/meta")).json())
    assert info.features.share_market_data is False
    assert info.name == "Nhóm A"


async def test_docs_are_hidden_unless_enabled(
    client: httpx.AsyncClient, database_url: str, engine: AsyncEngine
) -> None:
    assert (await client.get("/docs")).status_code == 404
    assert (await client.get("/openapi.json")).status_code == 404
    app = create_app(settings_for(database_url, expose_docs=True))
    async with app.router.lifespan_context(app), client_for(app) as dev:
        assert (await dev.get("/openapi.json")).status_code == 200


async def test_unknown_route_and_health(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/nothing-here")
    assert response.status_code == 404
    assert error(response).code is ErrorCode.NOT_FOUND
    assert (await client.get("/healthz")).json() == {"status": "ok"}


async def test_server_refuses_a_database_that_was_not_migrated(admin_url: str) -> None:
    url = await create_database_async(admin_url)
    try:
        app = create_app(settings_for(url))
        with pytest.raises(RuntimeError, match="spinx-admin migrate"):
            async with app.router.lifespan_context(app):
                pass
    finally:
        await drop_database_async(admin_url, url)


# ----------------------------------------------------------------------------------- protocol


async def test_protocol_header_is_required(app: FastAPI, engine: AsyncEngine) -> None:
    await make_user(engine)
    for headers in ({}, {PROTOCOL_HEADER: "2", CLIENT_VERSION_HEADER: "0.1.0"}):
        async with client_for(app, headers=headers) as client:
            response = await login(client)
        assert response.status_code == 400
        assert error(response).code is ErrorCode.PROTOCOL_MISMATCH


async def test_client_older_than_the_minimum_is_refused(
    database_url: str, engine: AsyncEngine
) -> None:
    await make_user(engine)
    app = create_app(settings_for(database_url, min_client_version="0.2.0"))
    async with app.router.lifespan_context(app):
        for version in ("0.1.9", "garbage", None):
            headers = {PROTOCOL_HEADER: "1"}
            if version is not None:
                headers[CLIENT_VERSION_HEADER] = version
            async with client_for(app, headers=headers) as client:
                response = await login(client)
            assert response.status_code == 400
            body = error(response)
            assert body.code is ErrorCode.PROTOCOL_MISMATCH
            assert "0.2.0" in body.message
        async with client_for(
            app, headers={PROTOCOL_HEADER: "1", CLIENT_VERSION_HEADER: "0.2.0"}
        ) as client:
            assert (await login(client)).status_code == 200


# ------------------------------------------------------------------------------------ sign-in


async def test_login_issues_a_device_token_that_works(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    user_id = await make_user(engine)
    response = await login(client)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    reply = LoginResponse.model_validate(response.json())
    assert is_token(reply.token)
    assert reply.user.id == str(user_id)
    assert reply.user.username == "alice"
    assert reply.user.role is TeamRole.MEMBER
    assert reply.expires_at - datetime.now(UTC) > timedelta(days=89)

    me = await client.get("/api/v1/me", headers=bearer(reply.token))
    assert me.status_code == 200
    session = TeamSession.model_validate(me.json())
    assert session.user.username == "alice"
    assert session.device_name == "Máy A"

    async with engine.connect() as conn:
        stored = (await conn.execute(select(device_tokens))).one()
    assert stored.token_hash == token_hash(reply.token)  # the token itself is not stored
    assert ("auth.login", "alice", CLIENT_IP) in await audit_actions(engine)


async def test_username_is_case_insensitive(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    await make_user(engine)
    response = await login(client, username=" ALICE ")
    assert response.status_code == 200
    assert response.json()["user"]["username"] == "alice"


async def test_wrong_password_and_unknown_user_get_the_same_answer(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await make_user(engine)
    wrong = await login(client, password="not the password")
    unknown = await login(client, username="mallory")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert error(wrong).code is ErrorCode.AUTH_INVALID
    assert wrong.headers["www-authenticate"] == "Bearer"
    actions = await audit_actions(engine)
    assert ("auth.login_failed", "alice", CLIENT_IP) in actions
    assert ("auth.login_failed", "mallory", CLIENT_IP) in actions


async def test_validation_errors_never_echo_the_password(client: httpx.AsyncClient) -> None:
    secret = "hunter2-" * 200  # over the 1024-character limit
    response = await login(client, password=secret)
    assert response.status_code == 422
    assert "hunter2" not in response.text
    assert "password" in error(response).detail  # type: ignore[operator]
    extra = await client.post(
        "/api/v1/auth/login",
        json={"username": "a", "password": "b", "device_name": "c", "admin": True},
    )
    assert extra.status_code == 422


async def test_weak_password_hash_is_upgraded_on_login(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    await make_user(engine, password_hash=weak)
    assert (await login(client)).status_code == 200
    async with engine.connect() as conn:
        stored = (await conn.execute(select(users.c.password_hash))).scalar_one()
    assert stored != weak
    assert not needs_rehash(stored)


# ---------------------------------------------------------------------------- brute force


async def test_username_is_locked_after_repeated_failures(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await make_user(engine)
    for _ in range(5):
        assert (await login(client, password="guess")).status_code == 401
    locked = await login(client)  # even the right password
    assert locked.status_code == 429
    assert error(locked).code is ErrorCode.RATE_LIMITED
    assert error(locked).retryable
    assert 800 < int(locked.headers["retry-after"]) <= 900
    # attempts while locked are not counted: once the window has passed, the user is back
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE login_attempts SET at = at - interval '16 minutes'"))
    assert (await login(client)).status_code == 200


async def test_parallel_guesses_cannot_pass_the_lockout(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    """Guesses sent all at once are counted against each other: only 5 are ever checked."""
    await make_user(engine)
    answers = await asyncio.gather(*(login(client, password=f"guess-{i}") for i in range(20)))
    codes = sorted(r.status_code for r in answers)
    assert codes.count(401) == 5, codes
    assert codes.count(429) == 15, codes
    async with engine.connect() as conn:
        checked = (await conn.execute(text("SELECT count(*) FROM login_attempts"))).scalar()
    assert checked == 5


async def test_parallel_guesses_cannot_pass_the_address_lockout(
    database_url: str, engine: AsyncEngine
) -> None:
    app = create_app(settings_for(database_url, login_max_failures_per_ip=3))
    async with app.router.lifespan_context(app), client_for(app) as attacker:
        answers = await asyncio.gather(*(login(attacker, username=f"user{i}") for i in range(12)))
    codes = sorted(r.status_code for r in answers)
    assert codes.count(401) == 3, codes


async def test_success_resets_the_failure_count(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await make_user(engine)
    for _ in range(4):
        await login(client, password="guess")
    assert (await login(client)).status_code == 200
    for _ in range(4):
        await login(client, password="guess")
    assert (await login(client)).status_code == 200


async def test_address_is_locked_after_failures_across_usernames(
    database_url: str, engine: AsyncEngine
) -> None:
    await make_user(engine)
    app = create_app(settings_for(database_url, login_max_failures_per_ip=3))
    async with app.router.lifespan_context(app):
        async with client_for(app) as attacker:
            for name in ("bob", "carol", "dave"):
                assert (await login(attacker, username=name)).status_code == 401
            assert (await login(attacker)).status_code == 429
        async with client_for(app, ip="198.51.100.7") as colleague:
            assert (await login(colleague)).status_code == 200


async def test_each_failure_makes_the_next_attempt_wait_longer(
    database_url: str, engine: AsyncEngine
) -> None:
    await make_user(engine)
    app = create_app(settings_for(database_url, login_delay_base_s=0.2))
    async with app.router.lifespan_context(app), client_for(app) as client:
        await login(client, password="guess")  # no wait before the first failure
        await login(client, password="guess")  # waits 0.2 s
        started = time.monotonic()
        assert (await login(client)).status_code == 200  # waits 0.4 s
        assert time.monotonic() - started >= 0.4


async def test_old_attempts_are_pruned(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    await make_user(engine)
    await login(client, password="guess")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE login_attempts SET at = at - interval '2 days'"))
    await login(client, password="guess")
    async with engine.connect() as conn:
        assert len((await conn.execute(select(login_attempts))).all()) == 1


# ------------------------------------------------------------------------------------ tokens


async def test_logout_revokes_the_token(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    await make_user(engine)
    token = await token_for(client)
    assert (await client.post("/api/v1/auth/logout", headers=bearer(token))).status_code == 204
    assert (await client.get("/api/v1/me", headers=bearer(token))).status_code == 401
    assert (await client.post("/api/v1/auth/logout", headers=bearer(token))).status_code == 401
    assert ("auth.logout", "alice", CLIENT_IP) in await audit_actions(engine)


async def test_each_device_has_its_own_token(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await make_user(engine)
    first = await token_for(client)
    second = await token_for(client)
    assert first != second
    await client.post("/api/v1/auth/logout", headers=bearer(first))
    assert (await client.get("/api/v1/me", headers=bearer(second))).status_code == 200


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer", "Bearer spx_short", "Basic YWxpY2U6eA==", "Bearer spx_" + "A" * 43],
)
async def test_missing_or_unknown_token_is_refused(
    client: httpx.AsyncClient, authorization: str | None
) -> None:
    headers = {"Authorization": authorization} if authorization else {}
    response = await client.get("/api/v1/me", headers=headers)
    assert response.status_code == 401
    assert error(response).code is ErrorCode.AUTH_INVALID


async def test_expired_token_is_refused(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    await make_user(engine)
    token = await token_for(client)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE device_tokens SET expires_at = now() - interval '1 second'")
        )
    assert (await client.get("/api/v1/me", headers=bearer(token))).status_code == 401


async def test_token_expiry_slides_while_in_use(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    await make_user(engine)
    token = await token_for(client)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE device_tokens SET last_used_at = now() - interval '1 hour', "
                "expires_at = now() + interval '1 day'"
            )
        )
    session = TeamSession.model_validate(
        (await client.get("/api/v1/me", headers=bearer(token))).json()
    )
    assert session.expires_at - datetime.now(UTC) > timedelta(days=89)
    async with engine.connect() as conn:
        stored = (await conn.execute(select(device_tokens.c.expires_at))).scalar_one()
    assert stored - datetime.now(UTC) > timedelta(days=89)


async def test_disabled_user_loses_access(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    await make_user(engine)
    token = await token_for(client)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE users SET disabled_at = now()"))
    assert (await client.get("/api/v1/me", headers=bearer(token))).status_code == 401
    response = await login(client)
    assert response.status_code == 401
    assert error(response).message == "Sai tên đăng nhập hoặc mật khẩu."


# ------------------------------------------------------------------------------------- roles


async def test_roles_are_enforced(app: FastAPI, engine: AsyncEngine) -> None:
    async def admin_only() -> dict[str, bool]:
        return {"ok": True}

    app.add_api_route(
        "/api/v1/test-admin-only",
        admin_only,
        dependencies=[Depends(require_role(TeamRole.ADMIN))],
    )
    for name, role in (
        ("root", TeamRole.ADMIN),
        ("bob", TeamRole.MEMBER),
        ("eve", TeamRole.READER),
    ):
        await make_user(engine, name, role=role)
    async with client_for(app, headers=CLIENT_HEADERS) as client:
        results = {}
        for name in ("root", "bob", "eve"):
            token = await token_for(client, name)
            response = await client.get("/api/v1/test-admin-only", headers=bearer(token))
            results[name] = response.status_code
            if response.status_code == 403:
                assert error(response).code is ErrorCode.FORBIDDEN
    assert results == {"root": 200, "bob": 403, "eve": 403}
