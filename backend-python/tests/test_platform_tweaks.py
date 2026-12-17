"""Windows-only process tweaks (see ``spinx_backend.platform_tweaks``)."""

from __future__ import annotations

import asyncio
import socket
import sys
from typing import Any

import pytest

from spinx_backend.platform_tweaks import patch_proactor_connection_lost

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="proactor event loop")


class _ResetOnShutdown:
    """Socket whose shutdown() fails the way it did in the logs (peer already reset it)."""

    def __init__(self, sock: Any) -> None:
        self._sock = sock

    def shutdown(self, how: int) -> None:
        raise ConnectionResetError(10054, "An existing connection was forcibly closed")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


async def _close_server_after_reset() -> list[BaseException]:
    transports: list[Any] = []
    connected = asyncio.Event()

    class _Protocol(asyncio.Protocol):
        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            transports.append(transport)
            connected.set()

    loop = asyncio.get_running_loop()
    errors: list[BaseException] = []
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx["exception"]))
    server = await loop.create_server(_Protocol, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    with socket.create_connection(("127.0.0.1", port)):
        await asyncio.wait_for(connected.wait(), 5)
        transports[0]._sock = _ResetOnShutdown(transports[0]._sock)
        transports[0].close()  # uvicorn closing an idle keep-alive connection at shutdown
        server.close()
        # Unpatched (CPython 3.12) this never returned: the sidecar ignored a graceful
        # shutdown and Rust killed it after the 3 s grace period.
        await asyncio.wait_for(server.wait_closed(), 2)
    return errors


@windows_only
def test_server_still_closes_when_socket_shutdown_fails() -> None:
    assert patch_proactor_connection_lost()
    assert patch_proactor_connection_lost()  # idempotent
    assert asyncio.run(_close_server_after_reset()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows behaviour")
def test_patch_is_windows_only() -> None:
    assert not patch_proactor_connection_lost()
