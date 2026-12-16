"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI

from spinx_backend.api import runs, system
from spinx_backend.errors import install_error_handlers
from spinx_backend.runtime import Runtime
from spinx_backend.security import make_auth_dependency

log = structlog.stdlib.get_logger(__name__)


def create_app(runtime: Runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        log.info("backend_started", version=runtime.version, data_dir=str(runtime.data_dir))
        yield
        await runtime.tasks.shutdown()
        log.info("backend_stopped")

    app = FastAPI(
        title="spinxstock sidecar",
        version=runtime.version,
        lifespan=lifespan,
        dependencies=[Depends(make_auth_dependency(runtime.auth_token.get_secret_value()))],
        docs_url="/docs" if runtime.enable_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if runtime.enable_docs else None,
    )
    app.state.runtime = runtime
    install_error_handlers(app)
    app.include_router(system.router)
    app.include_router(runs.router)
    return app
