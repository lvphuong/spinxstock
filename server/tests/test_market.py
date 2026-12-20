"""Market data API: end-of-day prices, foreign trading, company profiles.

Sessions are final data: the first upload of (ticker, provider, date) wins and a later one with
other values is logged in ``market_conflicts``. Profiles: the most recently fetched one wins.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.common import ApiSource, DocumentSource, ErrorCode, Exchange
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_contracts.team import (
    ForeignDownload,
    MarketBarsDownload,
    MarketUploadResult,
    ProfileDownload,
    PutResult,
    TeamRole,
)
from spinx_server.app import create_app
from spinx_server.db import audit_log, market_conflicts
from tests.conftest import bearer, client_for, make_user, settings_for, token_for
from tests.test_documents import error

D1, D2, D3 = date(2025, 12, 1), date(2025, 12, 2), date(2025, 12, 3)
FETCHED = datetime(2025, 12, 3, 9, 0, tzinfo=UTC)
EOD = "/api/v1/market/HPG/eod"
FOREIGN = "/api/v1/market/HPG/foreign"
PROFILE = "/api/v1/market/HPG/profile"
WINDOW = {"provider": "dnse", "start": "2025-11-01", "end": "2025-12-31"}


def source(provider: str = "dnse", fetched: datetime = FETCHED) -> ApiSource:
    return ApiSource(provider=provider, dataset="price/ohlc", upstream="KRX", fetched_at=fetched)


def bar(day: date = D1, close: str = "25000", **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "ticker": "HPG",
        "date": day,
        "open": Decimal("24800"),
        "high": Decimal("25200"),
        "low": Decimal("24700"),
        "close": Decimal(close),
        "volume": 1_000_000,
        "adjusted": None,
        "sources": [source()],
    }
    values.update(kw)
    return PriceBarEOD(**values).model_dump(mode="json")


def foreign_day(day: date = D1, net: int = 600, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "ticker": "HPG",
        "date": day,
        "buy_volume": 1000,
        "sell_volume": 1000 - net,
        "buy_value": None,
        "sell_value": None,
        "net_volume": net,
        "net_value": None,
        "sources": [source()],
    }
    values.update(kw)
    return ForeignTradingDay(**values).model_dump(mode="json")


def profile(name: str = "Tập đoàn Hòa Phát", fetched: datetime = FETCHED) -> dict[str, Any]:
    body = CompanyProfile(
        ticker="HPG", name_vi=name, exchange=Exchange.HOSE, sources=[source(fetched=fetched)]
    )
    return {"profile": body.model_dump(mode="json"), "fetched_at": fetched.isoformat()}


@pytest.fixture
async def alice(client: httpx.AsyncClient, engine: AsyncEngine) -> dict[str, str]:
    await make_user(engine, "alice", role=TeamRole.MEMBER)
    return bearer(await token_for(client, "alice"))


@pytest.fixture
async def bob(client: httpx.AsyncClient, engine: AsyncEngine) -> dict[str, str]:
    await make_user(engine, "bob", role=TeamRole.MEMBER)
    return bearer(await token_for(client, "bob"))


async def post_bars(
    client: httpx.AsyncClient, auth: dict[str, str], *bars: dict[str, Any]
) -> MarketUploadResult:
    response = await client.post(EOD, json={"bars": list(bars)}, headers=auth)
    assert response.status_code == 200, response.text
    return MarketUploadResult.model_validate(response.json())


async def test_market_data_needs_a_session(client: httpx.AsyncClient) -> None:
    assert (await client.get(EOD, params=WINDOW)).status_code == 401
    assert (await client.post(EOD, json={"bars": [bar()]})).status_code == 401
    assert (await client.get(PROFILE)).status_code == 401


async def test_first_session_wins_and_differences_are_logged(
    client: httpx.AsyncClient, engine: AsyncEngine, alice: dict[str, str], bob: dict[str, str]
) -> None:
    first = await post_bars(client, alice, bar(D1), bar(D2))
    assert (first.accepted, first.unchanged, first.conflicts, first.skipped) == (2, 0, 0, 0)

    # the same values fetched again (another fetch time, another decimal scale) change nothing
    again = await post_bars(
        client,
        bob,
        bar(D1, sources=[source(fetched=FETCHED + timedelta(days=1))]),
        bar(D2, close="25000.00"),
    )
    assert (again.accepted, again.unchanged, again.conflicts) == (0, 2, 0)

    differing = await post_bars(client, bob, bar(D2, close="25100"), bar(D3))
    assert (differing.accepted, differing.unchanged, differing.conflicts) == (1, 0, 1)
    repeat = await post_bars(client, bob, bar(D2, close="25100"))
    assert repeat.conflicts == 1

    response = await client.get(EOD, params=WINDOW, headers=bob)
    bars = MarketBarsDownload.model_validate(response.json()).bars
    assert [(b.date, b.close) for b in bars] == [
        (D1, Decimal(25000)),
        (D2, Decimal(25000)),  # the first upload stays
        (D3, Decimal(25000)),
    ]
    assert bars[0].sources[0].kind == "api"  # the provider's source travels with the session
    narrow = await client.get(
        EOD, params={**WINDOW, "start": "2025-12-02", "end": "2025-12-02"}, headers=bob
    )
    assert [b.date for b in MarketBarsDownload.model_validate(narrow.json()).bars] == [D2]
    other = await client.get(EOD, params={**WINDOW, "provider": "vci"}, headers=bob)
    assert MarketBarsDownload.model_validate(other.json()).bars == []

    async with engine.connect() as conn:
        conflicts = list(await conn.execute(select(market_conflicts)))
        actions = (
            (await conn.execute(select(audit_log.c.action).order_by(audit_log.c.id)))
            .scalars()
            .all()
        )
    assert len(conflicts) == 1  # the same differing value is logged once
    assert conflicts[0].dataset == "eod"
    assert conflicts[0].existing["close"] == "25000"
    assert conflicts[0].incoming["close"] == "25100"
    # writes are audited; uploads that changed nothing are not
    assert [a for a in actions if a.startswith("market.")] == [
        "market.eod",
        "market.eod",
        "market.eod",
    ]


async def test_uploads_are_checked(client: httpx.AsyncClient, alice: dict[str, str]) -> None:
    async def rejected(*bars: dict[str, Any]) -> str:
        response = await client.post(EOD, json={"bars": list(bars)}, headers=alice)
        assert response.status_code == 422, response.text
        return str(error(response).detail)

    assert "khác HPG" in await rejected(bar(ticker="VNM"))
    assert "trùng ngày" in await rejected(bar(D1), bar(D1))
    document = DocumentSource(document_id="a" * 64, file_name="x.pdf", page=1)
    assert "ApiSource" in await rejected(bar(sources=[document]))
    assert "ApiSource" in await rejected(bar(sources=[source("dnse"), source("vci")]))
    assert (await client.post(EOD, json={"bars": []}, headers=alice)).status_code == 422

    future = date.today() + timedelta(days=3)
    skipped = await post_bars(client, alice, bar(D1), bar(future))
    assert (skipped.accepted, skipped.skipped) == (1, 1)

    for params in (
        {**WINDOW, "start": "2025-12-31", "end": "2025-12-01"},
        {**WINDOW, "start": "2010-01-01"},
        {**WINDOW, "provider": "DNSE; drop"},
    ):
        assert (await client.get(EOD, params=params, headers=alice)).status_code == 422
    assert (
        await client.get("/api/v1/market/hpg!/eod", params=WINDOW, headers=alice)
    ).status_code == 422


async def test_readers_read_but_do_not_upload(
    client: httpx.AsyncClient, engine: AsyncEngine, alice: dict[str, str]
) -> None:
    await post_bars(client, alice, bar(D1))
    await make_user(engine, "eve", role=TeamRole.READER)
    reader = bearer(await token_for(client, "eve"))
    response = await client.get(EOD, params=WINDOW, headers=reader)
    assert len(MarketBarsDownload.model_validate(response.json()).bars) == 1
    refused = await client.post(EOD, json={"bars": [bar(D2)]}, headers=reader)
    assert refused.status_code == 403
    assert error(refused).code is ErrorCode.FORBIDDEN
    assert (await client.put(PROFILE, json=profile(), headers=reader)).status_code == 403


async def test_the_switch_turns_market_data_off(
    database_url: str, engine: AsyncEngine, tmp_path: Any
) -> None:
    await make_user(engine, "alice", role=TeamRole.MEMBER)
    app = create_app(settings_for(database_url, share_market_data=False, blob_dir=tmp_path))
    async with app.router.lifespan_context(app), client_for(app) as client:
        auth = bearer(await token_for(client, "alice"))
        for response in (
            await client.get(EOD, params=WINDOW, headers=auth),
            await client.post(EOD, json={"bars": [bar()]}, headers=auth),
            await client.get(FOREIGN, params=WINDOW, headers=auth),
            await client.get(PROFILE, headers=auth),
            await client.put(PROFILE, json=profile(), headers=auth),
        ):
            assert response.status_code == 403
            assert "tắt chia sẻ" in error(response).message


async def test_foreign_trading_round_trip(
    client: httpx.AsyncClient, engine: AsyncEngine, alice: dict[str, str], bob: dict[str, str]
) -> None:
    response = await client.post(
        FOREIGN, json={"days": [foreign_day(D1), foreign_day(D2)]}, headers=alice
    )
    assert MarketUploadResult.model_validate(response.json()).accepted == 2
    response = await client.post(
        FOREIGN,
        json={"days": [foreign_day(D2, net=500), foreign_day(D3, buy_value="1000000")]},
        headers=bob,
    )
    result = MarketUploadResult.model_validate(response.json())
    assert (result.accepted, result.conflicts) == (1, 1)
    days = ForeignDownload.model_validate(
        (await client.get(FOREIGN, params=WINDOW, headers=bob)).json()
    ).days
    assert [(d.date, d.net_volume) for d in days] == [(D1, 600), (D2, 600), (D3, 600)]
    assert days[2].buy_value == Decimal(1_000_000)
    async with engine.connect() as conn:
        datasets = (await conn.execute(select(market_conflicts.c.dataset))).scalars().all()
    assert datasets == ["foreign"]


async def test_the_most_recently_fetched_profile_wins(
    client: httpx.AsyncClient, alice: dict[str, str], bob: dict[str, str]
) -> None:
    missing = await client.get(PROFILE, headers=alice)
    assert missing.status_code == 404

    created = await client.put(PROFILE, json=profile("Hòa Phát"), headers=alice)
    assert created.status_code == 201
    older = await client.put(
        PROFILE, json=profile("Tên cũ", FETCHED - timedelta(days=30)), headers=bob
    )
    assert older.status_code == 200
    assert PutResult.model_validate(older.json()).created is False
    newer = await client.put(
        PROFILE, json=profile("Tập đoàn Hòa Phát", FETCHED + timedelta(days=8)), headers=bob
    )
    assert newer.status_code == 201

    stored = ProfileDownload.model_validate((await client.get(PROFILE, headers=alice)).json())
    assert stored.profile.name_vi == "Tập đoàn Hòa Phát"
    assert stored.fetched_at == FETCHED + timedelta(days=8)

    wrong_ticker = profile()
    wrong_ticker["profile"]["ticker"] = "VNM"
    naive = {**profile(), "fetched_at": "2025-12-03T09:00:00"}
    future = profile(fetched=datetime.now(UTC) + timedelta(hours=1))
    for body in (wrong_ticker, naive, future):
        assert (await client.put(PROFILE, json=body, headers=alice)).status_code == 422
