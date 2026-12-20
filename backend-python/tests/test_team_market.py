"""Market data through the team server (S4), against a fake server (httpx.MockTransport).

Signed in, the server sits between the local cache and the provider: what the cache lacks is
asked from the server first, the provider is called for what is still missing, and what the
provider returned is queued for upload. Without a sign-in nothing changes (``test_team.py``).
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

import httpx

from spinx_backend.providers.market.base import MarketDataNotConfiguredError
from spinx_backend.runtime import Runtime
from spinx_backend.team.market import source_provider
from spinx_backend.team.store import OutboxKind
from spinx_backend.team.uploads import process_due
from spinx_contracts.common import ApiSource, Exchange
from spinx_contracts.market import (
    CompanyProfile,
    ForeignTradingDay,
    MarketStatus,
    PriceBarEOD,
    last_final_session,
)
from spinx_contracts.team import TeamStatus
from tests.test_api_data import FakeProvider
from tests.test_team import TOKEN, USER, FakeServer, Unreachable, _meta, _signed_in

FINAL = last_final_session(dt.datetime.now(dt.UTC))
START = FINAL - dt.timedelta(days=30)
WINDOW = {"start": START.isoformat(), "end": FINAL.isoformat()}


def weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    days, day = [], start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += dt.timedelta(days=1)
    return days


def source(provider: str = "fake") -> ApiSource:
    return ApiSource(provider=provider, dataset="ohlc", fetched_at=dt.datetime.now(dt.UTC))


def shared_bar(day: dt.date, provider: str = "fake", close: int = 50_000) -> PriceBarEOD:
    return PriceBarEOD(
        ticker="ABC",
        date=day,
        open=Decimal(close),
        high=Decimal(close),
        low=Decimal(close),
        close=Decimal(close),
        volume=500,
        adjusted=None,
        sources=[source(provider)],
    )


def shared_day(day: dt.date) -> ForeignTradingDay:
    return ForeignTradingDay(
        ticker="ABC",
        date=day,
        buy_volume=7,
        sell_volume=2,
        buy_value=None,
        sell_value=None,
        net_volume=5,
        net_value=None,
        sources=[source()],
    )


class NoKeyProvider(FakeProvider):
    """A member without a DNSE key."""

    configured = False

    async def get_company_profile(self, ticker: str) -> CompanyProfile:
        raise MarketDataNotConfiguredError("Chưa có API key DNSE.")

    async def get_price_history(self, ticker: str, start: dt.date, end: dt.date) -> Any:
        self.calls.append(("prices", start, end))
        raise MarketDataNotConfiguredError("Chưa có API key DNSE.")

    async def get_foreign_trading(self, ticker: str, start: dt.date, end: dt.date) -> Any:
        self.calls.append(("foreign", start, end))
        raise MarketDataNotConfiguredError("Chưa có API key DNSE.")


class MarketServer(FakeServer):
    """The fake team server, with the market routes kept in memory."""

    def __init__(self, *, shared: bool = True, role: str = "member") -> None:
        super().__init__()
        self.shared = shared
        self.role = role
        self.bars: dict[tuple[str, str, dt.date], dict[str, Any]] = {}
        self.days: dict[tuple[str, str, dt.date], dict[str, Any]] = {}
        self.profile: dict[str, Any] | None = None
        self.uploads: list[str] = []

    def market_reads(self) -> list[str]:
        return [
            r.url.path
            for r in self.requests
            if r.method == "GET" and r.url.path.startswith("/api/v1/market/")
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/meta":
            self.requests.append(request)
            meta = _meta()
            meta["features"]["share_market_data"] = self.shared
            return httpx.Response(200, json=meta)
        if path == "/api/v1/me" and request.headers.get("Authorization") == f"Bearer {TOKEN}":
            self.requests.append(request)
            expires = (dt.datetime.now(dt.UTC) + dt.timedelta(days=90)).isoformat()
            user = {**USER, "role": self.role}
            return httpx.Response(
                200, json={"user": user, "device_name": "A", "expires_at": expires}
            )
        if not path.startswith("/api/v1/market/"):
            return super().__call__(request)
        self.requests.append(request)
        if not self.shared:
            return httpx.Response(403, json={"code": "FORBIDDEN", "message": "Đã tắt chia sẻ."})
        if request.method != "GET" and self.role == "reader":
            return httpx.Response(403, json={"code": "FORBIDDEN", "message": "Chỉ đọc."})
        ticker, dataset = path.split("/")[4:6]
        if dataset == "profile":
            return self._profile(request)
        store = self.bars if dataset == "eod" else self.days
        key = "bars" if dataset == "eod" else "days"
        if request.method == "POST":
            rows = json.loads(request.content)[key]
            self.uploads.append(dataset)
            accepted = 0
            for row in rows:
                slot = (ticker, row["sources"][0]["provider"], dt.date.fromisoformat(row["date"]))
                if slot not in store:
                    store[slot] = row
                    accepted += 1
            result = {"accepted": accepted, "unchanged": len(rows) - accepted}
            return httpx.Response(200, json={**result, "conflicts": 0, "skipped": 0})
        params = request.url.params
        start, end = dt.date.fromisoformat(params["start"]), dt.date.fromisoformat(params["end"])
        found = [
            row
            for (stored, provider, day), row in sorted(store.items(), key=lambda i: i[0][2])
            if stored == ticker and provider == params["provider"] and start <= day <= end
        ]
        return httpx.Response(200, json={key: found})

    def _profile(self, request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            self.uploads.append("profile")
            body = json.loads(request.content)
            if self.profile is None or body["fetched_at"] > self.profile["fetched_at"]:
                self.profile = body
                return httpx.Response(201, json={"created": True})
            return httpx.Response(200, json={"created": False})
        if self.profile is None:
            return httpx.Response(404, json={"code": "NOT_FOUND", "message": "Chưa có."})
        return httpx.Response(200, json=self.profile)

    def seed_bars(self, days: list[dt.date], provider: str = "fake") -> None:
        for day in days:
            self.bars[("ABC", provider, day)] = shared_bar(day, provider).model_dump(mode="json")

    def seed_profile(self, fetched_at: dt.datetime, name: str = "Công ty ABC (nhóm)") -> None:
        profile = CompanyProfile(
            ticker="ABC", name_vi=name, exchange=Exchange.HNX, sources=[source()]
        )
        self.profile = {
            "profile": profile.model_dump(mode="json"),
            "fetched_at": fetched_at.isoformat(),
        }


def _queued(runtime: Runtime) -> list[tuple[str, str]]:
    rows = runtime.database().query("SELECT kind, object_id FROM team_outbox ORDER BY id")
    return [(str(r["kind"]), str(r["object_id"])) for r in rows]


async def _prices(client: httpx.AsyncClient, **params: str) -> list[PriceBarEOD]:
    response = await client.get("/v1/market/ABC/prices", params={**WINDOW, **params})
    assert response.status_code == 200, response.text
    return [PriceBarEOD.model_validate(b) for b in response.json()]


async def test_the_server_answers_before_the_provider(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer()
    server.seed_bars(weekdays(START, FINAL))
    server.seed_bars(weekdays(START, FINAL), provider="other")  # never mixed in
    _signed_in(runtime, server)
    provider = FakeProvider()
    runtime.market_provider = provider

    bars = await _prices(client)
    assert [b.date for b in bars] == weekdays(START, FINAL)
    assert {b.close for b in bars} == {Decimal(50_000)}  # the server's sessions
    assert {source_provider(b.sources) for b in bars} == {"fake"}
    assert provider.calls == []
    assert _queued(runtime) == []  # nothing came from the provider: nothing to share

    # now in the local cache: no second request to the server
    reads = len(server.market_reads())
    assert len(await _prices(client)) == len(bars)
    assert len(server.market_reads()) == reads


async def test_the_provider_fills_the_rest_and_it_is_shared(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer()
    start = FINAL - dt.timedelta(days=90)
    old = weekdays(start, FINAL - dt.timedelta(days=6))  # complete enough, but stale at the end
    server.seed_bars(old)
    team = _signed_in(runtime, server)
    provider = FakeProvider()
    runtime.market_provider = provider

    bars = await _prices(client, start=start.isoformat())
    assert [b.date for b in bars] == weekdays(start, FINAL)
    assert provider.calls == [("prices", old[-1], FINAL)]  # only from where the server stopped
    assert (await client.get("/v1/market/ABC/foreign", params=WINDOW)).status_code == 200
    assert (await client.get("/v1/market/ABC/profile")).status_code == 200
    assert [kind for kind, _ in _queued(runtime)] == ["eod", "foreign", "profile"]
    assert _queued(runtime)[0][1] == f"ABC:{old[-1].isoformat()}:{FINAL.isoformat()}"

    assert await process_due(team) == 3
    assert server.uploads == ["eod", "foreign", "profile"]
    assert team.store.counts() == (0, 0)
    assert {day for *_, day in server.bars} == set(weekdays(start, FINAL))
    assert {day for *_, day in server.days} == set(weekdays(START, FINAL))
    assert server.profile is not None
    assert server.profile["profile"]["name_vi"] == "Công ty ABC"


async def test_without_a_key_the_team_data_is_used(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer()
    server.seed_bars(weekdays(START, FINAL - dt.timedelta(days=10)))  # partial, and stale
    server.seed_profile(dt.datetime.now(dt.UTC) - dt.timedelta(days=30))  # older than the TTL
    _signed_in(runtime, server)
    provider = NoKeyProvider()
    runtime.market_provider = provider

    status = MarketStatus.model_validate((await client.get("/v1/market/status")).json())
    assert (status.configured, status.team) == (False, True)
    assert status.message is not None
    assert "máy chủ nhóm" in status.message

    bars = await _prices(client)
    assert bars
    assert bars[-1].date <= FINAL - dt.timedelta(days=10)  # what there is, without an error
    assert provider.calls == []
    profile = await client.get("/v1/market/ABC/profile")
    assert profile.status_code == 200
    assert profile.json()["name_vi"] == "Công ty ABC (nhóm)"

    # nothing anywhere: the provider's own error, as without a server
    missing = await client.get("/v1/market/XYZ/prices", params=WINDOW)
    assert missing.status_code == 409
    assert _queued(runtime) == []


async def test_a_fresh_team_profile_spares_the_provider(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer()
    server.seed_profile(dt.datetime.now(dt.UTC) - dt.timedelta(days=1))
    _signed_in(runtime, server)
    runtime.market_provider = FakeProvider()
    response = await client.get("/v1/market/ABC/profile")
    assert response.json()["name_vi"] == "Công ty ABC (nhóm)"
    cached = runtime.database().profile("ABC")
    assert cached is not None
    assert cached[1] < dt.datetime.now(dt.UTC) - dt.timedelta(hours=23)  # the server's fetch time
    assert _queued(runtime) == []

    # a refresh with a key of one's own goes to the provider, and is shared
    reads = len(server.market_reads())
    refreshed = await client.get("/v1/market/ABC/profile", params={"refresh": "true"})
    assert refreshed.json()["name_vi"] == "Công ty ABC"
    assert len(server.market_reads()) == reads
    assert _queued(runtime) == [("profile", "ABC")]


async def test_a_server_that_is_down_costs_nothing(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    down = Unreachable()
    team = _signed_in(runtime, down)
    provider = FakeProvider()
    runtime.market_provider = provider
    assert len(await _prices(client)) == len(weekdays(START, FINAL))
    assert (await client.get("/v1/market/ABC/foreign", params=WINDOW)).status_code == 200
    assert (await client.get("/v1/market/ABC/profile")).status_code == 200
    assert down.calls == 2  # then the breaker is open
    assert len(provider.calls) == 3  # prices, foreign (which reads prices) and profile
    assert team.state == "offline"
    assert len(_queued(runtime)) == 3  # kept for when the server is back
    assert await process_due(team) == 0
    assert team.store.counts() == (3, 0)


async def test_a_server_that_switched_market_data_off(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer(shared=False)
    team = _signed_in(runtime, server)
    runtime.market_provider = FakeProvider()
    # the meta says so: the server is not asked and nothing is queued
    await client.get("/v1/team/status")
    assert team.market_shared is False
    status = TeamStatus.model_validate((await client.get("/v1/team/status")).json())
    assert status.market_shared is False
    market = MarketStatus.model_validate((await client.get("/v1/market/status")).json())
    assert market.team is False
    assert len(await _prices(client)) == len(weekdays(START, FINAL))
    assert server.market_reads() == []
    assert _queued(runtime) == []

    # switched off after the app read the meta: the first refusal stops it, the queue goes
    team.market_shared = True
    team.store.enqueue(OutboxKind.EOD, [f"ABC:{START.isoformat()}:{FINAL.isoformat()}"])
    await _prices(client, start=(START - dt.timedelta(days=60)).isoformat())
    assert team.market_shared is False
    assert _queued(runtime) == []


async def test_readers_and_the_upload_switch_queue_nothing(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer(role="reader")
    team = _signed_in(runtime, server)
    runtime.market_provider = FakeProvider()
    await client.get("/v1/team/status")  # learns the role
    await _prices(client)
    assert _queued(runtime) == []
    assert team.market_shared is True

    server.role = "member"
    team.user = None
    team.store.enqueue(OutboxKind.EOD, [f"ABC:{START.isoformat()}:{FINAL.isoformat()}"])
    off = await client.put("/v1/team/preferences", json={"upload_market": False})
    status = TeamStatus.model_validate(off.json())
    assert (status.upload_market, status.upload_documents) == (False, True)
    assert _queued(runtime) == []  # dropped: cheap to fetch again
    await client.get("/v1/market/ABC/profile")
    assert _queued(runtime) == []
    assert runtime.settings.team.upload_market is False

    team.store.enqueue(OutboxKind.DOCUMENT, ["d" * 64])
    on = await client.put("/v1/team/preferences", json={"upload_market": True})
    assert TeamStatus.model_validate(on.json()).upload_market is True
    assert _queued(runtime) == [("document", "d" * 64)]  # documents are not touched
