"""Analysis reports members chose to share.

Everyone signed in may read; members and admins may share. A shared report never changes: sharing
it again is a no-op, its author (or an admin) may withdraw it, and a correction is a new report.
Every document its citations point to must be on the server already (409 lists the missing ones),
so whoever opens the report can open its sources. The server checks the report's shape, never
its content: what a member wrote is shown to others as that member's opinion.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi import Path as PathParam
from sqlalchemy import func, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from spinx_contracts.common import ErrorCode, Ticker
from spinx_contracts.report import (
    REPORT_ID_PATTERN,
    Report,
    ReportAuthor,
    cited_document_ids,
    report_search_text,
)
from spinx_contracts.team import (
    MAX_REPORT_DOCUMENTS,
    MAX_REPORT_LIST,
    PutResult,
    ReportShare,
    TeamReportDownload,
    TeamReportList,
    TeamReportSummary,
    TeamRole,
)
from spinx_contracts.text import search_words
from spinx_server.audit import audit
from spinx_server.db import documents, report_documents, reports, users
from spinx_server.deps import EngineDep, Session, SessionDep, check_protocol, client_ip
from spinx_server.deps import require_role as _require_role
from spinx_server.errors import ApiError

router = APIRouter(dependencies=[Depends(check_protocol)])

ReportIdPath = Annotated[str, PathParam(pattern=REPORT_ID_PATTERN)]
Sharer = Annotated[Session, Depends(_require_role(TeamRole.ADMIN, TeamRole.MEMBER))]
NOT_FOUND = "Không có báo cáo này trên máy chủ nhóm, hoặc báo cáo đã bị rút."
_REPORT_ID = re.compile(REPORT_ID_PATTERN)


def _invalid(message: str, detail: str | None = None) -> ApiError:
    return ApiError(422, ErrorCode.VALIDATION_ERROR, message, detail=detail)


def _author(row: Any) -> ReportAuthor:
    """From a row with the author's ``username`` and ``display_name``."""
    return ReportAuthor(username=str(row.username), display_name=row.display_name)


def _listing() -> Any:
    return (
        select(
            reports.c.id,
            reports.c.ticker,
            reports.c.title,
            reports.c.created_at,
            reports.c.shared_at,
            reports.c.provider,
            reports.c.model,
            reports.c.grounding_passed,
            reports.c.citation_count,
            users.c.username,
            users.c.display_name,
        )
        .select_from(reports.join(users, users.c.id == reports.c.author_id))
        .where(reports.c.withdrawn_at.is_(None))
    )


@router.get("/reports")
async def list_reports(
    _session: SessionDep,
    engine: EngineDep,
    ticker: Annotated[Ticker | None, Query()] = None,
    author: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    since: Annotated[datetime | None, Query(description="Chia sẻ từ lúc này (có múi giờ).")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_REPORT_LIST)] = 200,
    q: Annotated[
        str | None,
        Query(
            max_length=200,
            description="Từ khoá: mọi từ phải có trong tiêu đề, câu hỏi hoặc "
            "nội dung (không phân biệt dấu).",
        ),
    ] = None,
) -> TeamReportList:
    query = _listing()
    order: list[Any] = [reports.c.shared_at.desc(), reports.c.id]
    if words := search_words(q or ""):
        matching = func.to_tsquery(literal_column("'simple'::regconfig"), " & ".join(words))
        query = query.where(reports.c.tsv.bool_op("@@")(matching))
        order.insert(0, func.ts_rank(reports.c.tsv, matching).desc())
    if ticker is not None:
        query = query.where(reports.c.ticker == ticker)
    if author is not None:
        query = query.where(users.c.username == author)
    if since is not None:
        if since.tzinfo is None:
            raise _invalid("since cần có múi giờ.")
        query = query.where(reports.c.shared_at >= since)
    query = query.order_by(*order).limit(limit)
    async with engine.connect() as conn:
        rows = await conn.execute(query)
        return TeamReportList(
            reports=[
                TeamReportSummary(
                    id=r.id,
                    ticker=r.ticker,
                    title=r.title,
                    created_at=r.created_at,
                    shared_at=r.shared_at,
                    provider=r.provider,
                    model=r.model,
                    grounding_passed=r.grounding_passed,
                    citation_count=r.citation_count,
                    author=_author(r),
                )
                for r in rows
            ]
        )


@router.get("/reports/{report_id}")
async def get_report(
    report_id: ReportIdPath, _session: SessionDep, engine: EngineDep
) -> TeamReportDownload:
    query = (
        select(reports.c.report, reports.c.shared_at, users.c.username, users.c.display_name)
        .select_from(reports.join(users, users.c.id == reports.c.author_id))
        .where(reports.c.id == report_id, reports.c.withdrawn_at.is_(None))
    )
    async with engine.connect() as conn:
        row = (await conn.execute(query)).first()
    if row is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND)
    report = Report.model_validate(row.report).model_copy(update={"author": _author(row)})
    return TeamReportDownload(report=report, shared_at=row.shared_at)


async def _missing_documents(conn: AsyncConnection, wanted: list[str]) -> list[str]:
    if not wanted:
        return []
    rows = await conn.execute(
        select(documents.c.sha256).where(
            documents.c.sha256.in_(wanted), documents.c.withdrawn_at.is_(None)
        )
    )
    present = {r.sha256 for r in rows}
    return [sha for sha in wanted if sha not in present]


@router.post("/reports")
async def share_report(
    body: ReportShare,
    session: Sharer,
    engine: EngineDep,
    request: Request,
    response: Response,
) -> PutResult:
    report = body.report.model_copy(update={"author": None})
    if not _REPORT_ID.match(report.id):
        raise _invalid("Mã báo cáo không hợp lệ.", report.id[:40])
    cited = cited_document_ids(report)
    if len(cited) > MAX_REPORT_DOCUMENTS:
        raise _invalid(f"Báo cáo trích dẫn quá {MAX_REPORT_DOCUMENTS} tài liệu.")
    async with engine.begin() as conn:
        missing = await _missing_documents(conn, cited)
        if missing:
            raise ApiError(
                409,
                ErrorCode.DATA_MISSING,
                f"Máy chủ nhóm chưa có {len(missing)} tài liệu báo cáo trích dẫn.",
                detail=", ".join(missing[:10]),
            )
        stored = (
            await conn.execute(
                pg_insert(reports)
                .values(
                    id=report.id,
                    ticker=report.ticker,
                    title=report.title,
                    author_id=session.user_id,
                    created_at=report.created_at,
                    provider=report.provider,
                    model=report.model,
                    grounding_passed=report.grounding.passed,
                    citation_count=len(report.citations),
                    report=report.model_dump(mode="json"),
                    folded=report_search_text(report),
                )
                .on_conflict_do_nothing(index_elements=[reports.c.id])
                .returning(reports.c.id)
            )
        ).first()
        if stored is None:
            if not await _reinstate(conn, report.id, session):
                return PutResult(created=False, detail="Báo cáo đã được chia sẻ.")
        elif cited:
            await conn.execute(
                pg_insert(report_documents)
                .values([{"report_id": report.id, "document_sha256": sha} for sha in cited])
                .on_conflict_do_nothing()
            )
        await audit(
            conn,
            "report.share",
            actor=session.username,
            user_id=session.user_id,
            object_type="report",
            object_id=report.id,
            ip=client_ip(request),
            detail={"ticker": report.ticker, "title": report.title, "documents": len(cited)},
        )
    response.status_code = 201
    return PutResult(created=True)


async def _reinstate(conn: AsyncConnection, report_id: str, session: Session) -> bool:
    """The id is taken: True when it is the author's own withdrawn report, now shared again;
    False when it is shared already. Raises for another member's report, or one an admin
    withdrew."""
    row = (
        await conn.execute(
            select(reports.c.author_id, reports.c.withdrawn_at, reports.c.withdrawn_by).where(
                reports.c.id == report_id
            )
        )
    ).one()
    if row.author_id != session.user_id:
        raise ApiError(
            409, ErrorCode.VALIDATION_ERROR, "Mã báo cáo này đã được thành viên khác dùng."
        )
    if row.withdrawn_at is None:
        return False
    if row.withdrawn_by is not None and row.withdrawn_by != session.user_id:
        raise ApiError(
            403, ErrorCode.FORBIDDEN, "Quản trị viên đã rút báo cáo này; không chia sẻ lại được."
        )
    await conn.execute(
        update(reports)
        .where(reports.c.id == report_id)
        .values(withdrawn_at=None, withdrawn_by=None, shared_at=func.now())
    )
    return True


@router.delete("/reports/{report_id}", status_code=204)
async def withdraw_report(
    report_id: ReportIdPath, session: SessionDep, engine: EngineDep, request: Request
) -> None:
    """The author, or an admin, hides the report from everyone. Already withdrawn: nothing to
    do."""
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                select(reports.c.author_id, reports.c.withdrawn_at).where(reports.c.id == report_id)
            )
        ).first()
        if row is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND)
        is_author = row.author_id == session.user_id
        if not is_author and session.role is not TeamRole.ADMIN:
            raise ApiError(
                403, ErrorCode.FORBIDDEN, "Chỉ người chia sẻ hoặc quản trị viên rút được báo cáo."
            )
        if row.withdrawn_at is not None:
            return
        await conn.execute(
            update(reports)
            .where(reports.c.id == report_id)
            .values(withdrawn_at=func.now(), withdrawn_by=session.user_id)
        )
        await audit(
            conn,
            "report.withdraw",
            actor=session.username,
            user_id=session.user_id,
            object_type="report",
            object_id=report_id,
            ip=client_ip(request),
            detail={"by_author": is_author},
        )
