from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from spinx_backend.app import create_app
from spinx_backend.config import AppSettings
from spinx_backend.runtime import Runtime
from spinx_backend.tasks.manager import TaskManager
from tests.fakes import FakeEmbeddings

TOKEN = "test-token-" + "x" * 32


@pytest.fixture
def runtime(tmp_path: Path) -> Runtime:
    settings = AppSettings(demo_step_delay_s=0.01, sse_heartbeat_s=0.5)
    return Runtime(
        settings=settings,
        auth_token=SecretStr(TOKEN),
        data_dir=tmp_path,
        tasks=TaskManager(),
        embedding_provider=FakeEmbeddings(),
    )


@pytest.fixture
def app(runtime: Runtime) -> FastAPI:
    return create_app(runtime)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://sidecar.test",
        headers={"Authorization": f"Bearer {TOKEN}", "X-Spinx-Protocol": "1"},
    ) as c:
        yield c
