"""Shared analysis reports: sharing needs the cited documents, reports never change, the author
or an admin withdraws them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.common import ApiSource, DocumentSource, ErrorCode
from spinx_contracts.report import Citation, GroundingCheck, Report, ReportSection
from spinx_contracts.team import PutResult, TeamReportDownload, TeamReportList, TeamRole
from spinx_server.db import audit_log, report_documents
from tests.conftest import bearer, make_user, token_for
from tests.test_documents import PDF, error, register

REPORTS = "/api/v1/reports"
OTHER_PDF = b"%PDF-1.7\n" + b"y" * 5000 + b"\n%%EOF\n"


def report(
    report_id: str = "rpt_0123456789abcdef",
    *documents: str,
    ticker: str = "HPG",
    title: str = "HPG: sức khoẻ tài chính",
) -> dict[str, Any]:
    citations = [
        Citation(
            id=f"c{i + 1}",
            source=DocumentSource(document_id=sha, file_name="HPG_2025Q3.pdf", page=3),
        )
        for i, sha in enumerate(documents)
    ]
    citations.append(
        Citation(
            id=f"c{len(citations) + 1}",
            source=ApiSource(
                provider="dnse",
                dataset="price/ohlc",
                fetched_at=datetime(2026, 12, 19, tzinfo=UTC),
            ),
        )
    )
    body = Report(
        id=report_id,
        ticker=ticker,
        title=title,
        created_at=datetime(2026, 12, 19, 9, tzinfo=UTC),
        provider="anthropic",
        model="claude-opus-5-5",
        facts=ReportSection(markdown="Tổng tài sản 1.000 đồng [^c1]."),
        analysis=ReportSection(markdown="Ổn định."),
        risks_disclaimer=ReportSection(markdown="Không phải khuyến nghị."),
        citations=citations,
        grounding=GroundingCheck(checked_numbers=1, passed=True),
        question="Đánh giá sức khoẻ tài chính",
    )
    return {"report": body.model_dump(mode="json")}


@pytest.fixture
async def alice(client: httpx.AsyncClient, engine: AsyncEngine) -> dict[str, str]:
    await make_user(engine, "alice", role=TeamRole.MEMBER)
    return bearer(await token_for(client, "alice"))


@pytest.fixture
async def bob(client: httpx.AsyncClient, engine: AsyncEngine) -> dict[str, str]:
    await make_user(engine, "bob", role=TeamRole.MEMBER)
    return bearer(await token_for(client, "bob"))


async def share(
    client: httpx.AsyncClient, auth: dict[str, str], body: dict[str, Any]
) -> httpx.Response:
    return await client.post(REPORTS, json=body, headers=auth)


async def listed(client: httpx.AsyncClient, auth: dict[str, str], **params: str) -> list[str]:
    response = await client.get(REPORTS, params=params, headers=auth)
    assert response.status_code == 200, response.text
    return [r.id for r in TeamReportList.model_validate(response.json()).reports]


async def test_reports_need_a_session(client: httpx.AsyncClient) -> None:
    assert (await client.get(REPORTS)).status_code == 401
    assert (await client.post(REPORTS, json=report())).status_code == 401
    assert (await client.get(f"{REPORTS}/rpt_0123456789abcdef")).status_code == 401
    assert (await client.delete(f"{REPORTS}/rpt_0123456789abcdef")).status_code == 401


async def test_share_needs_the_cited_documents_first(
    client: httpx.AsyncClient, engine: AsyncEngine, alice: dict[str, str]
) -> None:
    sha = await register(client, alice)
    other = await register(client, alice, OTHER_PDF)
    missing = "f" * 64
    refused = await share(client, alice, report("rpt_0123456789abcdef", sha, missing))
    assert refused.status_code == 409
    assert error(refused).code == ErrorCode.DATA_MISSING
    assert error(refused).detail == missing

    first = await share(client, alice, report("rpt_0123456789abcdef", sha, other))
    assert first.status_code == 201, first.text
    assert PutResult.model_validate(first.json()).created
    again = await share(client, alice, report("rpt_0123456789abcdef", sha, other))
    assert again.status_code == 200
    assert not PutResult.model_validate(again.json()).created
    async with engine.connect() as conn:
        cited = sorted((await conn.execute(select(report_documents.c.document_sha256))).scalars())
        actions = list((await conn.execute(select(audit_log.c.action))).scalars())
    assert cited == sorted([sha, other])
    assert actions.count("report.share") == 1


async def test_shape_is_checked(client: httpx.AsyncClient, alice: dict[str, str]) -> None:
    bad_id = await share(client, alice, report("rpt_XYZ"))
    assert bad_id.status_code == 422
    body = report()
    body["report"]["unknown"] = 1
    assert (await share(client, alice, body)).status_code == 422
    assert (await client.get(f"{REPORTS}/report-1", headers=alice)).status_code == 422


async def test_readers_read_but_do_not_share(
    client: httpx.AsyncClient, engine: AsyncEngine, alice: dict[str, str]
) -> None:
    await make_user(engine, "rita", role=TeamRole.READER)
    rita = bearer(await token_for(client, "rita"))
    refused = await share(client, rita, report())
    assert refused.status_code == 403
    assert (await share(client, alice, report())).status_code == 201
    assert await listed(client, rita) == ["rpt_0123456789abcdef"]


async def test_read_back_with_its_author(
    client: httpx.AsyncClient, alice: dict[str, str], bob: dict[str, str]
) -> None:
    sha = await register(client, alice, PDF)
    body = report("rpt_0123456789abcdef", sha)
    body["report"]["author"] = {"username": "mallory"}  # the server says who shared it
    assert (await share(client, alice, body)).status_code == 201
    response = await client.get(f"{REPORTS}/rpt_0123456789abcdef", headers=bob)
    assert response.status_code == 200, response.text
    download = TeamReportDownload.model_validate(response.json())
    assert download.report.author is not None
    assert (download.report.author.username, download.report.author.display_name) == (
        "alice",
        "Alice",
    )
    assert download.report.question == "Đánh giá sức khoẻ tài chính"
    assert len(download.report.citations) == 2
    listing = TeamReportList.model_validate((await client.get(REPORTS, headers=bob)).json()).reports
    assert [(r.id, r.author.username, r.citation_count, r.grounding_passed) for r in listing] == [
        ("rpt_0123456789abcdef", "alice", 2, True)
    ]


async def test_filters(
    client: httpx.AsyncClient, alice: dict[str, str], bob: dict[str, str]
) -> None:
    assert (await share(client, alice, report("rpt_000000000000000a"))).status_code == 201
    assert (
        await share(client, bob, report("rpt_000000000000000b", ticker="FPT"))
    ).status_code == 201
    assert await listed(client, bob) == ["rpt_000000000000000b", "rpt_000000000000000a"]
    assert await listed(client, bob, ticker="HPG") == ["rpt_000000000000000a"]
    assert await listed(client, bob, author="bob") == ["rpt_000000000000000b"]
    assert await listed(client, bob, limit="1") == ["rpt_000000000000000b"]
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert await listed(client, bob, since=later) == []
    naive = await client.get(REPORTS, params={"since": "2026-12-01T00:00:00"}, headers=bob)
    assert naive.status_code == 422


async def test_an_id_belongs_to_its_author(
    client: httpx.AsyncClient, alice: dict[str, str], bob: dict[str, str]
) -> None:
    assert (await share(client, alice, report())).status_code == 201
    taken = await share(client, bob, report(title="khác"))
    assert taken.status_code == 409
    download = TeamReportDownload.model_validate(
        (await client.get(f"{REPORTS}/rpt_0123456789abcdef", headers=bob)).json()
    )
    assert download.report.title == "HPG: sức khoẻ tài chính"


async def test_withdraw_by_the_author_and_share_again(
    client: httpx.AsyncClient, alice: dict[str, str], bob: dict[str, str]
) -> None:
    path = f"{REPORTS}/rpt_0123456789abcdef"
    assert (await share(client, alice, report())).status_code == 201
    assert (await client.delete(path, headers=bob)).status_code == 403
    assert (await client.delete(path, headers=alice)).status_code == 204
    assert (await client.delete(path, headers=alice)).status_code == 204  # already withdrawn
    assert (await client.get(path, headers=bob)).status_code == 404
    assert await listed(client, bob) == []
    assert (
        await client.delete(f"{REPORTS}/rpt_ffffffffffffffff", headers=alice)
    ).status_code == 404

    again = await share(client, alice, report())
    assert again.status_code == 201
    assert (await client.get(path, headers=bob)).status_code == 200


async def test_an_admin_withdraws_for_good(
    client: httpx.AsyncClient, engine: AsyncEngine, alice: dict[str, str]
) -> None:
    await make_user(engine, "root", role=TeamRole.ADMIN)
    admin = bearer(await token_for(client, "root"))
    path = f"{REPORTS}/rpt_0123456789abcdef"
    assert (await share(client, alice, report())).status_code == 201
    assert (await client.delete(path, headers=admin)).status_code == 204
    refused = await share(client, alice, report())
    assert refused.status_code == 403
    assert "Quản trị viên" in error(refused).message
    async with engine.connect() as conn:
        rows = list(await conn.execute(select(audit_log.c.action, audit_log.c.detail)))
    withdrawn = [r.detail for r in rows if r.action == "report.withdraw"]
    assert withdrawn == [{"by_author": False}]
