"""Entry point: ``python -m spinx_backend`` (sidecar) or ``--standalone`` (manual debugging)."""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

import structlog

from spinx_backend.bootstrap import BootstrapError, read_bootstrap_line, serve
from spinx_backend.contracts.common import LogLevel
from spinx_backend.contracts.system import PROTOCOL_VERSION, BootstrapMessage, ProviderSecrets
from spinx_backend.credential_store import load_stored_secrets
from spinx_backend.logging_setup import configure_logging

BOOTSTRAP_TIMEOUT_S = 15.0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="spinx_backend", description="spinxstock sidecar")
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="Không đọc bootstrap từ stdin; token lấy từ SPINX_BACKEND_TOKEN (dùng để debug).",
    )
    parser.add_argument("--port", type=int, default=0, help="Cổng (0 = hệ điều hành chọn).")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--log-level", default="INFO", choices=[lvl.value for lvl in LogLevel])
    parser.add_argument(
        "--stored-keys",
        action="store_true",
        help="Chỉ với --standalone: dùng API key app đã lưu trong Windows Credential Manager "
        "(rồi tới biến SPINX_<ACCOUNT>), như khi Rust khởi động sidecar.",
    )
    return parser.parse_args(argv)


def _standalone_bootstrap(args: argparse.Namespace) -> BootstrapMessage:
    token = os.environ.get("SPINX_BACKEND_TOKEN")
    if not token:
        token = secrets.token_urlsafe(32)
        sys.stderr.write(f"SPINX_BACKEND_TOKEN không đặt; dùng token tạm: {token}\n")
    keys = load_stored_secrets() if args.stored_keys else ProviderSecrets()
    if args.stored_keys:
        found = [name for name, value in keys.model_dump().items() if value]
        sys.stderr.write(f"API key đã nạp: {', '.join(found) or 'không có'}\n")
    return BootstrapMessage(
        protocol=PROTOCOL_VERSION,
        auth_token=token,
        data_dir=str(args.data_dir.resolve()),
        log_level=LogLevel(args.log_level),
        secrets=keys,
    )


def main(argv: Sequence[str] | None = None) -> int:
    # Logs are JSON with Vietnamese text: make sure the pipes never choke on encoding.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    args = _parse_args(argv)
    try:
        if args.standalone:
            boot = _standalone_bootstrap(args)
            lifeline_fd = None
        else:
            lifeline_fd = sys.stdin.fileno()
            boot = read_bootstrap_line(lifeline_fd, BOOTSTRAP_TIMEOUT_S)
    except BootstrapError as exc:
        sys.stderr.write(f"bootstrap_failed: {exc}\n")
        return 2

    configure_logging(boot.log_level.value)
    log = structlog.stdlib.get_logger("spinx_backend")
    try:
        return asyncio.run(
            serve(boot, port=args.port, lifeline_fd=lifeline_fd, enable_docs=args.standalone)
        )
    except KeyboardInterrupt:
        return 0
    except Exception:
        log.exception("fatal_error")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
