"""Sidecar startup: bootstrap from stdin, bind a loopback socket, announce readiness, serve.

Sequence (docs/ipc-protocol.md §1):
1. Rust writes one JSON :class:`BootstrapMessage` line to stdin.
2. Python binds ``127.0.0.1:<port>`` (0 = OS-chosen) and starts uvicorn on that socket.
3. Once uvicorn accepts connections, Python prints ``SPINX_READY <Handshake JSON>`` on stdout.
4. A daemon thread keeps reading stdin; EOF means the parent is gone, so the server shuts down.
"""

from __future__ import annotations

import asyncio
import os
import queue
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import structlog
import uvicorn
from pydantic import SecretStr, ValidationError

from spinx_backend import __version__
from spinx_backend.app import create_app
from spinx_backend.config import load_settings, prepare_data_dir
from spinx_backend.contracts.system import (
    PROTOCOL_VERSION,
    READY_PREFIX,
    BootstrapMessage,
    Handshake,
)
from spinx_backend.platform_tweaks import (
    disable_power_throttling,
    patch_proactor_connection_lost,
)
from spinx_backend.runtime import Runtime
from spinx_backend.runtime_secrets import Secrets
from spinx_backend.tasks.manager import TaskManager

log = structlog.stdlib.get_logger(__name__)

STARTUP_TIMEOUT_S = 30.0
# Idle keep-alive on the loopback connection. Must exceed the Rust client's pool idle timeout
# (30 s, backend_client.rs): with uvicorn's default 5 s, the 5 s health check raced the server
# closing the pooled connection and every other check failed ("error sending request").
KEEP_ALIVE_S = 60

MAX_BOOTSTRAP_BYTES = 1 << 20


class BootstrapError(RuntimeError):
    pass


def _read_line_fd(fd: int) -> bytes:
    """Read up to the first newline straight from the file descriptor.

    Raw ``os.read`` is used on purpose: a daemon thread blocked inside ``sys.stdin.buffer``
    holds the BufferedReader lock and can crash the interpreter at exit on Windows.
    """
    data = bytearray()
    while b"\n" not in data:
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > MAX_BOOTSTRAP_BYTES:
            msg = "Bootstrap quá dài"
            raise BootstrapError(msg)
    line, _, _ = bytes(data).partition(b"\n")
    return line


def read_bootstrap_line(fd: int, timeout_s: float) -> BootstrapMessage:
    """Read and validate the first stdin line, giving up after ``timeout_s``."""
    result: queue.Queue[bytes | BaseException] = queue.Queue(maxsize=1)

    def _reader() -> None:
        try:
            result.put(_read_line_fd(fd))
        except BaseException as exc:  # forwarded to the caller
            result.put(exc)

    threading.Thread(target=_reader, name="bootstrap-reader", daemon=True).start()
    try:
        item = result.get(timeout=timeout_s)
    except queue.Empty as exc:
        msg = f"Không nhận được bootstrap trên stdin sau {timeout_s:.0f}s"
        raise BootstrapError(msg) from exc
    if isinstance(item, BaseException):
        raise BootstrapError(f"Lỗi đọc stdin: {item}") from item
    if not item.strip():
        msg = "stdin đã đóng trước khi nhận bootstrap"
        raise BootstrapError(msg)
    try:
        message = BootstrapMessage.model_validate_json(item)
    except ValidationError as exc:
        raise BootstrapError(f"Bootstrap không hợp lệ: {exc}") from exc
    if message.protocol != PROTOCOL_VERSION:
        msg = f"Giao thức không khớp: app={message.protocol}, backend={PROTOCOL_VERSION}"
        raise BootstrapError(msg)
    return message


def bind_loopback(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":
        # Refuse to share the port with any other process (prevents port hijacking).
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    sock.set_inheritable(False)
    return sock


def _watch_parent_stdin(fd: int, on_eof: Callable[[], None]) -> None:
    """Block on stdin; when the parent closes it (or dies), request shutdown."""
    try:
        while os.read(fd, 4096):
            pass  # reserved for future control messages
    except OSError:
        pass
    on_eof()


async def serve(
    boot: BootstrapMessage,
    *,
    port: int = 0,
    lifeline_fd: int | None = None,
    enable_docs: bool = False,
) -> int:
    """Run the sidecar until shutdown is requested. Returns a process exit code."""
    data_dir = Path(boot.data_dir)
    prepare_data_dir(data_dir)
    config_path = Path(boot.config_path) if boot.config_path else data_dir / "config/settings.toml"
    settings = load_settings(config_path)
    # OCR of scanned statements is CPU-bound; Windows EcoQoS would otherwise run it on
    # efficiency cores at a fraction of the speed while the window is in the background.
    disable_power_throttling()
    patch_proactor_connection_lost()

    server_ref: list[uvicorn.Server] = []

    def request_shutdown(reason: str) -> None:
        log.info("shutdown_requested", reason=reason)
        if server_ref:
            server_ref[0].should_exit = True

    runtime = Runtime(
        settings=settings,
        auth_token=SecretStr(boot.auth_token),
        data_dir=data_dir,
        config_path=config_path,
        secrets=Secrets.from_contract(boot.secrets),
        tasks=TaskManager(),
        request_shutdown=request_shutdown,
        enable_docs=enable_docs,
    )
    app = create_app(runtime)
    sock = bind_loopback(port)
    bound_port = int(sock.getsockname()[1])

    config = uvicorn.Config(
        app,
        log_config=None,
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=5,
        timeout_keep_alive=KEEP_ALIVE_S,
    )
    server = uvicorn.Server(config)
    server_ref.append(server)

    serve_task = asyncio.create_task(server.serve(sockets=[sock]), name="uvicorn")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + STARTUP_TIMEOUT_S
    while not server.started:
        if serve_task.done():
            log.error("server_failed_to_start")
            return 1
        if loop.time() > deadline:
            log.error("server_start_timeout")
            server.should_exit = True
            await serve_task
            return 1
        await asyncio.sleep(0.02)

    handshake = Handshake(
        protocol=PROTOCOL_VERSION, port=bound_port, pid=os.getpid(), version=__version__
    )
    sys.stdout.write(READY_PREFIX + handshake.model_dump_json() + "\n")
    sys.stdout.flush()
    log.info("ready", port=bound_port, pid=handshake.pid)

    if lifeline_fd is not None:
        threading.Thread(
            target=_watch_parent_stdin,
            args=(lifeline_fd, lambda: loop.call_soon_threadsafe(request_shutdown, "parent_gone")),
            name="parent-lifeline",
            daemon=True,
        ).start()

    await serve_task
    return 0
