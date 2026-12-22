"""Application errors and their mapping to :class:`ErrorBody` HTTP responses."""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from spinx_contracts.common import ErrorBody, ErrorCode

log = structlog.stdlib.get_logger(__name__)


class ApiError(Exception):
    """An error with a stable code that the UI can act on."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        *,
        detail: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = ErrorBody(code=code, message=message, detail=detail, retryable=retryable)


def _json(status_code: int, body: ErrorBody) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _json(exc.status_code, exc.body)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # Never echo what was sent: the body may hold a password (team server sign-in).
        errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
        # A model's own check (a Vietnamese sentence) says more than the generic message.
        checks = [str(e["msg"]) for e in exc.errors() if e.get("type") == "value_error"]
        body = ErrorBody(
            code=ErrorCode.VALIDATION_ERROR,
            message=checks[0].removeprefix("Value error, ")
            if checks
            else "Dữ liệu gửi lên không hợp lệ",
            detail=str(errors),
        )
        return _json(422, body)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_error", path=request.url.path)
        body = ErrorBody(
            code=ErrorCode.INTERNAL,
            message="Lỗi nội bộ của backend",
            detail=f"{type(exc).__name__}: {exc}",
        )
        return _json(500, body)
