"""Request dependencies: protocol check, the signed-in session, roles."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.common import ErrorCode
from spinx_contracts.team import CLIENT_VERSION_HEADER, PROTOCOL_HEADER, TEAM_PROTOCOL, TeamRole
from spinx_contracts.team import TeamUser as TeamUserModel
from spinx_server.config import ServerSettings
from spinx_server.db import device_tokens, users
from spinx_server.errors import ApiError, unauthorized
from spinx_server.security import is_token, parse_version, token_hash

#: How stale ``last_used_at`` may get before a request writes it (and slides the expiry) again.
TOUCH_INTERVAL = timedelta(minutes=10)
EXPIRED_MESSAGE = "Phiên đăng nhập đã hết hạn hoặc bị thu hồi. Hãy đăng nhập lại."


def get_settings(request: Request) -> ServerSettings:
    settings: ServerSettings = request.app.state.settings
    return settings


def get_engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


def get_hash_slots(request: Request) -> asyncio.Semaphore:
    slots: asyncio.Semaphore = request.app.state.hash_slots
    return slots


def client_ip(request: Request) -> str | None:
    """The caller's address (behind nginx, :class:`~spinx_server.proxy.ForwardedFor` puts the
    real one here)."""
    return request.client.host if request.client else None


SettingsDep = Annotated[ServerSettings, Depends(get_settings)]
EngineDep = Annotated[AsyncEngine, Depends(get_engine)]


async def check_protocol(
    settings: SettingsDep,
    protocol: Annotated[str | None, Header(alias=PROTOCOL_HEADER)] = None,
    client_version: Annotated[str | None, Header(alias=CLIENT_VERSION_HEADER)] = None,
) -> None:
    """Every endpoint but /meta: the client speaks this protocol and is not too old."""
    if protocol != str(TEAM_PROTOCOL):
        raise ApiError(
            400,
            ErrorCode.PROTOCOL_MISMATCH,
            "Máy chủ nhóm không tương thích với phiên bản spinxstock này.",
            detail=f"{PROTOCOL_HEADER}: expected {TEAM_PROTOCOL}, got {protocol!r}",
        )
    minimum = parse_version(settings.min_client_version)
    version = parse_version(client_version or "")
    if version is None or (minimum is not None and version < minimum):
        raise ApiError(
            400,
            ErrorCode.PROTOCOL_MISMATCH,
            f"Máy chủ nhóm cần spinxstock {settings.min_client_version} trở lên. Hãy cập nhật app.",
            detail=f"{CLIENT_VERSION_HEADER}: {client_version!r}",
        )


@dataclass(frozen=True)
class Session:
    token_id: uuid.UUID
    user_id: uuid.UUID
    username: str
    display_name: str | None
    role: TeamRole
    device_name: str
    expires_at: datetime

    def team_user(self) -> TeamUserModel:
        return TeamUserModel(
            id=str(self.user_id),
            username=self.username,
            display_name=self.display_name,
            role=self.role,
        )


async def current_session(
    settings: SettingsDep,
    engine: EngineDep,
    authorization: Annotated[str | None, Header()] = None,
) -> Session:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not is_token(token.strip()):
        raise unauthorized("Cần đăng nhập máy chủ nhóm.")
    now = datetime.now(UTC)
    query = (
        select(
            device_tokens.c.id,
            device_tokens.c.device_name,
            device_tokens.c.last_used_at,
            device_tokens.c.expires_at,
            users.c.id.label("user_id"),
            users.c.username,
            users.c.display_name,
            users.c.role,
        )
        .join(users, users.c.id == device_tokens.c.user_id)
        .where(
            device_tokens.c.token_hash == token_hash(token.strip()),
            device_tokens.c.revoked_at.is_(None),
            device_tokens.c.expires_at > now,
            users.c.disabled_at.is_(None),
        )
    )
    async with engine.connect() as conn:
        row = (await conn.execute(query)).first()
    if row is None:
        raise unauthorized(EXPIRED_MESSAGE)
    expires_at: datetime = row.expires_at
    if now - row.last_used_at > TOUCH_INTERVAL:  # sliding expiry, written at most every 10 min
        expires_at = now + timedelta(days=settings.token_ttl_days)
        async with engine.begin() as conn:
            await conn.execute(
                update(device_tokens)
                .where(device_tokens.c.id == row.id)
                .values(last_used_at=now, expires_at=expires_at)
            )
    return Session(
        token_id=row.id,
        user_id=row.user_id,
        username=str(row.username),
        display_name=row.display_name,
        role=TeamRole(row.role),
        device_name=row.device_name,
        expires_at=expires_at,
    )


SessionDep = Annotated[Session, Depends(current_session)]


def require_role(*roles: TeamRole) -> Callable[[Session], Awaitable[Session]]:
    """A dependency that lets only the given roles through (403 otherwise)."""
    allowed = frozenset(roles)

    async def dependency(session: SessionDep) -> Session:
        if session.role not in allowed:
            raise ApiError(
                403, ErrorCode.FORBIDDEN, "Tài khoản của bạn không có quyền làm việc này."
            )
        return session

    return dependency
