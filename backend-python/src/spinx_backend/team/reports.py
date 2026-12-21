"""Analysis reports and the team server (ADR 0011).

Sharing is the user's choice, per report, or for every new report with ``auto_share_reports``
(off by default). A shared report goes through the upload queue (:func:`.uploads.upload_report`):
first the documents its citations point to, then the report, which the server refuses while it
lacks any of them. Whoever opens it can then open its sources.

Reports other members shared are read from the server and kept here (``origin = team``) to read
again offline. They are never listed with this machine's own reports and never reach the agent:
what another member wrote is their opinion, not data.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import structlog

from spinx_backend.errors import ApiError
from spinx_backend.team.client import TeamError, TeamRejectedError
from spinx_backend.team.service import api_error
from spinx_backend.team.store import OutboxKind, OutboxState
from spinx_backend.team.sync import ensure_documents
from spinx_contracts.common import ErrorCode
from spinx_contracts.documents import DocumentOrigin
from spinx_contracts.report import Report, cited_document_ids, report_search_text
from spinx_contracts.team import (
    MAX_REPORT_LIST,
    ReportShareState,
    ReportShareStatus,
    TeamReportListing,
    TeamReportSummary,
    TeamRole,
)
from spinx_contracts.text import search_words

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime
    from spinx_backend.team.service import TeamService

log = structlog.get_logger(__name__)

NOT_FOUND = "Không tìm thấy báo cáo"
WITHDRAWN = "Báo cáo này đã bị rút khỏi máy chủ nhóm."


def _may_share(service: TeamService) -> bool:
    return service.user is None or service.user.role is not TeamRole.READER


def queue_report_share(runtime: Runtime, report_id: str) -> bool:
    """Hook for a new report: queue it when signed in with ``auto_share_reports`` on."""
    team = runtime.team()
    if team is None or not team.settings.auto_share_reports or not _may_share(team):
        return False
    team.store.requeue(OutboxKind.REPORT, report_id)
    team.wake()
    return True


def share_status(service: TeamService, report_id: str) -> ReportShareStatus:
    item = service.store.item(OutboxKind.REPORT, report_id)
    if item is not None:
        state, error = item
        if state is OutboxState.FAILED:
            return ReportShareStatus(
                report_id=report_id, state=ReportShareState.FAILED, error=error
            )
        return ReportShareStatus(report_id=report_id, state=ReportShareState.QUEUED)
    shared_at = service.store.shared_at(report_id)
    if shared_at is not None:
        return ReportShareStatus(
            report_id=report_id, state=ReportShareState.SHARED, shared_at=shared_at
        )
    return ReportShareStatus(report_id=report_id, state=ReportShareState.NOT_SHARED)


def share(service: TeamService, report_id: str) -> ReportShareStatus:
    """Queue one of this machine's reports (again, after a refusal)."""
    origin = service.runtime.database().report_origin(report_id)
    if origin is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND, detail=report_id)
    if origin is DocumentOrigin.TEAM:
        raise ApiError(
            409, ErrorCode.VALIDATION_ERROR, "Báo cáo của thành viên khác đã có trên máy chủ nhóm."
        )
    if not _may_share(service):
        raise ApiError(403, ErrorCode.FORBIDDEN, "Tài khoản chỉ đọc không chia sẻ được báo cáo.")
    service.store.requeue(OutboxKind.REPORT, report_id)
    service.wake()
    return share_status(service, report_id)


async def withdraw(service: TeamService, report_id: str) -> ReportShareStatus:
    """Cancel a queued share, or take the report off the server (its author, or an admin; the
    server decides). A team copy kept here goes too."""
    db = service.runtime.database()
    service.store.remove(OutboxKind.REPORT, report_id)
    origin = db.report_origin(report_id)
    if origin is DocumentOrigin.LOCAL and service.store.shared_at(report_id) is None:
        return share_status(service, report_id)  # never reached the server
    try:
        await service.client.withdraw_report(report_id)
    except TeamRejectedError as exc:
        if exc.status != 404:
            raise
    service.note_ok()
    service.store.unmark_shared(report_id)
    if origin is DocumentOrigin.TEAM:
        db.delete_report(report_id)
    log.info("team_report_withdrawn", report_id=report_id)
    return share_status(service, report_id)


def _cached_summary(report: Report) -> TeamReportSummary | None:
    if report.author is None:
        return None
    return TeamReportSummary(
        id=report.id,
        ticker=report.ticker,
        title=report.title,
        created_at=report.created_at,
        provider=report.provider,
        model=report.model,
        grounding_passed=report.grounding.passed,
        citation_count=len(report.citations),
        author=report.author,
    )


async def team_reports(
    service: TeamService, ticker: str | None, q: str | None = None
) -> TeamReportListing:
    """What members shared, newest first, or (``q``) those with every word of ``q``, best match
    first. The server not answering: the team reports opened on this machine before."""
    words = search_words(q or "")
    message = service.last_error
    if service.usable:
        try:
            reports = await service.client.reports(ticker, " ".join(words) or None)
        except TeamError as exc:
            service.note(exc)
            message = exc.message
        else:
            service.note_ok()
            # the whole list: what is not in it was withdrawn
            if not words and len(reports) < MAX_REPORT_LIST:
                _forget_withdrawn(service, ticker, {r.id for r in reports})
            return TeamReportListing(state=service.state, reports=reports)
    cached = service.runtime.database().list_reports(ticker, origin=DocumentOrigin.TEAM)
    if words:
        cached = [r for r in cached if set(words) <= set(report_search_text(r).split())]
    summaries = [s for s in map(_cached_summary, cached) if s is not None]
    note = "Đang hiện các báo cáo nhóm đã mở trên máy này."
    return TeamReportListing(
        state=service.state,
        reports=summaries,
        message=f"{message} {note}" if message else note,
    )


def _forget_withdrawn(service: TeamService, ticker: str | None, listed: set[str]) -> None:
    """Drop the copies kept here of team reports the server no longer lists, so they do not come
    back in the offline list."""
    db = service.runtime.database()
    for kept in db.list_reports(ticker, origin=DocumentOrigin.TEAM):
        if kept.id not in listed:
            db.delete_report(kept.id)
            log.info("team.report_copy_dropped", report_id=kept.id)


async def open_team_report(service: TeamService, report_id: str) -> Report:
    """A report as the server has it (with its author), kept here to read offline, with the
    documents its citations point to copied in. The server not answering: the copy kept here."""
    db = service.runtime.database()
    origin = db.report_origin(report_id)
    unreachable = service.last_error or "Máy chủ nhóm không trả lời."
    if service.usable:
        try:
            download = await service.client.report(report_id)
        except TeamRejectedError as exc:
            raise api_error(exc) from exc
        except TeamError as exc:
            service.note(exc)
            unreachable = exc.message
        else:
            service.note_ok()
            if download is None:  # withdrawn (or never shared)
                if origin is DocumentOrigin.TEAM:
                    db.delete_report(report_id)
                raise ApiError(404, ErrorCode.NOT_FOUND, WITHDRAWN, detail=report_id)
            return await _keep(service, download.report, origin)
    cached = db.get_report(report_id) if origin is not None else None
    if cached is None:
        raise ApiError(503, ErrorCode.PROVIDER_UNAVAILABLE, unreachable, retryable=True)
    return cached


async def _keep(service: TeamService, report: Report, origin: DocumentOrigin | None) -> Report:
    if origin is not DocumentOrigin.LOCAL:  # never overwrite this machine's own report
        author = report.author.display_name or report.author.username if report.author else None
        service.runtime.database().save_report(
            report,
            origin=DocumentOrigin.TEAM,
            contributed_by=author,
            synced_at=dt.datetime.now(dt.UTC),
        )
    try:
        await ensure_documents(service, cited_document_ids(report), report.ticker or "*")
    except TeamError as exc:  # the report reads without them; opening a source says why not
        service.note(exc)
        log.info("team_report_sources_skipped", report_id=report.id, error=exc.message)
    return report
