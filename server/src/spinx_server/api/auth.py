"""Sign-in, sign-out, who am I.

Brute-force protection, shared by every uvicorn worker through ``login_attempts``:
- a username is locked after ``login_max_failures_per_user`` failures within the window (counted
  since its last successful sign-in), an address after ``login_max_failures_per_ip``;
- each failure makes the next attempt for that username wait longer;
- unknown usernames cost the same time and get the same answer as wrong passwords;
- attempts made while locked are not counted, so an attacker cannot keep a user locked forever;
- an attempt is counted (as a failure) before its password is checked, under a lock per username
  and per address, so guesses sent in parallel count against each other instead of all passing
  the check made before any of them was recorded.
"""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import and_, delete, func, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from spinx_contracts.common import ErrorCode
from spinx_contracts.team import LoginRequest, LoginResponse, TeamRole, TeamSession, TeamUser
from spinx_server.audit import audit
from spinx_server.db import device_tokens, login_attempts, users
from spinx_server.deps import (
    EngineDep,
    SessionDep,
    SettingsDep,
    check_protocol,
    client_ip,
    get_hash_slots,
)
from spinx_server.errors import ApiError, unauthorized
from spinx_server.security import (
    burn_verify,
    hash_password,
    needs_rehash,
    new_token,
    token_hash,
    verify_password,
)

router = APIRouter(dependencies=[Depends(check_protocol)])

BAD_CREDENTIALS = "Sai tên đăng nhập hoặc mật khẩu."
LOCK_PREFIX = "spinx-login:"
ATTEMPTS_KEPT = timedelta(days=1)


async def _failures(
    conn: AsyncConnection, username: str, ip: str | None, window_start: datetime
) -> tuple[int, datetime | None, int, datetime | None]:
    """(failures for the username since its last success, oldest of them, same for the address)."""
    since = literal(window_start)
    last_ok = (
        select(func.max(login_attempts.c.at))
        .where(login_attempts.c.username == username, login_attempts.c.ok)
        .scalar_subquery()
    )
    user_row = (
        await conn.execute(
            select(func.count(), func.min(login_attempts.c.at)).where(
                login_attempts.c.username == username,
                login_attempts.c.ok.is_(False),
                login_attempts.c.at > func.greatest(since, func.coalesce(last_ok, since)),
            )
        )
    ).one()
    ip_count, ip_oldest = 0, None
    if ip is not None:
        ip_row = (
            await conn.execute(
                select(func.count(), func.min(login_attempts.c.at)).where(
                    and_(
                        login_attempts.c.ip == ip,
                        login_attempts.c.ok.is_(False),
                        login_attempts.c.at > since,
                    )
                )
            )
        ).one()
        ip_count, ip_oldest = int(ip_row[0]), ip_row[1]
    return int(user_row[0]), user_row[1], ip_count, ip_oldest


@router.post("/auth/login")
async def login(
    body: LoginRequest,
    request: Request,
    settings: SettingsDep,
    engine: EngineDep,
    hash_slots: Annotated[asyncio.Semaphore, Depends(get_hash_slots)],
) -> LoginResponse:
    username = body.username.strip()
    password = body.password.get_secret_value()
    ip = client_ip(request)
    now = datetime.now(UTC)
    window = timedelta(minutes=settings.login_window_minutes)

    async with engine.begin() as conn:
        # always the username's lock first, then the address's: no two requests wait on each other
        # in opposite order
        for key in (f"user:{username.lower()}", f"ip:{ip}" if ip is not None else None):
            if key is not None:
                await conn.execute(
                    select(func.pg_advisory_xact_lock(func.hashtextextended(LOCK_PREFIX + key, 0)))
                )
        user_failures, user_oldest, ip_failures, ip_oldest = await _failures(
            conn, username, ip, now - window
        )
        locked = [
            oldest
            for count, limit, oldest in (
                (user_failures, settings.login_max_failures_per_user, user_oldest),
                (ip_failures, settings.login_max_failures_per_ip, ip_oldest),
            )
            if count >= limit and oldest is not None
        ]
        attempt_id = None
        if not locked:  # counted as a failure until the password proves right
            attempt_id = (
                await conn.execute(
                    insert(login_attempts)
                    .values(username=username, ip=ip, at=now, ok=False)
                    .returning(login_attempts.c.id)
                )
            ).scalar_one()
    if attempt_id is None:
        retry_after = max(1, math.ceil((max(locked) + window - now).total_seconds()))
        raise ApiError(
            429,
            ErrorCode.RATE_LIMITED,
            "Đăng nhập sai quá nhiều lần. Hãy thử lại sau ít phút.",
            retryable=True,
            headers={"Retry-After": str(retry_after)},
        )
    if user_failures:
        delay = settings.login_delay_base_s * 2 ** (user_failures - 1)
        await asyncio.sleep(min(delay, settings.login_delay_max_s))

    async with engine.connect() as conn:
        row = (await conn.execute(select(users).where(users.c.username == username))).first()
    async with hash_slots:
        if row is None:
            await asyncio.to_thread(burn_verify, password)
            ok = False
        else:
            ok = await asyncio.to_thread(verify_password, row.password_hash, password)
    if row is not None and row.disabled_at is not None:
        ok = False

    async with engine.begin() as conn:
        if ok:
            await conn.execute(
                update(login_attempts).where(login_attempts.c.id == attempt_id).values(ok=True)
            )
        await conn.execute(delete(login_attempts).where(login_attempts.c.at < now - ATTEMPTS_KEPT))
        if not ok:
            await audit(
                conn,
                "auth.login_failed",
                actor=username[:64],
                user_id=row.id if row is not None else None,
                ip=ip,
            )
    if not ok or row is None:
        raise unauthorized(BAD_CREDENTIALS)

    token = new_token()
    expires_at = now + timedelta(days=settings.token_ttl_days)
    rehashed = None
    if needs_rehash(row.password_hash):
        async with hash_slots:
            rehashed = await asyncio.to_thread(hash_password, password)
    async with engine.begin() as conn:
        if rehashed is not None:
            await conn.execute(
                update(users).where(users.c.id == row.id).values(password_hash=rehashed)
            )
        token_id = (
            await conn.execute(
                insert(device_tokens)
                .values(
                    user_id=row.id,
                    token_hash=token_hash(token),
                    device_name=body.device_name,
                    expires_at=expires_at,
                )
                .returning(device_tokens.c.id)
            )
        ).scalar_one()
        await audit(
            conn,
            "auth.login",
            actor=str(row.username),
            user_id=row.id,
            object_type="device_token",
            object_id=str(token_id),
            ip=ip,
            detail={"device_name": body.device_name},
        )
    user = TeamUser(
        id=str(row.id),
        username=str(row.username),
        display_name=row.display_name,
        role=TeamRole(row.role),
    )
    return LoginResponse(token=token, expires_at=expires_at, user=user)


@router.post("/auth/logout", status_code=204)
async def logout(session: SessionDep, request: Request, engine: EngineDep) -> Response:
    async with engine.begin() as conn:
        revoked = await conn.execute(
            update(device_tokens)
            .where(device_tokens.c.id == session.token_id, device_tokens.c.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        if revoked.rowcount == 0:  # revoked by a parallel request
            raise unauthorized("Phiên đăng nhập đã kết thúc.")
        await audit(
            conn,
            "auth.logout",
            actor=session.username,
            user_id=session.user_id,
            object_type="device_token",
            object_id=str(session.token_id),
            ip=client_ip(request),
        )
    return Response(status_code=204)


@router.get("/me")
async def me(session: SessionDep) -> TeamSession:
    return TeamSession(
        user=session.team_user(), device_name=session.device_name, expires_at=session.expires_at
    )
