"""Sharing analysis reports, without a real server: the queue, the switches, the copies kept to
read offline. The two-machine flow against a real server is in test_team_server.py."""

from __future__ import annotations

import datetime as dt

import httpx

from spinx_backend.runtime import Runtime
from spinx_backend.team.reports import queue_report_share
from spinx_backend.team.store import OutboxKind
from spinx_backend.team.uploads import process_due
from spinx_contracts.common import ApiSource, DocumentSource
from spinx_contracts.documents import DocumentOrigin
from spinx_contracts.report import (
    Citation,
    GroundingCheck,
    Report,
    ReportAuthor,
    ReportSection,
)
from spinx_contracts.team import (
    MAX_REPORT_LIST,
    ReportShareStatus,
    TeamReportListing,
    TeamRole,
    TeamStatus,
    TeamUser,
)
from tests.test_team import FakeServer, Unreachable, _signed_in

REPORT_ID = "rpt_0123456789abcdef"


def make_report(
    report_id: str = REPORT_ID,
    *documents: str,
    ticker: str = "HPG",
    author: ReportAuthor | None = None,
) -> Report:
    citations = [
        Citation(
            id=f"c{i + 1}",
            source=DocumentSource(document_id=sha, file_name=f"{ticker}_BCTC.pdf", page=1),
        )
        for i, sha in enumerate(documents)
    ]
    citations.append(
        Citation(
            id=f"c{len(citations) + 1}",
            source=ApiSource(
                provider="dnse", dataset="price/ohlc", fetched_at=dt.datetime.now(dt.UTC)
            ),
        )
    )
    return Report(
        id=report_id,
        ticker=ticker,
        title=f"{ticker}: sức khoẻ tài chính",
        created_at=dt.datetime(2026, 12, 19, 9, tzinfo=dt.UTC),
        provider="anthropic",
        model="claude-opus-5-5",
        facts=ReportSection(markdown="Tổng tài sản [^c1]."),
        analysis=ReportSection(markdown="Ổn định."),
        risks_disclaimer=ReportSection(markdown="Không phải khuyến nghị."),
        citations=citations,
        grounding=GroundingCheck(checked_numbers=1, passed=True),
        question="Sức khoẻ tài chính?",
        author=author,
    )


class CheckingServer(FakeServer):
    """Also answers the document check: the server has none of them."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/documents/check":
            self.requests.append(request)
            return httpx.Response(200, json={"documents": []})
        return super().__call__(request)


async def _share_status(
    client: httpx.AsyncClient, method: str, report_id: str = REPORT_ID
) -> ReportShareStatus:
    response = await client.request(method, f"/v1/team/reports/{report_id}/share")
    assert response.status_code == 200, response.text
    return ReportShareStatus.model_validate(response.json())


async def test_share_is_queued_and_cancelled_without_the_server(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = FakeServer()
    team = _signed_in(runtime, server)
    runtime.database().save_report(make_report())
    count = len(server.requests)

    assert (await _share_status(client, "GET")).state == "not_shared"
    assert (await _share_status(client, "POST")).state == "queued"
    assert team.store.item(OutboxKind.REPORT, REPORT_ID) is not None
    assert (await _share_status(client, "DELETE")).state == "not_shared"
    assert team.store.counts() == (0, 0)
    assert len(server.requests) == count  # never reached the server: nothing to withdraw there

    missing = await client.post("/v1/team/reports/rpt_ffffffffffffffff/share")
    assert missing.status_code == 404
    runtime.database().save_report(
        make_report("rpt_000000000000000b", author=ReportAuthor(username="bob")),
        origin=DocumentOrigin.TEAM,
    )
    theirs = await client.post("/v1/team/reports/rpt_000000000000000b/share")
    assert theirs.status_code == 409
    assert (await client.get("/v1/team/reports/report-1/share")).status_code == 422


async def test_auto_share_and_read_only_accounts(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    team = _signed_in(runtime, FakeServer())
    runtime.database().save_report(make_report())
    assert not queue_report_share(runtime, REPORT_ID)  # off by default
    on = await client.put("/v1/team/preferences", json={"auto_share_reports": True})
    status = TeamStatus.model_validate(on.json())
    assert (status.auto_share_reports, status.upload_documents) == (True, True)
    assert queue_report_share(runtime, REPORT_ID)
    assert (await _share_status(client, "GET")).state == "queued"

    team.store.remove(OutboxKind.REPORT, REPORT_ID)
    team.user = TeamUser(id="u3", username="rita", role=TeamRole.READER)
    assert not queue_report_share(runtime, REPORT_ID)
    refused = await client.post(f"/v1/team/reports/{REPORT_ID}/share")
    assert refused.status_code == 403


async def test_a_refused_share_says_why_and_can_be_retried(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    team = _signed_in(runtime, CheckingServer())
    gone = "e" * 64  # cited, but neither here nor on the server
    runtime.database().save_report(make_report(REPORT_ID, gone))
    await _share_status(client, "POST")
    assert await process_due(team) == 0
    failed = await _share_status(client, "GET")
    assert failed.state == "failed"
    assert failed.error
    assert "không còn" in failed.error
    assert (await _share_status(client, "POST")).state == "queued"


async def test_offline_the_copies_kept_here_are_shown(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    _signed_in(runtime, Unreachable())
    db = runtime.database()
    db.save_report(make_report())  # this machine's own: not a team report
    team_copy = make_report(
        "rpt_000000000000000b", author=ReportAuthor(username="bob", display_name="Bob")
    )
    db.save_report(team_copy, origin=DocumentOrigin.TEAM, contributed_by="Bob")

    listing = TeamReportListing.model_validate(
        (await client.get("/v1/team/reports", params={"ticker": "HPG"})).json()
    )
    assert listing.state == "offline"
    assert [(r.id, r.author.username, r.shared_at) for r in listing.reports] == [
        ("rpt_000000000000000b", "bob", None)
    ]
    assert listing.message
    assert "đã mở trên máy này" in listing.message
    opened = await client.get("/v1/team/reports/rpt_000000000000000b")
    assert opened.status_code == 200
    assert Report.model_validate(opened.json()) == team_copy
    assert (await client.get("/v1/team/reports/rpt_ffffffffffffffff")).status_code == 503

    # this machine's reports list (and the watchlist) never show team copies
    assert [r["id"] for r in (await client.get("/v1/reports")).json()] == [REPORT_ID]


async def test_offline_search_reads_the_copies_kept_here(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    _signed_in(runtime, Unreachable())
    db = runtime.database()
    bob = ReportAuthor(username="bob", display_name="Bob")
    db.save_report(
        make_report("rpt_000000000000000b", author=bob).model_copy(
            update={"title": "HPG: rủi ro NỢ VAY"}
        ),
        origin=DocumentOrigin.TEAM,
        contributed_by="Bob",
    )
    db.save_report(make_report("rpt_000000000000000c", author=bob), origin=DocumentOrigin.TEAM)

    async def ids(q: str) -> list[str]:
        response = await client.get("/v1/team/reports", params={"q": q})
        assert response.status_code == 200, response.text
        return [r.id for r in TeamReportListing.model_validate(response.json()).reports]

    assert await ids("no vay") == ["rpt_000000000000000b"]
    assert await ids("nợ thép") == []  # every word
    assert sorted(await ids("sức khoẻ")) == ["rpt_000000000000000b", "rpt_000000000000000c"]
    assert len(await ids("?")) == 2


async def test_search_goes_to_the_server_and_keeps_the_copies(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    class ListingServer(FakeServer):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/reports":
                self.requests.append(request)
                return httpx.Response(200, json={"reports": []})
            return super().__call__(request)

    server = ListingServer()
    _signed_in(runtime, server)
    db = runtime.database()
    kept = make_report("rpt_000000000000000b", author=ReportAuthor(username="b", display_name="B"))
    db.save_report(kept, origin=DocumentOrigin.TEAM)
    listing = await client.get("/v1/team/reports", params={"q": "Nợ  vay!", "ticker": "HPG"})
    assert listing.status_code == 200, listing.text
    sent = [r for r in server.requests if r.url.path == "/api/v1/reports"]
    assert [dict(r.url.params) for r in sent] == [
        {"limit": str(MAX_REPORT_LIST), "ticker": "HPG", "q": "no vay"}
    ]
    assert TeamReportListing.model_validate(listing.json()).reports == []
    # a search lists only what matched: the copies of other reports are not dropped
    assert db.report_origin(kept.id) == DocumentOrigin.TEAM
