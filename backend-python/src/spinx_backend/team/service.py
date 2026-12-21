"""The signed-in session: one :class:`TeamService` per server URL and token, owned by the runtime.

Sign-in and sign-out are called by the Rust core only (it stores the token in Credential Manager;
the webview never sees it). Everything else reads the session's state, which calls update as they
succeed or fail: a down server shows as offline, a refused token as expired.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from pydantic import SecretStr

from spinx_backend.config import TeamSettings
from spinx_backend.errors import ApiError
from spinx_backend.team.client import (
    TeamAuthError,
    TeamClient,
    TeamError,
    TeamIncompatibleError,
    TeamRejectedError,
    TeamUnavailableError,
    check_compatible,
    device_name,
    normalize_server_url,
)
from spinx_backend.team.market import TeamMarket
from spinx_backend.team.store import TeamStore
from spinx_backend.team.sync import download_original
from spinx_backend.team.uploads import run_outbox
from spinx_contracts.common import ErrorCode
from spinx_contracts.team import (
    LoginRequest,
    TeamFeatures,
    TeamLoginRequest,
    TeamLoginResult,
    TeamServerInfo,
    TeamState,
    TeamStatus,
    TeamUser,
)

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime

log = structlog.get_logger(__name__)

#: How old the session check may be before ``status`` asks the server again.
STATUS_MAX_AGE_S = 60.0


class TeamService:
    def __init__(self, runtime: Runtime, server_url: str, token: SecretStr) -> None:
        cfg = runtime.settings.team
        self.runtime = runtime
        self.server_url = server_url
        self.client = TeamClient(
            server_url,
            token.get_secret_value(),
            connect_timeout_s=cfg.connect_timeout_s,
            request_timeout_s=cfg.request_timeout_s,
            transport=runtime.team_transport,
        )
        self.store = TeamStore(runtime.database(), server_url)
        self.state = TeamState.ONLINE  # until a call says otherwise
        self.user: TeamUser | None = None
        self.server_name: str | None = None
        #: The server's market-data switch (``/meta``); None until it answered.
        self.market_shared: bool | None = None
        #: What the server offers (``/meta``): search, the embedding models it has vectors of.
        self.features: TeamFeatures | None = None
        self.market = TeamMarket(self)
        self.last_error: str | None = None
        self._checked_at: float | None = None
        self._wake = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self._ticker_locks: dict[str, asyncio.Lock] = {}
        self._fetches: dict[str, asyncio.Task[Path]] = {}
        self._background: set[asyncio.Task[object]] = set()

    @property
    def settings(self) -> TeamSettings:
        return self.runtime.settings.team

    # ------------------------------------------------------------------ state

    def note_ok(self) -> None:
        self.state = TeamState.ONLINE
        self.last_error = None

    def note(self, exc: TeamError) -> None:
        """Record what a failed call says about the session."""
        if isinstance(exc, TeamAuthError):
            self.state = TeamState.EXPIRED
        elif isinstance(exc, TeamIncompatibleError):
            self.state = TeamState.INCOMPATIBLE
        elif isinstance(exc, TeamUnavailableError):
            self.state = TeamState.OFFLINE
        self.last_error = exc.message

    @property
    def usable(self) -> bool:
        """False once the server refused the token or this app version: stop calling it."""
        return self.state not in (TeamState.EXPIRED, TeamState.INCOMPATIBLE)

    async def refresh(self, max_age_s: float = STATUS_MAX_AGE_S) -> None:
        now = time.monotonic()
        if self._checked_at is not None and now - self._checked_at < max_age_s:
            return
        if not self.usable:
            return
        if self.client.breaker.is_open:
            self.state = TeamState.OFFLINE
            return
        self._checked_at = now
        try:
            info = await self.client.meta()  # public and small: also picks up a changed switch
            check_compatible(info)
            self.server_name = info.name
            self.market_shared = info.features.share_market_data
            self.features = info.features
            self.user = (await self.client.me()).user
        except TeamError as exc:
            self.note(exc)
        else:
            self.note_ok()

    def mark_checked(self, user: TeamUser, info: TeamServerInfo) -> None:
        self.user = user
        self.server_name = info.name
        self.market_shared = info.features.share_market_data
        self.features = info.features
        self._checked_at = time.monotonic()
        self.note_ok()

    async def status(self) -> TeamStatus:
        await self.refresh()
        pending, failed = self.store.counts()
        return TeamStatus(
            state=self.state,
            server_url=self.server_url,
            server_name=self.server_name,
            user=self.user,
            upload_documents=self.settings.upload_documents,
            upload_market=self.settings.upload_market,
            market_shared=self.market_shared,
            auto_share_reports=self.settings.auto_share_reports,
            outbox_pending=pending,
            outbox_failed=failed,
            last_error=self.last_error or (self.store.last_failure() if failed else None),
        )

    # ------------------------------------------------------------------ background work

    def start(self) -> None:
        """Start the upload worker (needs the running event loop)."""
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(run_outbox(self), name="team-outbox")

    def wake(self) -> None:
        self._wake.set()

    async def wait_for_work(self, timeout_s: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), timeout=timeout_s)
        self._wake.clear()

    def ticker_lock(self, ticker: str) -> asyncio.Lock:
        return self._ticker_locks.setdefault(ticker, asyncio.Lock())

    async def fetch_original(self, document_id: str) -> Path:
        """Download a document's original (once, however many callers ask). A caller that gives
        up (timeout, closed request) does not stop the download."""
        task = self._fetches.get(document_id)
        if task is None or task.done():
            task = asyncio.create_task(
                download_original(self, document_id), name=f"team-fetch-{document_id[:12]}"
            )
            self._fetches[document_id] = task
            task.add_done_callback(lambda _t: self._fetches.pop(document_id, None))
        return await asyncio.shield(task)

    def spawn(self, work: Coroutine[object, object, object]) -> asyncio.Task[object]:
        """Run work that should finish even if its caller stops waiting (kept until done,
        cancelled at sign-out)."""
        task: asyncio.Task[object] = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task[object]) -> None:
        self._background.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.warning("team_background_failed", error=str(exc))

    async def aclose(self) -> None:
        tasks = [
            t for t in (self._worker, *self._fetches.values(), *self._background) if t is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._worker = None
        self._fetches.clear()
        await self.client.aclose()


# ---------------------------------------------------------------------- sign-in and sign-out


def off_status(settings: TeamSettings) -> TeamStatus:
    return TeamStatus(
        state=TeamState.OFF,
        server_url=settings.server_url or None,
        upload_documents=settings.upload_documents,
        upload_market=settings.upload_market,
        auto_share_reports=settings.auto_share_reports,
    )


def api_error(exc: TeamError) -> ApiError:
    """A team server failure as the sidecar's own error, for the app to show."""
    if isinstance(exc, TeamUnavailableError):
        return ApiError(
            503, ErrorCode.PROVIDER_UNAVAILABLE, exc.message, detail=exc.detail, retryable=True
        )
    if isinstance(exc, TeamAuthError):
        return ApiError(401, ErrorCode.AUTH_INVALID, exc.message, detail=exc.detail)
    if isinstance(exc, TeamIncompatibleError):
        return ApiError(409, ErrorCode.PROTOCOL_MISMATCH, exc.message, detail=exc.detail)
    status = exc.status if exc.status and 400 <= exc.status < 500 else 422
    retryable = isinstance(exc, TeamRejectedError) and exc.retryable
    return ApiError(
        status,
        exc.code or ErrorCode.VALIDATION_ERROR,
        exc.message,
        detail=exc.detail,
        retryable=retryable,
    )


async def login(runtime: Runtime, body: TeamLoginRequest) -> TeamLoginResult:
    """Check the server, sign in, and start the session. The password is used for this one
    request; the token goes back to the Rust core, which stores it."""
    try:
        server_url = normalize_server_url(body.server_url)
    except ValueError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    cfg = runtime.settings.team
    client = TeamClient(
        server_url,
        None,
        connect_timeout_s=cfg.connect_timeout_s,
        request_timeout_s=cfg.request_timeout_s,
        transport=runtime.team_transport,
    )
    async with client:
        try:
            info = await client.meta()
            check_compatible(info)
            reply = await client.login(
                LoginRequest(
                    username=body.username, password=body.password, device_name=device_name()
                )
            )
        except TeamError as exc:
            raise api_error(exc) from exc
    service = await runtime.start_team_session(server_url, SecretStr(reply.token))
    service.mark_checked(reply.user, info)
    log.info("team_signed_in", server=server_url, user=reply.user.username)
    return TeamLoginResult(token=reply.token, status=await service.status())


async def logout(runtime: Runtime) -> TeamStatus:
    """Revoke the token on the server when it answers, then forget it here. What was copied from
    the server stays on this machine; uploads still queued wait for the next sign-in."""
    service = runtime.team()
    if service is not None:
        try:
            await service.client.logout()
        except TeamError as exc:
            log.info("team_logout_unconfirmed", error=exc.message)
    await runtime.end_team_session()
    log.info("team_signed_out")
    return off_status(runtime.settings.team)
