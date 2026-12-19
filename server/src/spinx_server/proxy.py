"""The client's real address behind the host's nginx (pure ASGI middleware).

In production the API listens on ``127.0.0.1:<port>`` of the host and only nginx reaches it, so
the address it sees is Docker's gateway. nginx passes the caller's address in
``X-Forwarded-For``. Only the **last** entry is taken: nginx writes it itself, while anything
before it came from the caller and could be forged (``proxy_add_x_forwarded_for`` appends to
what the caller sent). The sign-in lockout by address depends on this.

Off unless ``SPINX_SERVER_TRUST_PROXY`` is set (docker-compose.yml sets it), so a server reached
directly never believes a header.
"""

from __future__ import annotations

import ipaddress

from starlette.types import ASGIApp, Receive, Scope, Send


def last_forwarded(value: str) -> str | None:
    """The last address of an ``X-Forwarded-For`` value, if it is one."""
    candidate = value.rsplit(",", 1)[-1].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


class ForwardedFor:
    def __init__(self, app: ASGIApp, *, enabled: bool) -> None:
        self.app = app
        self.enabled = enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.enabled and scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            forwarded = headers.get(b"x-forwarded-for")
            host = last_forwarded(forwarded.decode("latin-1")) if forwarded else None
            if host is not None:
                scope = dict(scope)
                port = scope["client"][1] if scope.get("client") else 0
                scope["client"] = (host, port)
            proto = headers.get(b"x-forwarded-proto", b"").decode("latin-1").strip().lower()
            if proto in ("http", "https"):
                scope = dict(scope)
                scope["scheme"] = proto
        await self.app(scope, receive, send)
