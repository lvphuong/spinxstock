"""The client address behind nginx: only the entry nginx itself added counts."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request

from spinx_server.proxy import ForwardedFor, last_forwarded


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("198.51.100.7, 203.0.113.9", "203.0.113.9"),  # forged by the caller, then nginx's
        (" 2001:db8::1 ", "2001:db8::1"),
        ("203.0.113.9, not-an-ip", None),
        ("", None),
    ],
)
def test_last_forwarded(header: str, expected: str | None) -> None:
    assert last_forwarded(header) == expected


def _app(*, enabled: bool) -> FastAPI:
    app = FastAPI()

    @app.get("/whoami")
    async def whoami(request: Request) -> dict[str, str | None]:
        return {
            "ip": request.client.host if request.client else None,
            "scheme": request.url.scheme,
        }

    app.add_middleware(ForwardedFor, enabled=enabled)
    return app


async def _whoami(app: FastAPI, headers: dict[str, str]) -> dict[str, str]:
    transport = httpx.ASGITransport(app=app, client=("172.18.0.1", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        data: dict[str, str] = (await client.get("/whoami", headers=headers)).json()
        return data


async def test_trusted_proxy_sets_client_and_scheme() -> None:
    headers = {"X-Forwarded-For": "198.51.100.7, 203.0.113.9", "X-Forwarded-Proto": "https"}
    assert await _whoami(_app(enabled=True), headers) == {"ip": "203.0.113.9", "scheme": "https"}


async def test_headers_ignored_unless_enabled() -> None:
    headers = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}
    assert await _whoami(_app(enabled=False), headers) == {"ip": "172.18.0.1", "scheme": "http"}


async def test_garbage_keeps_the_peer_address() -> None:
    headers = {"X-Forwarded-For": "evil", "X-Forwarded-Proto": "gopher"}
    assert await _whoami(_app(enabled=True), headers) == {"ip": "172.18.0.1", "scheme": "http"}
