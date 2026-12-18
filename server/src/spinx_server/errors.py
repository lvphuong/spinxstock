"""Errors as :class:`ErrorBody` responses, the same shape the sidecar uses.

The server faces the Internet, so replies never echo request input (a validation error on the
login form would otherwise send the password back) or internal details.
"""

from __future__ import annotations

from collections.abc import Mapping

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from spinx_contracts.common import ErrorBody, ErrorCode

log = structlog.stdlib.get_logger(__name__)


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        *,
        detail: str | None = None,
        retryable: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers or {}
        self.body = ErrorBody(code=code, message=message, detail=detail, retryable=retryable)


def unauthorized(message: str) -> ApiError:
    return ApiError(401, ErrorCode.AUTH_INVALID, message, headers={"WWW-Authenticate": "Bearer"})


def _json(
    status_code: int, body: ErrorBody, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content=body.model_dump(mode="json"), headers=headers
    )


def _field_errors(exc: RequestValidationError) -> str:
    """Where and why, never the rejected value."""
    parts = []
    for error in exc.errors():
        location = ".".join(str(p) for p in error.get("loc", ()))
        parts.append(f"{location}: {error.get('msg', 'invalid')}")
    return "; ".join(parts)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _json(exc.status_code, exc.body, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        body = ErrorBody(
            code=ErrorCode.VALIDATION_ERROR,
            message="Dữ liệu gửi lên không hợp lệ",
            detail=_field_errors(exc),
        )
        return _json(422, body)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = ErrorCode.NOT_FOUND if exc.status_code == 404 else ErrorCode.VALIDATION_ERROR
        message = "Không tìm thấy" if exc.status_code == 404 else "Yêu cầu không hợp lệ"
        return _json(exc.status_code, ErrorBody(code=code, message=message), exc.headers)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_error", path=request.url.path)
        return _json(500, ErrorBody(code=ErrorCode.INTERNAL, message="Lỗi nội bộ của máy chủ nhóm"))
