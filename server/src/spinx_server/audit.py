"""The audit log: one row for every sign-in, sign-out and change. ``spinx_app`` can only append."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from spinx_server.db import audit_log

CLI_ACTOR = "admin-cli"


async def audit(
    conn: AsyncConnection,
    action: str,
    *,
    actor: str,
    user_id: uuid.UUID | None = None,
    object_type: str | None = None,
    object_id: str | None = None,
    ip: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        insert(audit_log).values(
            actor=actor,
            action=action,
            user_id=user_id,
            object_type=object_type,
            object_id=object_id,
            ip=ip,
            detail=detail or {},
        )
    )
