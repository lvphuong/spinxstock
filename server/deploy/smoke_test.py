"""End-to-end check of the deployment stack on this machine: builds the image, starts Caddy, api
and PostgreSQL with the real init script, and talks to it over HTTPS as a client would.

    cd server
    uv run python deploy/smoke_test.py          # tears the stack down afterwards
    uv run python deploy/smoke_test.py --keep   # leaves it running (project "spinx-smoke")

Uses ports 18080/18443 (--http-port/--https-port) and the domain "localhost" (Caddy's local CA,
whose root certificate is fetched from the container and trusted for these requests only).
Passwords are random per run.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from spinx_contracts.team import (
    CLIENT_VERSION_HEADER,
    PROTOCOL_HEADER,
    LoginResponse,
    TeamServerInfo,
    TeamSession,
)

DEPLOY = Path(__file__).resolve().parent
PROJECT = "spinx-smoke"
HEADERS = {PROTOCOL_HEADER: "1", CLIENT_VERSION_HEADER: "0.1.0"}
SPOOFED_IP = "198.51.100.7"


def compose_run(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    command = ["docker", "compose", "-p", PROJECT, "-f", str(DEPLOY / "docker-compose.yml"), *args]
    return subprocess.run(
        command, input=input_text, capture_output=True, text=True, encoding="utf-8", check=False
    )


def compose(*args: str, input_text: str | None = None, check: bool = True) -> str:
    result = compose_run(*args, input_text=input_text)
    if check and result.returncode != 0:
        raise SystemExit(f"FAILED: {' '.join(args)}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def step(message: str) -> None:
    print(f"==> {message}", flush=True)


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAILED: {message}")
    print(f"    ok: {message}", flush=True)


def wait_for(client: httpx.Client, url: str, timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if client.get(url).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"FAILED: {url} did not answer in {timeout_s:.0f} s")
        time.sleep(1)


def run_checks(ca_file: Path, http_port: int, https_port: int) -> None:
    base = f"https://localhost:{https_port}"
    user_password = secrets.token_hex(16)
    with httpx.Client(verify=str(ca_file), headers=HEADERS, timeout=10) as client:
        wait_for(client, f"{base}/api/v1/meta")

        step("public surface")
        meta = client.get(f"{base}/api/v1/meta")
        info = TeamServerInfo.model_validate(meta.json())
        expect(info.protocol == 1 and info.min_client_version == "0.1.0", "GET /meta over TLS")
        expect("max-age=" in meta.headers.get("strict-transport-security", ""), "HSTS header")
        expect(meta.headers.get("x-content-type-options") == "nosniff", "nosniff header")
        expect("server" not in meta.headers, "no Server header")
        expect(meta.headers.get(PROTOCOL_HEADER) == "1", "protocol header")
        for path in ("/healthz", "/docs", "/openapi.json", "/"):
            expect(client.get(f"{base}{path}").status_code == 404, f"{path} is not exposed")
        plain = httpx.get(f"http://localhost:{http_port}/api/v1/meta", follow_redirects=False)
        expect(plain.status_code in (301, 308), "plain HTTP redirects to HTTPS")
        big = client.post(f"{base}/api/v1/auth/login", content=b"x" * (6 * 1024 * 1024))
        expect(big.status_code == 413, "6 MB body refused by Caddy")

        step("account from the admin CLI, then sign in")
        compose(
            "exec", "-T", "api", "spinx-admin", "create-user", "smoke", "--password-stdin",
            input_text=user_password + "\n",
        )  # fmt: skip
        login = client.post(
            f"{base}/api/v1/auth/login",
            json={"username": "smoke", "password": user_password, "device_name": "smoke test"},
        )
        expect(login.status_code == 200, f"login ({login.status_code})")
        token = LoginResponse.model_validate(login.json()).token
        bearer = {"Authorization": f"Bearer {token}"}
        me = TeamSession.model_validate(client.get(f"{base}/api/v1/me", headers=bearer).json())
        expect(me.user.username == "smoke", "GET /me with the token")
        wrong = client.post(  # a forged X-Forwarded-For must not change the address on record
            f"{base}/api/v1/auth/login",
            json={"username": "smoke", "password": "wrong-password", "device_name": "x"},
            headers={"X-Forwarded-For": SPOOFED_IP},
        )
        expect(wrong.status_code == 401, "wrong password refused")
        expect(
            client.post(f"{base}/api/v1/auth/logout", headers=bearer).status_code == 204, "logout"
        )
        expect(client.get(f"{base}/api/v1/me", headers=bearer).status_code == 401, "token revoked")

    step("database roles and the audit trail")
    check = compose("exec", "-T", "api", "spinx-admin", "check", check=False)
    expect("role:     spinx_app" in check and "superuser" not in check, "api runs as spinx_app")
    expect("LỖI" not in check, "schema at head, pgvector recent enough")
    denied = compose_run(
        "exec", "-T", "db", "psql", "-U", "spinx_app", "-d", "spinx", "-c", "DELETE FROM audit_log"
    )
    expect("permission denied" in denied.stderr, "spinx_app cannot delete audit rows")
    rows = compose(
        "exec", "-T", "db", "psql", "-U", "postgres", "-d", "spinx", "-At", "-c",
        "SELECT json_agg(json_build_object('action', action, 'ip', host(ip)) ORDER BY id)"
        " FROM audit_log",
    )  # fmt: skip
    audit: list[dict[str, Any]] = json.loads(rows.strip())
    actions = [r["action"] for r in audit]
    expect(
        actions[:4] == ["user.create", "auth.login", "auth.login_failed", "auth.logout"],
        f"audit log {actions}",
    )
    caddy_ips = compose(
        "exec", "-T", "caddy", "sh", "-c", "hostname -i 2>/dev/null || true", check=False
    ).split()
    login_ip = audit[1]["ip"]
    expect(login_ip and login_ip not in caddy_ips, f"real client address recorded ({login_ip})")
    expect(audit[2]["ip"] == login_ip, "forged X-Forwarded-For ignored (lockout by IP holds)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--http-port", type=int, default=18080)
    parser.add_argument("--https-port", type=int, default=18443)
    args = parser.parse_args()
    env = {
        "SPINX_DOMAIN": "localhost",
        "HTTP_PORT": str(args.http_port),
        "HTTPS_PORT": str(args.https_port),
        "SPINX_SERVER_TAG": "smoke",
        "POSTGRES_PASSWORD": secrets.token_hex(16),
        "SPINX_OWNER_PASSWORD": secrets.token_hex(16),
        "SPINX_APP_PASSWORD": secrets.token_hex(16),
    }
    os.environ.update(env)  # docker compose reads them; nothing is written to disk
    try:
        step("build and start (docker compose up --build --wait)")
        compose("up", "-d", "--build", "--wait")
        with tempfile.TemporaryDirectory() as tmp:
            ca_file = Path(tmp) / "caddy-root.crt"
            deadline = time.monotonic() + 60
            while True:  # Caddy writes its local CA on the first TLS handshake setup
                result = compose_run(
                    "cp", "caddy:/data/caddy/pki/authorities/local/root.crt", str(ca_file)
                )
                if result.returncode == 0:
                    break
                if time.monotonic() > deadline:
                    raise SystemExit(f"FAILED: no Caddy root certificate\n{result.stderr}")
                time.sleep(1)
            run_checks(ca_file, args.http_port, args.https_port)
        step("all checks passed")
        return 0
    finally:
        if not args.keep:
            step("tear down (docker compose down -v)")
            compose("down", "-v", "--remove-orphans", check=False)


if __name__ == "__main__":
    sys.exit(main())
