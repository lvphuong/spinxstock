"""The team server as the app sees it (ADR 0011).

``login`` and ``logout`` are for the Rust core only: it is not on the webview's route list, it
passes the password through and stores the token it gets back. The other routes are for the
webview. Without a sign-in they answer from local state and never call the server.

Reports: ``/reports`` lists and opens what members shared; ``/reports/{id}/share`` shares one of
this machine's reports, says where it stands, and withdraws it.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi import Path as PathParam

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.api.documents import document_detail
from spinx_backend.config import SettingsFileError
from spinx_backend.errors import ApiError
from spinx_backend.runtime import Runtime
from spinx_backend.team import reports
from spinx_backend.team.client import TeamError
from spinx_backend.team.service import TeamService, api_error, login, logout, off_status
from spinx_backend.team.store import MARKET_KINDS, OutboxKind
from spinx_backend.team.sync import ensure_ticker
from spinx_contracts.common import ErrorCode, Sha256Hex, Ticker
from spinx_contracts.documents import DocumentDetail, DocumentOrigin
from spinx_contracts.report import Report, ReportId
from spinx_contracts.team import (
    ReportShareStatus,
    TeamLoginRequest,
    TeamLoginResult,
    TeamPreferences,
    TeamQueued,
    TeamReportListing,
    TeamState,
    TeamStatus,
    TeamSyncResult,
)

router = APIRouter(prefix="/v1/team", tags=["team"])

NOT_SIGNED_IN = "Chưa đăng nhập máy chủ nhóm."


def _session(runtime: Runtime) -> TeamService:
    team = runtime.team()
    if team is None:
        raise ApiError(409, ErrorCode.VALIDATION_ERROR, NOT_SIGNED_IN)
    return team


async def _status(runtime: Runtime) -> TeamStatus:
    team = runtime.team()
    return off_status(runtime.settings.team) if team is None else await team.status()


@router.get("/status", response_model=TeamStatus)
async def team_status(runtime: RuntimeDep) -> TeamStatus:
    return await _status(runtime)


@router.post("/login", response_model=TeamLoginResult)
async def team_login(body: TeamLoginRequest, runtime: RuntimeDep) -> TeamLoginResult:
    """Rust core only. The token in the reply must not reach the webview."""
    try:
        return await login(runtime, body)
    except SettingsFileError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc


@router.post("/logout", response_model=TeamStatus)
async def team_logout(runtime: RuntimeDep) -> TeamStatus:
    """Rust core only; it removes the stored token afterwards."""
    try:
        return await logout(runtime)
    except SettingsFileError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc


@router.put("/preferences", response_model=TeamStatus)
async def team_preferences(body: TeamPreferences, runtime: RuntimeDep) -> TeamStatus:
    """Upload switches. Documents queued while uploads are off wait for them to come back on;
    market data queued is dropped (it is cheap to fetch again, and others contribute it too)."""
    changes = body.model_dump(exclude_none=True)
    team_settings = runtime.settings.team.model_copy(update=changes)
    try:
        runtime.save_team_settings(team_settings)
    except SettingsFileError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    team = runtime.team()
    if team is not None:
        if body.upload_market is False:
            team.store.drop(MARKET_KINDS)
        if any(changes.values()):
            team.wake()
    return await _status(runtime)


@router.post("/sync/{ticker}", response_model=TeamSyncResult)
async def team_sync(
    ticker: Annotated[Ticker, PathParam()],
    runtime: RuntimeDep,
    force: Annotated[bool, Query()] = False,
) -> TeamSyncResult:
    """Copy the ticker's documents from the server. Not signed in: does nothing."""
    team = runtime.team()
    if team is None:
        return TeamSyncResult(ticker=ticker, state=TeamState.OFF)
    return await ensure_ticker(team, ticker, force=force)


@router.post("/outbox/backfill", response_model=TeamQueued)
async def team_backfill(runtime: RuntimeDep) -> TeamQueued:
    """Queue every document ingested on this machine (those the server has are skipped)."""
    team = _session(runtime)
    ids = runtime.database().document_ids(DocumentOrigin.LOCAL)
    queued = team.store.enqueue(OutboxKind.DOCUMENT, ids)
    team.wake()
    return TeamQueued(queued=queued)


@router.post("/outbox/retry", response_model=TeamQueued)
async def team_retry(runtime: RuntimeDep) -> TeamQueued:
    team = _session(runtime)
    queued = team.store.retry_failed()
    team.wake()
    return TeamQueued(queued=queued)


@router.post("/documents/{document_id}/fetch", response_model=DocumentDetail)
async def team_fetch_original(
    document_id: Annotated[Sha256Hex, PathParam()], runtime: RuntimeDep
) -> DocumentDetail:
    """Download a team document's original. Asking again while it downloads waits for the same
    download; giving up (timeout) does not stop it."""
    team = _session(runtime)
    if runtime.database().get_document(document_id) is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy tài liệu")
    try:
        await team.fetch_original(document_id)
    except TeamError as exc:
        raise api_error(exc) from exc
    return document_detail(runtime, document_id)


# ---------------------------------------------------------------------- reports

ReportIdPath = Annotated[ReportId, PathParam()]


@router.get("/reports", response_model=TeamReportListing)
async def team_reports(
    runtime: RuntimeDep,
    ticker: Annotated[Ticker | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> TeamReportListing:
    """What members shared, or those with every word of ``q``. Not signed in: nothing (the app
    shows no team reports then)."""
    team = runtime.team()
    if team is None:
        return TeamReportListing(state=TeamState.OFF, reports=[])
    return await reports.team_reports(team, ticker, q)


@router.get("/reports/{report_id}", response_model=Report)
async def team_report(report_id: ReportIdPath, runtime: RuntimeDep) -> Report:
    """A shared report, kept on this machine to read offline, with the documents it cites."""
    return await reports.open_team_report(_session(runtime), report_id)


@router.get("/reports/{report_id}/share", response_model=ReportShareStatus)
async def report_share_status(report_id: ReportIdPath, runtime: RuntimeDep) -> ReportShareStatus:
    return reports.share_status(_session(runtime), report_id)


@router.post("/reports/{report_id}/share", response_model=ReportShareStatus)
async def share_report(report_id: ReportIdPath, runtime: RuntimeDep) -> ReportShareStatus:
    """Queue one of this machine's reports, after the documents it cites (or retry it)."""
    return reports.share(_session(runtime), report_id)


@router.delete("/reports/{report_id}/share", response_model=ReportShareStatus)
async def withdraw_report(report_id: ReportIdPath, runtime: RuntimeDep) -> ReportShareStatus:
    """Cancel a queued share, or withdraw the report from the server (author or admin)."""
    team = _session(runtime)
    try:
        return await reports.withdraw(team, report_id)
    except TeamError as exc:
        team.note(exc)
        raise api_error(exc) from exc
