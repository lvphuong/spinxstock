"""End-to-end tests of the real sidecar process: bootstrap, handshake, lifeline."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from spinx_backend.contracts.system import READY_PREFIX, Handshake

TOKEN = "proc-token-" + "y" * 32


def _spawn() -> subprocess.Popen[bytes]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    return subprocess.Popen(
        [sys.executable, "-m", "spinx_backend"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def _bootstrap(tmp_path: Path, **overrides: object) -> bytes:
    message = {"protocol": 1, "auth_token": TOKEN, "data_dir": str(tmp_path)}
    message.update(overrides)
    return (json.dumps(message) + "\n").encode()


def _read_ready(proc: subprocess.Popen[bytes], timeout_s: float = 30.0) -> Handshake:
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        line = proc.stdout.readline().decode()
        if not line:
            break
        if line.startswith(READY_PREFIX):
            return Handshake.model_validate_json(line[len(READY_PREFIX) :])
    stderr = proc.stderr.read().decode() if proc.stderr else ""
    pytest.fail(f"no READY line; stderr:\n{stderr}")


def test_handshake_health_and_lifeline(tmp_path: Path) -> None:
    proc = _spawn()
    try:
        assert proc.stdin is not None
        proc.stdin.write(_bootstrap(tmp_path))
        proc.stdin.flush()
        handshake = _read_ready(proc)
        assert handshake.protocol == 1
        # On Windows the venv python.exe is a launcher, so the server pid may be a child pid.
        assert handshake.pid > 0

        headers = {"Authorization": f"Bearer {TOKEN}"}
        base = f"http://127.0.0.1:{handshake.port}"
        health = httpx.get(f"{base}/v1/health", headers=headers, timeout=5)
        assert health.status_code == 200
        assert httpx.get(f"{base}/v1/health", timeout=5).status_code == 401
        assert (tmp_path / "db").is_dir()
        assert (tmp_path / "logs").is_dir()

        # Closing stdin simulates the parent dying: the sidecar must exit on its own.
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_api_shutdown_stops_process(tmp_path: Path) -> None:
    proc = _spawn()
    try:
        assert proc.stdin is not None
        proc.stdin.write(_bootstrap(tmp_path))
        proc.stdin.flush()
        handshake = _read_ready(proc)
        response = httpx.post(
            f"http://127.0.0.1:{handshake.port}/v1/shutdown",
            headers={"Authorization": f"Bearer {TOKEN}"},
            timeout=5,
        )
        assert response.status_code == 202
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_invalid_bootstrap_exits_with_code_2(tmp_path: Path) -> None:
    proc = _spawn()
    _, stderr = proc.communicate(_bootstrap(tmp_path, auth_token="short"), timeout=30)
    assert proc.returncode == 2
    assert b"bootstrap_failed" in stderr


def test_protocol_mismatch_exits_with_code_2(tmp_path: Path) -> None:
    proc = _spawn()
    _, stderr = proc.communicate(_bootstrap(tmp_path, protocol=99), timeout=30)
    assert proc.returncode == 2
    assert "Giao thức" in stderr.decode("utf-8")
