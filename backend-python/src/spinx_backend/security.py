"""Bearer-token authentication and protocol-version check for every API route."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Header

from spinx_backend.contracts.common import ErrorCode
from spinx_backend.contracts.system import PROTOCOL_VERSION
from spinx_backend.errors import ApiError

PROTOCOL_HEADER = "X-Spinx-Protocol"


def make_auth_dependency(token: str) -> Callable[..., Awaitable[None]]:
    expected = token.encode("utf-8")

    async def verify(
        authorization: Annotated[str | None, Header()] = None,
        x_spinx_protocol: Annotated[str | None, Header()] = None,
    ) -> None:
        scheme, _, presented = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            presented.encode("utf-8"), expected
        ):
            raise ApiError(401, ErrorCode.AUTH_INVALID, "Thiếu hoặc sai token xác thực")
        if x_spinx_protocol is not None and x_spinx_protocol.strip() != str(PROTOCOL_VERSION):
            raise ApiError(
                400,
                ErrorCode.PROTOCOL_MISMATCH,
                "Phiên bản giao thức giữa app và backend không khớp",
                detail=f"backend={PROTOCOL_VERSION}, client={x_spinx_protocol}",
            )

    return verify
