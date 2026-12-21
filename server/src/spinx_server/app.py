"""The FastAPI application: ``uvicorn spinx_server.app:create_app --factory``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from spinx_contracts.team import PROTOCOL_HEADER, TEAM_PROTOCOL
from spinx_server import __version__
from spinx_server.api import auth, documents, market, meta, reports, search
from spinx_server.blobstore import LocalFsBlobStore
from spinx_server.config import ServerSettings
from spinx_server.db import make_engine
from spinx_server.deps import EngineDep
from spinx_server.embedding import build_embedder
from spinx_server.errors import install_error_handlers
from spinx_server.limits import BodyLimit
from spinx_server.log import configure_logging
from spinx_server.migrate import current_revision, head_revision
from spinx_server.proxy import ForwardedFor

log = structlog.stdlib.get_logger(__name__)

#: Oldest pgvector without CVE-2026-3172 (see docs/team-server.md, section 4).
MIN_PGVECTOR = (0, 8, 2)


class ApiHeaders:
    """Pure ASGI middleware (it must not buffer file downloads): adds the protocol version and
    ``Cache-Control: no-store`` (a sign-in reply carries a token) to every response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((PROTOCOL_HEADER.lower().encode(), str(TEAM_PROTOCOL).encode()))
                headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


async def check_database(engine: AsyncEngine) -> None:
    """Refuse to serve a database that migrations have not brought up to date."""
    async with engine.connect() as conn:
        current = await current_revision(conn)
        head = head_revision()
        if current != head:
            raise RuntimeError(
                f"database schema is at {current!r}, this server needs {head!r}: "
                "run 'spinx-admin migrate' first"
            )
        version = (
            await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        ).scalar()
        parsed = tuple(int(p) for p in str(version).split(".")[:3]) if version else None
        if parsed is None or parsed < MIN_PGVECTOR:
            log.warning("pgvector_outdated", version=version, minimum="0.8.2")
        superuser = (
            await conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
        ).scalar()
        if superuser:
            log.warning("api_connected_as_superuser", hint="use the spinx_app role in production")


def create_app(settings: ServerSettings | None = None) -> FastAPI:
    settings = settings or ServerSettings()  # values come from SPINX_SERVER_* variables
    configure_logging(settings.log_level, json=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url.get_secret_value())
        embedder = build_embedder(settings)  # ValueError: a setting that cannot work
        try:
            await check_database(engine)
            app.state.engine = engine
            app.state.embedder = embedder
            log.info(
                "server_started",
                version=__version__,
                name=settings.name,
                embedding_model=embedder.model_id if embedder else None,
            )
            yield
        finally:
            if embedder is not None:
                await embedder.aclose()
            await engine.dispose()

    docs = settings.expose_docs
    app = FastAPI(
        title="spinxstock team server",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.hash_slots = asyncio.Semaphore(settings.password_hash_concurrency)
    app.state.blobs = LocalFsBlobStore(settings.blob_dir)
    install_error_handlers(app)
    app.add_middleware(BodyLimit, settings=settings)
    app.add_middleware(ApiHeaders)
    app.add_middleware(ForwardedFor, enabled=settings.trust_proxy)  # outermost
    app.include_router(meta.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(documents.router, prefix="/api/v1")
    app.include_router(market.router, prefix="/api/v1")
    app.include_router(reports.router, prefix="/api/v1")
    app.include_router(search.router, prefix="/api/v1")

    @app.get("/healthz", include_in_schema=False)
    async def healthz(engine: EngineDep) -> dict[str, str]:
        """For the container health check; the nginx template does not publish it."""
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app
