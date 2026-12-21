"""Team server for the desktop end-to-end tests (team.e2e.ts).

Creates a fresh database on the test PostgreSQL (``SPINX_SERVER_TEST_DATABASE_URL``, the
container of server/deploy/docker-compose.test.yml), adds the given accounts and serves the API
with uvicorn on ``127.0.0.1:<port>``. The settings come as one JSON line on stdin, so test
passwords never appear on a command line. Prints ``READY`` once the server listens, and stops,
dropping the database, when stdin closes.

Run with the server's environment: ``server/.venv/Scripts/python.exe e2e/team_server.py``.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

import asyncpg
import uvicorn
from pydantic import SecretStr
from sqlalchemy import insert, make_url

from spinx_server.app import create_app
from spinx_server.config import ServerSettings
from spinx_server.db import make_engine, users
from spinx_server.migrate import upgrade
from spinx_server.security import hash_password


async def admin(admin_url: str, statement: str) -> None:
    plain = make_url(admin_url).set(drivername="postgresql").render_as_string(hide_password=False)
    conn = await asyncpg.connect(plain)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


async def add_users(url: str, accounts: list[dict[str, Any]]) -> None:
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            for account in accounts:
                await conn.execute(
                    insert(users).values(
                        username=account["username"],
                        display_name=account.get("display_name"),
                        password_hash=hash_password(account["password"]),
                        role=account.get("role", "member"),
                    )
                )
    finally:
        await engine.dispose()


def main() -> None:
    config = json.loads(sys.stdin.readline())
    admin_url: str = config["admin_url"]
    name = f"spinx_e2e_{secrets.token_hex(4)}"
    asyncio.run(admin(admin_url, f'CREATE DATABASE "{name}"'))
    url = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    try:
        upgrade(url)
        asyncio.run(add_users(url, config["users"]))
        settings = ServerSettings(
            database_url=SecretStr(url),
            blob_dir=Path(config["blob_dir"]),
            login_delay_base_s=0,
            log_json=False,
            log_level="warning",
        )
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings), host="127.0.0.1", port=config["port"], log_level="warning"
            )
        )

        def stop_when_stdin_closes() -> None:
            sys.stdin.read()
            server.should_exit = True

        def announce() -> None:
            while not server.started and not server.should_exit:
                time.sleep(0.05)
            if server.started:
                print("READY", flush=True)

        threading.Thread(target=stop_when_stdin_closes, daemon=True).start()
        threading.Thread(target=announce, daemon=True).start()
        server.run()
    finally:
        asyncio.run(admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


if __name__ == "__main__":
    main()
