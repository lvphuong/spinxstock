"""Team server client (ADR 0011) without a real server.

The first test is the invariant the user asked for: without a sign-in the app works as before and
never calls the server. The rest use a fake server (httpx.MockTransport): sign-in and sign-out,
a server that is down, a token the server no longer accepts.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from spinx_backend.agent.citations import CitationRegistry
from spinx_backend.agent.tools import (
    TOOLS,
    TeamSearchInput,
    ToolContext,
    ToolOutput,
    enabled_tools,
    run_tool,
)
from spinx_backend.runtime import Runtime
from spinx_backend.team.client import (
    CircuitBreaker,
    TeamUnavailableError,
    normalize_server_url,
)
from spinx_backend.team.service import TeamService
from spinx_backend.team.store import OutboxKind
from spinx_backend.team.uploads import backoff, process_due
from spinx_contracts.team import (
    TEAM_PROTOCOL,
    TeamChunk,
    TeamLoginResult,
    TeamStatus,
    TeamSyncResult,
    chunk_set_digest,
)
from tests.fakes import FakeEmbeddings, ScriptedLLM, text_turn
from tests.test_api import parse_sse
from tests.test_api_data import FakeProvider, _ingest
from tests.test_doc_excel import _workbook

SERVER = "http://localhost:8740"
TOKEN = "spx_" + "t" * 43
PASSWORD = "mật khẩu đúng của Alice"
Handler = Callable[[httpx.Request], httpx.Response]


def _meta(protocol: int = TEAM_PROTOCOL, min_client: str = "0.1.0") -> dict[str, Any]:
    return {
        "name": "Nhóm thử",
        "server_version": "0.1.0",
        "protocol": protocol,
        "min_client_version": min_client,
        "features": {"share_market_data": True},
        "limits": {"max_file_mb": 300, "max_body_mb": 5, "max_bulk_mb": 64},
    }


USER = {"id": "u1", "username": "alice", "display_name": "Alice", "role": "member"}


class FakeServer:
    """Records every request; answers like the team server for the few routes used here."""

    def __init__(self, *, protocol: int = TEAM_PROTOCOL) -> None:
        self.requests: list[httpx.Request] = []
        self.protocol = protocol

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/api/v1/meta":
            return httpx.Response(200, json=_meta(self.protocol))
        if path == "/api/v1/auth/login":
            body = httpx.Response(200, content=request.content).json()
            if body["password"] != PASSWORD:
                return httpx.Response(
                    401,
                    json={"code": "AUTH_INVALID", "message": "Sai tên đăng nhập hoặc mật khẩu."},
                )
            expires = (dt.datetime.now(dt.UTC) + dt.timedelta(days=90)).isoformat()
            return httpx.Response(200, json={"token": TOKEN, "expires_at": expires, "user": USER})
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"code": "AUTH_INVALID", "message": "Hết phiên."})
        if path == "/api/v1/auth/logout":
            return httpx.Response(204)
        if path == "/api/v1/me":
            expires = (dt.datetime.now(dt.UTC) + dt.timedelta(days=90)).isoformat()
            return httpx.Response(
                200, json={"user": USER, "device_name": "Máy A", "expires_at": expires}
            )
        if path.startswith("/api/v1/tickers/"):
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"code": "NOT_FOUND", "message": "Không có."})


class Unreachable:
    """A server that never answers (connection refused)."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        raise httpx.ConnectError("connection refused", request=request)


def _signed_in(runtime: Runtime, handler: Handler) -> TeamService:
    """Put the runtime in the state a sign-in leaves, without the sign-in."""
    runtime.team_transport = httpx.MockTransport(handler)
    runtime.secrets = type(runtime.secrets)(team_server_token=SecretStr(TOKEN))
    runtime.settings = runtime.settings.model_copy(
        update={
            "team": runtime.settings.team.model_copy(update={"enabled": True, "server_url": SERVER})
        }
    )
    team = runtime.team()
    assert team is not None
    return team


# ---------------------------------------------------------------------- the invariant


async def test_without_sign_in_nothing_touches_the_team_server(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"team server called while signed out: {request.url}")

    runtime.team_transport = httpx.MockTransport(forbidden)
    runtime.market_provider = FakeProvider()
    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    assert runtime.team() is None

    documents = (await client.get("/v1/documents")).json()
    assert [(d["origin"], d["contributed_by"], d["has_original"]) for d in documents] == [
        ("local", None, True)
    ]
    doc_id = documents[0]["meta"]["id"]
    detail = (await client.get(f"/v1/documents/{doc_id}")).json()
    assert (detail["origin"], detail["has_original"]) == ("local", True)
    assert (await client.get("/v1/financials/ABC")).status_code == 200
    # market data: cache, then the provider, as before (no team layer in between)
    market = (await client.get("/v1/market/status")).json()
    assert (market["configured"], market["team"]) == (True, False)
    for path in ("/v1/market/ABC/prices", "/v1/market/ABC/foreign", "/v1/market/ABC/profile"):
        assert (await client.get(path)).status_code == 200, path
    assert {call[0] for call in runtime.market_provider.calls} == {"prices", "foreign"}
    assert (await client.get("/v1/watchlist")).status_code == 200

    status = TeamStatus.model_validate((await client.get("/v1/team/status")).json())
    assert status.state == "off"
    assert status.user is None
    sync = TeamSyncResult.model_validate((await client.post("/v1/team/sync/ABC")).json())
    assert (sync.state, sync.imported) == ("off", 0)
    for path in ("/v1/team/outbox/backfill", "/v1/team/outbox/retry"):
        assert (await client.post(path)).status_code == 409
    assert (await client.post(f"/v1/team/documents/{doc_id}/fetch")).status_code == 409

    # an analysis runs exactly as before: no sync step
    runtime.llm_providers["anthropic"] = ScriptedLLM(
        [text_turn(lambda _r: "## 1. Dữ liệu thực tế\n-\n\n## 2. Phân tích\n-\n\n## 3. Rủi ro\n-")]
    )
    response = await client.post(
        "/v1/runs", json={"kind": "analysis", "ticker": "ABC", "question": "ABC?"}
    )
    events = parse_sse((await client.get(f"/v1/runs/{response.json()['task_id']}/events")).text)
    kinds = [e["data"]["payload"].get("step_kind") for e in events if e["event"] == "step.started"]
    assert "sync" not in kinds

    # its report is listed as before; team reports and sharing are not there
    reports = (await client.get("/v1/reports")).json()
    assert len(reports) == 1
    report_id = reports[0]["id"]
    listing = (await client.get("/v1/team/reports")).json()
    assert (listing["state"], listing["reports"]) == ("off", [])
    assert (await client.get(f"/v1/team/reports/{report_id}")).status_code == 409
    for method in ("GET", "POST", "DELETE"):
        share = await client.request(method, f"/v1/team/reports/{report_id}/share")
        assert share.status_code == 409, method
    assert (await client.delete(f"/v1/reports/{report_id}")).status_code == 204

    db = runtime.database()
    assert db.query("SELECT COUNT(*) AS n FROM team_outbox")[0]["n"] == 0
    assert db.query("SELECT COUNT(*) AS n FROM team_sync_state")[0]["n"] == 0
    assert db.query("SELECT COUNT(*) AS n FROM team_report_shares")[0]["n"] == 0
    assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("team-")]


# ---------------------------------------------------------------------- sign-in and sign-out


async def test_sign_in_and_out(client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path) -> None:
    server = FakeServer()
    runtime.team_transport = httpx.MockTransport(server)
    runtime.config_path = tmp_path / "config" / "settings.toml"

    response = await client.post(
        "/v1/team/login",
        json={"server_url": SERVER + "/", "username": "alice", "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    result = TeamLoginResult.model_validate(response.json())
    assert result.token == TOKEN
    assert result.status.state == "online"
    assert result.status.user is not None
    assert result.status.user.username == "alice"
    assert (result.status.server_url, result.status.server_name) == (SERVER, "Nhóm thử")
    # the password went to the server once, and nowhere else
    login = next(r for r in server.requests if r.url.path == "/api/v1/auth/login")
    assert PASSWORD.encode() in login.content
    saved = tomllib.loads(runtime.config_path.read_text(encoding="utf-8"))
    assert saved["team"] == {"enabled": True, "server_url": SERVER}
    assert PASSWORD not in runtime.config_path.read_text(encoding="utf-8")
    assert TOKEN not in runtime.config_path.read_text(encoding="utf-8")
    assert runtime.secrets.team_server_token is not None
    team = runtime.team()
    assert team is not None
    assert team._worker is not None  # the upload worker runs while signed in

    status = TeamStatus.model_validate((await client.get("/v1/team/status")).json())
    assert status.state == "online"

    out = TeamStatus.model_validate((await client.post("/v1/team/logout")).json())
    assert out.state == "off"
    assert out.server_url == SERVER  # kept, to fill in the next sign-in
    assert server.requests[-1].url.path == "/api/v1/auth/logout"
    assert server.requests[-1].headers["Authorization"] == f"Bearer {TOKEN}"
    assert runtime.team() is None
    assert runtime.secrets.team_server_token is None
    saved = tomllib.loads(runtime.config_path.read_text(encoding="utf-8"))
    assert saved["team"] == {"server_url": SERVER}  # enabled is back to its default (false)
    assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("team-")]


async def test_sign_in_failures(client: httpx.AsyncClient, runtime: Runtime) -> None:
    server = FakeServer()
    runtime.team_transport = httpx.MockTransport(server)

    def login(**body: Any) -> Any:
        payload = {"server_url": SERVER, "username": "alice", "password": PASSWORD} | body
        return client.post("/v1/team/login", json=payload)

    wrong = await login(password="sai mật khẩu")
    assert wrong.status_code == 401
    assert wrong.json()["message"] == "Sai tên đăng nhập hoặc mật khẩu."
    assert runtime.team() is None

    plain_http = await login(server_url="http://team.example.com")
    assert plain_http.status_code == 422
    assert "https" in plain_http.json()["message"]

    secret = "x" * 2000  # over the length limit: refused, and never echoed back
    too_long = await login(password=secret)
    assert too_long.status_code == 422
    assert secret not in too_long.text

    incompatible = FakeServer(protocol=TEAM_PROTOCOL + 1)
    runtime.team_transport = httpx.MockTransport(incompatible)
    refused = await login()
    assert refused.status_code == 409
    assert refused.json()["code"] == "PROTOCOL_MISMATCH"
    assert [r.url.path for r in incompatible.requests] == ["/api/v1/meta"]  # no password sent

    runtime.team_transport = httpx.MockTransport(Unreachable())
    down = await login()
    assert down.status_code == 503
    assert down.json()["retryable"] is True
    assert runtime.team() is None


# ---------------------------------------------------------------------- signed in, server trouble


async def test_server_down_falls_back_to_local(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    down = Unreachable()
    team = _signed_in(runtime, down)
    runtime.market_provider = FakeProvider()

    first = TeamSyncResult.model_validate((await client.post("/v1/team/sync/ABC")).json())
    assert first.state == "offline"
    assert first.message
    status = TeamStatus.model_validate((await client.get("/v1/team/status")).json())
    assert status.state == "offline"
    calls = down.calls
    assert calls == 2  # then the breaker is open: no further connection attempts for a while

    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    assert team.store.counts() == (1, 0)  # queued for later
    assert await process_due(team) == 0
    assert team.store.counts() == (1, 0)
    row = runtime.database().query("SELECT attempts, last_error FROM team_outbox")[0]
    assert row["attempts"] == 1
    assert row["last_error"]
    assert team.store.due() == []  # backed off

    again = TeamSyncResult.model_validate(
        (await client.post("/v1/team/sync/ABC", params={"force": "true"})).json()
    )
    assert again.state == "offline"
    assert down.calls == calls

    # the analysis still runs on local data, with a sync step that says what happened
    runtime.llm_providers["anthropic"] = ScriptedLLM(
        [text_turn(lambda _r: "## 1. Dữ liệu thực tế\n-\n\n## 2. Phân tích\n-\n\n## 3. Rủi ro\n-")]
    )
    response = await client.post(
        "/v1/runs", json={"kind": "analysis", "ticker": "ABC", "question": "ABC?"}
    )
    events = parse_sse((await client.get(f"/v1/runs/{response.json()['task_id']}/events")).text)
    assert events[-1]["event"] == "run.completed", events[-1]
    started = [e["data"]["payload"] for e in events if e["event"] == "step.started"]
    assert started[0]["step_kind"] == "sync"
    sync_id = started[0]["step_id"]
    done = next(
        e["data"]["payload"]
        for e in events
        if e["event"] == "step.completed" and e["data"]["payload"]["step_id"] == sync_id
    )
    assert done["outcome"] == "error"
    assert down.calls == calls


async def test_refused_token_stops_calls(client: httpx.AsyncClient, runtime: Runtime) -> None:
    server = FakeServer()
    team = _signed_in(runtime, server)
    team.client._http.headers["Authorization"] = "Bearer spx_revoked"
    status = TeamStatus.model_validate((await client.get("/v1/team/status")).json())
    assert status.state == "expired"
    count = len(server.requests)
    team.store.enqueue(OutboxKind.DOCUMENT, ["c" * 64])
    assert await process_due(team) == 0
    sync = TeamSyncResult.model_validate((await client.post("/v1/team/sync/ABC")).json())
    assert sync.state == "expired"
    assert len(server.requests) == count  # nothing more is sent until the user signs in again
    assert team.store.counts() == (1, 0)


async def test_upload_switch_keeps_items_queued(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = FakeServer()
    team = _signed_in(runtime, server)
    off = await client.put("/v1/team/preferences", json={"upload_documents": False})
    assert TeamStatus.model_validate(off.json()).upload_documents is False
    team.store.enqueue(OutboxKind.DOCUMENT, ["d" * 64])
    count = len(server.requests)
    assert await process_due(team) == 0
    assert len(server.requests) == count
    assert team.store.counts() == (1, 0)


# ---------------------------------------------------------------------- pieces


def test_server_url_rules() -> None:
    assert normalize_server_url(" https://Team.Example.com/ ") == "https://team.example.com"
    assert normalize_server_url("https://team.example.com:8443/spinx") == (
        "https://team.example.com:8443/spinx"
    )
    assert normalize_server_url("http://127.0.0.1:8740") == "http://127.0.0.1:8740"
    assert normalize_server_url("http://[::1]:8740") == "http://[::1]:8740"
    for bad in (
        "team.example.com",
        "ftp://team.example.com",
        "http://team.example.com",
        "https://user:pw@team.example.com",
        "https://team.example.com/?x=1",
        "https://",
        "https://team.example.com:99999",
    ):
        with pytest.raises(ValueError):
            normalize_server_url(bad)


def test_circuit_breaker() -> None:
    now = [0.0]
    breaker = CircuitBreaker(failures=2, open_s=60, clock=lambda: now[0])
    breaker.check()
    breaker.failure()
    breaker.check()  # one failure is not enough
    breaker.failure()
    with pytest.raises(TeamUnavailableError):
        breaker.check()
    now[0] = 61
    breaker.check()  # half-open: one more try
    breaker.failure()
    with pytest.raises(TeamUnavailableError):
        breaker.check()
    now[0] = 200
    breaker.success()
    breaker.failure()
    breaker.check()


def test_backoff_is_capped() -> None:
    assert backoff(0) == dt.timedelta(seconds=30)
    assert backoff(3) == dt.timedelta(seconds=240)
    assert backoff(20) == dt.timedelta(hours=1)


def test_chunk_set_digest_depends_on_content_not_order() -> None:
    a = TeamChunk(seq=0, page=1, heading="I.", text="Doanh thu")
    b = TeamChunk(seq=1, page=2, text="Lợi nhuận")
    assert chunk_set_digest([a, b]) == chunk_set_digest([b, a])
    assert chunk_set_digest([a, b]) != chunk_set_digest([a, b.model_copy(update={"page": 3})])
    assert chunk_set_digest([a]) != chunk_set_digest([a.model_copy(update={"heading": None})])


# ---------------------------------------------------------------------- the agent's search


def test_signed_out_agent_tools_are_the_standalone_ones(runtime: Runtime) -> None:
    assert runtime.team() is None
    tools = enabled_tools(runtime)
    assert [t.spec() for t in tools] == [t.spec() for t in TOOLS]
    search = next(t for t in tools if t.name == "search_documents")
    assert "scope" not in search.spec().input_schema["properties"]


class SearchingServer(FakeServer):
    """Also answers the search: one hit, in a document this machine does not have."""

    def __init__(self, vector_models: list[str]) -> None:
        super().__init__()
        self.vector_models = vector_models
        self.searches: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/meta":
            self.requests.append(request)
            meta = _meta()
            meta["features"] |= {"search": True, "vector_models": self.vector_models}
            return httpx.Response(200, json=meta)
        if path == "/api/v1/search":
            self.requests.append(request)
            self.searches.append(json.loads(request.content))
            hit = {
                "document_id": "f" * 64,
                "file_name": "XYZ_2025.pdf",
                "ticker": "XYZ",
                "doc_type": "bctc_annual",
                "period": "2025FY",
                "seq": 3,
                "page": 12,
                "printed_page": "10",
                "heading": "Thuyết minh 15",
                "text": "Nợ vay ngắn hạn tăng 20%.",
                "score": 0.03,
                "matched_by": ["keyword"],
                "uploaded_by": "Bob",
            }
            return httpx.Response(200, json={"hits": [hit], "notes": []})
        if path == "/api/v1/documents/check":
            self.requests.append(request)
            return httpx.Response(200, json={"documents": []})
        return super().__call__(request)


async def _team_search(runtime: Runtime, **arguments: Any) -> tuple[ToolOutput, dict[str, Any]]:
    search = next(t for t in enabled_tools(runtime) if t.name == "search_documents")
    assert search.input_model is TeamSearchInput
    ctx = ToolContext(runtime=runtime, registry=CitationRegistry(), ticker="ABC")
    output = await run_tool(search, ctx, arguments)
    assert not output.is_error, output.content
    return output, json.loads(output.content)


async def test_agent_searches_the_team_documents(runtime: Runtime) -> None:
    own_model = FakeEmbeddings().model_id
    server = SearchingServer(vector_models=[own_model])
    team = _signed_in(runtime, server)
    await team.refresh(max_age_s=0)
    assert team.features is not None

    output, data = await _team_search(runtime, query="nợ vay", scope="team")
    assert data["scope"] == "team"
    assert [(r["file"], r["page"], r["shared_by"]) for r in data["results"]] == [
        ("XYZ_2025.pdf", "10", "Bob")
    ]
    assert data["results"][0]["cite"] == "[^c1]"
    assert [getattr(s, "document_id", None) for s in output.sources] == ["f" * 64]
    # the session's ticker does not narrow a team search; the app's model matches the server's
    sent = server.searches[-1]
    assert (sent["tickers"], sent["model_id"]) == ([], own_model)
    assert sent["query_vector"]
    # the hit's document was looked up to be copied here
    assert any(r.url.path == "/api/v1/documents/check" for r in server.requests)

    await _team_search(runtime, query="nợ vay", scope="team", ticker="XYZ")
    assert server.searches[-1]["tickers"] == ["XYZ"]
    # the server has no vectors of this app's model: no vector is sent
    server.vector_models = ["api:voyage/voyage-4@1024"]
    await team.refresh(max_age_s=0)
    await _team_search(runtime, query="nợ vay", scope="team")
    assert (server.searches[-1]["model_id"], server.searches[-1]["query_vector"]) == (None, None)
    # scope local (the default) never asks the server
    before = len(server.searches)
    _, local = await _team_search(runtime, query="nợ vay")
    assert "scope" not in local
    assert len(server.searches) == before


async def test_agent_team_search_falls_back_to_local(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    _signed_in(runtime, Unreachable())
    _, data = await _team_search(runtime, query="tài sản ngắn hạn", scope="team")
    assert "scope" not in data  # what came back is this machine's search
    assert data["notes"][0].startswith("Máy chủ nhóm không trả lời")
    assert data["results"]
