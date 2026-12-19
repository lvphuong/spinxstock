"""Request body limits, per route (pure ASGI middleware).

nginx on the host enforces the same limits in front of the API (deploy/nginx-spinx-server.conf);
this is the second line, and the one tests exercise. A body over its limit gets 413 whether it
declared its length or not.
"""

from __future__ import annotations

import json
import re

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from spinx_contracts.common import ErrorBody, ErrorCode
from spinx_server.config import ServerSettings

MB = 1024 * 1024
FILE_UPLOAD = re.compile(r"^/api/v1/documents/[0-9a-f]{64}/file$")
BULK_UPLOAD = re.compile(
    r"^/api/v1/documents/[0-9a-f]{64}/(fact-sets/[0-9]+|chunks|vectors|pages)$"
)


class BodyTooLargeError(Exception):
    pass


def body_limit(settings: ServerSettings, method: str, path: str) -> int:
    if method == "PUT" and FILE_UPLOAD.match(path):
        return settings.max_file_mb * MB
    if method == "PUT" and BULK_UPLOAD.match(path):
        return settings.max_bulk_mb * MB
    return settings.max_body_mb * MB


async def _send_413(send: Send, limit: int) -> None:
    body = ErrorBody(
        code=ErrorCode.VALIDATION_ERROR,
        message="Dữ liệu gửi lên quá lớn.",
        detail=f"limit {limit // MB} MB",
    )
    payload = json.dumps(body.model_dump(mode="json")).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class BodyLimit:
    def __init__(self, app: ASGIApp, settings: ServerSettings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(self.settings, scope["method"], scope["path"])
        declared = dict(scope.get("headers", [])).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await _send_413(send, limit)
            return

        received = 0
        exceeded = False
        responded = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise BodyTooLargeError
            return message

        async def guarded_send(message: Message) -> None:
            # FastAPI turns an error while reading a JSON body into a 400; answer 413 instead.
            nonlocal responded
            if exceeded:
                if not responded:
                    responded = True
                    await _send_413(send, limit)
                return
            if message["type"] == "http.response.start":
                responded = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except BodyTooLargeError:
            if not responded:
                responded = True
                await _send_413(send, limit)
