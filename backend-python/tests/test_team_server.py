"""Two machines and a real team server (in-process over ASGI, on the PostgreSQL of
server/deploy/docker-compose.test.yml). Skipped unless ``SPINX_SERVER_TEST_DATABASE_URL`` is set.

Machine A ingests a statement and its worker uploads it; machine B, with its own data folder,
signs in, opens the ticker and has the same numbers and search index without ingesting anything.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pymupdf
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import insert, make_url, text

from spinx_backend.agent.citations import CitationRegistry
from spinx_backend.agent.tools import ToolContext, enabled_tools, run_tool
from spinx_backend.app import create_app as create_sidecar
from spinx_backend.config import AppSettings
from spinx_backend.documents.layout import PageText
from spinx_backend.runtime import Runtime
from spinx_backend.tasks.manager import TaskManager
from spinx_backend.team.client import TeamClient
from spinx_backend.team.search import search_team
from spinx_backend.team.service import TeamService
from spinx_contracts.documents import (
    EXTRACTOR_VERSION,
    DocumentMeta,
    DocumentOrigin,
    DocumentType,
    IngestStatus,
)
from spinx_contracts.market import MarketStatus, last_final_session
from spinx_contracts.report import Report
from spinx_contracts.team import (
    ChunkSetUpload,
    FactSetUpload,
    LoginRequest,
    OcrPage,
    PageSetUpload,
    ReportShareStatus,
    SearchMatch,
    TeamChunk,
    TeamLoginResult,
    TeamQueued,
    TeamReportListing,
    TeamRole,
    TeamStatus,
    TeamSyncResult,
)
from tests.conftest import TOKEN
from tests.fakes import FakeEmbeddings
from tests.test_api_data import FakeProvider, _ingest
from tests.test_doc_excel import _workbook

asyncpg = pytest.importorskip("asyncpg")
spinx_server_app = pytest.importorskip("spinx_server.app")
from spinx_server.config import ServerSettings  # noqa: E402
from spinx_server.db import make_engine, metadata, users  # noqa: E402
from spinx_server.migrate import upgrade  # noqa: E402
from spinx_server.security import hash_password  # noqa: E402

ADMIN_URL_ENV = "SPINX_SERVER_TEST_DATABASE_URL"
SERVER = "http://localhost:8740"
PASSWORD = "correct horse battery staple"


async def _admin(admin_url: str, statement: str) -> None:
    plain = make_url(admin_url).set(drivername="postgresql").render_as_string(hide_password=False)
    conn = await asyncpg.connect(plain)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    admin_url = os.environ.get(ADMIN_URL_ENV)
    if not admin_url:
        pytest.skip(f"{ADMIN_URL_ENV} is not set: no PostgreSQL to test against")
    name = f"spinx_client_test_{secrets.token_hex(4)}"
    asyncio.run(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    url = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    try:
        upgrade(url)
        yield url
    finally:
        asyncio.run(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def server(database_url: str, tmp_path: Path) -> AsyncIterator[FastAPI]:
    engine = make_engine(database_url)
    tables = ", ".join(t.name for t in metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        for username, role in (
            ("alice", TeamRole.MEMBER),
            ("bob", TeamRole.MEMBER),
            ("rita", TeamRole.READER),
        ):
            await conn.execute(
                insert(users).values(
                    username=username,
                    display_name=username.title(),
                    password_hash=hash_password(PASSWORD),
                    role=role.value,
                )
            )
    await engine.dispose()
    settings = ServerSettings(
        database_url=SecretStr(database_url),
        login_delay_base_s=0,
        log_json=False,
        log_level="warning",
        blob_dir=tmp_path / "server-blobs",
        max_extractor_version=2,  # as if apps with a newer extractor were already out
    )
    app = spinx_server_app.create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


class Machine:
    """One desktop: its own data folder, sidecar app and HTTP client."""

    def __init__(self, root: Path, server: FastAPI) -> None:
        root.mkdir(parents=True)
        self.root = root
        self.runtime = Runtime(
            settings=AppSettings(demo_step_delay_s=0.01, sse_heartbeat_s=0.5),
            auth_token=SecretStr(TOKEN),
            data_dir=root,
            tasks=TaskManager(),
            embedding_provider=FakeEmbeddings(),
            market_provider=FakeProvider(),
            team_transport=httpx.ASGITransport(app=server),
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_sidecar(self.runtime)),
            base_url="http://sidecar.test",
            headers={"Authorization": f"Bearer {TOKEN}", "X-Spinx-Protocol": "1"},
            timeout=30,
        )

    async def login(self, username: str) -> TeamStatus:
        response = await self.client.post(
            "/v1/team/login",
            json={"server_url": SERVER, "username": username, "password": PASSWORD},
        )
        assert response.status_code == 200, response.text
        return TeamLoginResult.model_validate(response.json()).status

    @property
    def team(self) -> TeamService:
        team = self.runtime.team()
        assert team is not None
        return team

    async def status(self) -> TeamStatus:
        return TeamStatus.model_validate((await self.client.get("/v1/team/status")).json())

    async def aclose(self) -> None:
        await self.client.aclose()
        await self.runtime.tasks.shutdown()
        await self.runtime.aclose()


@pytest.fixture
async def machines(server: FastAPI, tmp_path: Path) -> AsyncIterator[Callable[[str], Machine]]:
    made: list[Machine] = []

    def make(name: str) -> Machine:
        machine = Machine(tmp_path / name, server)
        made.append(machine)
        return machine

    yield make
    for machine in made:
        await machine.aclose()


async def until(check: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(15):
        while not await check():  # noqa: ASYNC110 - polls another task's database writes
            await asyncio.sleep(0.05)


async def _uploaded(machine: Machine) -> bool:
    pending, failed = machine.team.store.counts()
    assert failed == 0, machine.team.store.last_failure()
    return pending == 0


async def _alice_client(server: FastAPI) -> TeamClient:
    """A direct API client, for what no machine does on its own."""
    client = TeamClient(SERVER, None, transport=httpx.ASGITransport(app=server))
    login = await client.login(
        LoginRequest(username="alice", password=SecretStr(PASSWORD), device_name="test")
    )
    await client.aclose()
    return TeamClient(SERVER, login.token, transport=httpx.ASGITransport(app=server))


async def test_two_machines_share_a_document(
    server: FastAPI, machines: Callable[[str], Machine], tmp_path: Path
) -> None:
    a, b = machines("a"), machines("b")
    assert (await a.login("alice")).state == "online"
    await _ingest(a.client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    await until(lambda: _uploaded(a))

    doc_id = (await a.client.get("/v1/documents")).json()[0]["meta"]["id"]
    on_server = (await a.team.client.check_documents([doc_id]))[0]
    assert on_server.has_file
    assert on_server.fact_set_version == 1
    assert on_server.chunker_version == 1
    assert on_server.chunk_count > 0
    assert on_server.vector_models == [FakeEmbeddings().model_id]
    assert on_server.uploaded_by == "Alice"

    status_b = await b.login("bob")
    assert status_b.user is not None
    assert status_b.user.username == "bob"
    sync = TeamSyncResult.model_validate((await b.client.post("/v1/team/sync/ABC")).json())
    assert (sync.state, sync.imported, sync.updated, sync.message) == ("online", 1, 0, None)

    listed = (await b.client.get("/v1/documents")).json()
    assert len(listed) == 1
    item = listed[0]
    assert (item["origin"], item["contributed_by"], item["has_original"]) == (
        "team",
        "Alice",
        False,
    )
    a_item = (await a.client.get("/v1/documents")).json()[0]
    assert item["fact_count"] == a_item["fact_count"] > 0
    assert item["index"]["chunks"] == a_item["index"]["chunks"] > 0
    assert item["index"]["vectors"] == item["index"]["chunks"]  # same embedding model
    financials_a = (await a.client.get("/v1/financials/ABC")).json()
    financials_b = (await b.client.get("/v1/financials/ABC")).json()
    assert financials_b == financials_a

    # the original comes on demand, checked against its hash
    fetched = (await b.client.post(f"/v1/team/documents/{doc_id}/fetch")).json()
    assert fetched["has_original"] is True
    original_a = a.runtime.documents().original(doc_id)
    original_b = b.runtime.documents().original(doc_id)
    assert original_a is not None
    assert original_b is not None
    assert original_b.read_bytes() == original_a.read_bytes()

    again = TeamSyncResult.model_validate((await b.client.post("/v1/team/sync/ABC")).json())
    assert again.skipped
    forced = TeamSyncResult.model_validate(
        (await b.client.post("/v1/team/sync/ABC", params={"force": "true"})).json()
    )
    assert (forced.imported, forced.updated, forced.skipped) == (0, 0, False)
    # nothing of B's own to share: what it copied is never sent back
    backfill = TeamQueued.model_validate((await b.client.post("/v1/team/outbox/backfill")).json())
    assert backfill.queued == 0

    # a newer extractor's fact set on the server replaces B's copy
    alice = await _alice_client(server)
    try:
        facts = b.runtime.database().document_facts(doc_id)
        changed = [facts[0].model_copy(update={"original_text": "đã sửa ở v2"}), *facts[1:]]
        stored = await alice.put_fact_set(doc_id, 2, FactSetUpload(facts=changed))
        assert stored.created
    finally:
        await alice.aclose()
    newer = TeamSyncResult.model_validate(
        (await b.client.post("/v1/team/sync/ABC", params={"force": "true"})).json()
    )
    assert newer.updated == 1
    meta_b = b.runtime.database().get_document(doc_id)
    assert meta_b is not None
    assert meta_b.extractor_version == 2
    labels = {f.id: f for f in b.runtime.database().document_facts(doc_id)}
    assert labels[facts[0].id].original_text == "đã sửa ở v2"
    assert b.runtime.chunks().chunk_count(doc_id) == item["index"]["chunks"]  # index kept

    # A read the file itself: only an extractor its app knows may replace those numbers
    assert EXTRACTOR_VERSION < 2
    own = TeamSyncResult.model_validate(
        (await a.client.post("/v1/team/sync/ABC", params={"force": "true"})).json()
    )
    assert own.updated == 0
    meta_a = a.runtime.database().get_document(doc_id)
    assert meta_a is not None
    assert meta_a.extractor_version == EXTRACTOR_VERSION
    assert all(
        f.original_text != "đã sửa ở v2" for f in a.runtime.database().document_facts(doc_id)
    )


async def test_reader_uploads_are_refused_and_kept(
    machines: Callable[[str], Machine], tmp_path: Path
) -> None:
    c = machines("c")
    await c.login("rita")
    await _ingest(c.client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=True))
    await until(lambda: _failed(c))
    status = await c.status()
    assert (status.outbox_pending, status.outbox_failed) == (0, 1)
    assert status.last_error
    assert "quyền" in status.last_error
    retried = TeamQueued.model_validate((await c.client.post("/v1/team/outbox/retry")).json())
    assert retried.queued == 1


async def _failed(machine: Machine) -> bool:
    return machine.team.store.counts()[1] == 1


def _pdf_document(tmp_path: Path, ticker: str = "XYZ") -> tuple[Path, DocumentMeta]:
    pdf_path = tmp_path / f"{ticker}.pdf"
    with pymupdf.open() as pdf:  # type: ignore[no-untyped-call]
        pdf.new_page().insert_text((72, 72), "Tong cong tai san")
        pdf.new_page()
        pdf.save(pdf_path)
    data = pdf_path.read_bytes()
    meta = DocumentMeta(
        id=hashlib.sha256(data).hexdigest(),
        file_name=f"{ticker}_BCTC_2025.pdf",
        mime_type="application/pdf",
        size_bytes=len(data),
        page_count=2,
        doc_type=DocumentType.BCTC_ANNUAL,
        ticker=ticker,
        period="2025FY",
        ingest_status=IngestStatus.DONE,
        uploaded_at=dt.datetime(2026, 12, 19, tzinfo=dt.UTC),
    )
    return pdf_path, meta


async def test_team_pdf_page_downloads_original_and_ocr(
    server: FastAPI, machines: Callable[[str], Machine], tmp_path: Path
) -> None:
    pdf_path, meta = _pdf_document(tmp_path)
    doc_id = meta.id
    page: dict[str, Any] = PageText.from_json(
        {
            "page_number": 1,
            "width": 595.0,
            "height": 842.0,
            "source": "ocr",
            "quality": "scanned",
            "engine": "rapidocr-test",
            "boxes": [[72, 60, 200, 74, "Tổng cộng tài sản", 0.98]],
        }
    ).to_json()
    alice = await _alice_client(server)
    try:
        await alice.put_document(meta)
        await alice.put_file(doc_id, pdf_path)
        await alice.put_chunks(
            doc_id,
            ChunkSetUpload(
                chunker_version=1, chunks=[TeamChunk(seq=0, page=1, text="Tổng cộng tài sản")]
            ),
        )
        await alice.put_pages(
            doc_id, PageSetUpload(pages=[OcrPage(page=1, engine="rapidocr-test", data=page)])
        )
    finally:
        await alice.aclose()

    b = machines("b")
    await b.login("bob")
    sync = TeamSyncResult.model_validate((await b.client.post("/v1/team/sync/XYZ")).json())
    assert sync.imported == 1
    assert b.runtime.documents().original(doc_id) is None
    response = await b.client.get(f"/v1/documents/{doc_id}/pages/1", params={"dpi": 72})
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"\x89PNG")
    assert b.runtime.documents().original(doc_id) is not None
    cached = b.runtime.documents().ocr_cache.entries(doc_id)
    assert [(p.page_number, p.engine) for p in cached] == [(1, "rapidocr-test")]

    # signed out, the page of a team document without its original says how to get it
    await b.client.post("/v1/team/logout")
    b.runtime.documents().remove(doc_id)
    missing = await b.client.get(f"/v1/documents/{doc_id}/pages/1")
    assert missing.status_code == 404
    assert missing.json()["code"] == "DATA_MISSING"


async def test_market_data_reaches_a_member_without_a_key(
    machines: Callable[[str], Machine],
) -> None:
    from tests.test_team_market import NoKeyProvider

    a, b = machines("a"), machines("b")
    await a.login("alice")
    final = last_final_session(dt.datetime.now(dt.UTC))
    window = {"start": (final - dt.timedelta(days=30)).isoformat(), "end": final.isoformat()}
    prices_a = (await a.client.get("/v1/market/ABC/prices", params=window)).json()
    foreign_a = (await a.client.get("/v1/market/ABC/foreign", params=window)).json()
    profile_a = (await a.client.get("/v1/market/ABC/profile")).json()
    assert prices_a
    assert foreign_a
    await until(lambda: _uploaded(a))

    provider_b = NoKeyProvider()
    b.runtime.market_provider = provider_b
    await b.login("bob")
    status = MarketStatus.model_validate((await b.client.get("/v1/market/status")).json())
    assert (status.configured, status.team) == (False, True)
    assert (await b.client.get("/v1/market/ABC/prices", params=window)).json() == prices_a
    assert (await b.client.get("/v1/market/ABC/foreign", params=window)).json() == foreign_a
    assert (await b.client.get("/v1/market/ABC/profile")).json() == profile_a
    assert provider_b.calls == []

    # a second upload of the same sessions is recognised as such
    again = await a.team.client.put_market_eod(
        "ABC", b.runtime.database().prices("ABC", final - dt.timedelta(days=30), final)
    )
    assert (again.accepted, again.unchanged, again.conflicts) == (0, len(prices_a), 0)


async def test_a_shared_report_opens_with_its_sources(
    machines: Callable[[str], Machine], tmp_path: Path
) -> None:
    from tests.test_team_reports import make_report

    report_id = "rpt_0123456789abcdef"
    share = f"/v1/team/reports/{report_id}/share"
    a, b = machines("a"), machines("b")
    await a.login("alice")
    # a PDF ingested on A (its row and its original), and a report citing page 1 of it
    pdf_path, meta = _pdf_document(tmp_path)
    store = a.runtime.documents()
    store.root.mkdir(parents=True, exist_ok=True)
    shutil.copy(pdf_path, store.root / f"{meta.id}.pdf")
    a.runtime.database().save_document_facts(meta, [])
    a.runtime.database().save_report(make_report(report_id, meta.id, ticker="XYZ"))

    queued = ReportShareStatus.model_validate((await a.client.post(share)).json())
    assert queued.state == "queued"
    await until(lambda: _uploaded(a))
    shared = ReportShareStatus.model_validate((await a.client.get(share)).json())
    assert shared.state == "shared"
    assert shared.shared_at is not None
    assert (await a.team.client.check_documents([meta.id]))[0].has_file  # its source went first

    await b.login("bob")
    listing = TeamReportListing.model_validate(
        (await b.client.get("/v1/team/reports", params={"ticker": "XYZ"})).json()
    )
    assert listing.state == "online"
    assert [(r.id, r.author.username, r.author.display_name) for r in listing.reports] == [
        (report_id, "alice", "Alice")
    ]
    opened = await b.client.get(f"/v1/team/reports/{report_id}")
    assert opened.status_code == 200, opened.text
    report = Report.model_validate(opened.json())
    assert report.author is not None
    assert report.author.username == "alice"
    assert report.question == "Sức khoẻ tài chính?"
    # the cited document came along, and its page opens (the original downloads on demand)
    assert b.runtime.database().document_origins()[meta.id] == (DocumentOrigin.TEAM, "Alice")
    page = await b.client.get(f"/v1/documents/{meta.id}/pages/1", params={"dpi": 72})
    assert page.status_code == 200, page.text
    assert page.content.startswith(b"\x89PNG")
    assert (await b.client.get("/v1/reports")).json() == []  # not one of B's own

    # B may neither share nor withdraw Alice's report
    assert (await b.client.post(share)).status_code == 409
    refused = await b.client.delete(share)
    assert refused.status_code == 403

    # Alice withdraws it: gone for B, copy included; then she shares it again
    withdrawn = ReportShareStatus.model_validate((await a.client.delete(share)).json())
    assert withdrawn.state == "not_shared"
    assert (await b.client.get("/v1/team/reports")).json()["reports"] == []
    assert b.runtime.database().get_report(report_id) is None  # the listing dropped B's copy
    assert (await b.client.get(f"/v1/team/reports/{report_id}")).status_code == 404
    await a.client.post(share)
    await until(lambda: _uploaded(a))
    again = (await b.client.get("/v1/team/reports")).json()["reports"]
    assert [r["id"] for r in again] == [report_id]


async def test_a_reader_cannot_share_reports(machines: Callable[[str], Machine]) -> None:
    from tests.test_team_reports import make_report

    c = machines("c")
    await c.login("rita")
    c.runtime.database().save_report(make_report())
    refused = await c.client.post("/v1/team/reports/rpt_0123456789abcdef/share")
    assert refused.status_code == 403


async def test_the_agent_searches_every_members_documents(
    machines: Callable[[str], Machine], tmp_path: Path
) -> None:
    a, b = machines("a"), machines("b")
    await a.login("alice")
    await _ingest(a.client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    await until(lambda: _uploaded(a))
    doc_id = (await a.client.get("/v1/documents")).json()[0]["meta"]["id"]

    await b.login("bob")
    assert b.team.features is not None
    assert b.team.features.search
    assert b.team.features.vector_models == [FakeEmbeddings().model_id]
    assert b.runtime.database().document_origins() == {}  # B never opened ABC

    search = next(t for t in enabled_tools(b.runtime) if t.name == "search_documents")
    ctx = ToolContext(runtime=b.runtime, registry=CitationRegistry(), ticker="HPG")
    output = await run_tool(search, ctx, {"query": "tài sản ngắn hạn", "scope": "team"})
    data = json.loads(output.content)
    assert not output.is_error, data
    assert data["scope"] == "team"
    assert data["results"]
    assert {r["ticker"] for r in data["results"]} == {"ABC"}  # not narrowed to the session's HPG
    assert {r["shared_by"] for r in data["results"]} == {"Alice"}
    assert {getattr(s, "document_id", None) for s in output.sources} == {doc_id}
    # same embedding model on both machines: the vector half ran too
    direct = await search_team(b.team, "tài sản ngắn hạn")
    assert direct.vector_model == FakeEmbeddings().model_id
    assert any(SearchMatch.VECTOR in h.matched_by for h in direct.hits)
    # the cited document is now on B, so its citations open
    assert b.runtime.database().document_origins()[doc_id] == (DocumentOrigin.TEAM, "Alice")

    # reports: found by their words on the server
    listing = TeamReportListing.model_validate(
        (await b.client.get("/v1/team/reports", params={"q": "không có từ này"})).json()
    )
    assert (listing.state, listing.reports) == ("online", [])
