"""DNSE adapter against a mocked HTTP transport (no network)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from pydantic import SecretStr

from spinx_backend.contracts.common import ApiSource, Exchange
from spinx_backend.providers.market.base import MarketDataError, MarketDataNotConfiguredError
from spinx_backend.providers.market.dnse import (
    VN_TZ,
    DnseClient,
    DnseCredentials,
    DnseProvider,
    sign_request,
)

KEY, SECRET = "test-key", "test-secret"


def _epoch(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, 0, 0, tzinfo=VN_TZ).timestamp())


class _Server:
    def __init__(self, routes: dict[str, list[httpx.Response]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.routes[request.url.path]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def _provider(server: _Server) -> tuple[DnseProvider, list[float]]:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    client = DnseClient(
        DnseCredentials(SecretStr(KEY), SecretStr(SECRET)),
        http=httpx.AsyncClient(transport=httpx.MockTransport(server)),
        sleep=fake_sleep,
    )
    return DnseProvider(client), slept


def _ohlc(days: list[dt.date], next_time: int = 0) -> dict[str, Any]:
    return {
        "t": [_epoch(d) for d in days],
        "o": [26.5] * len(days),
        "h": [27.0] * len(days),
        "l": [26.0] * len(days),
        "c": [26.8] * len(days),
        "v": [1_000_000] * len(days),
        "nextTime": next_time,
    }


def test_signature_matches_the_reference_algorithm() -> None:
    date = "Fri, 15 May 2026 07:11:30 +0000"
    nonce = "0123456789abcdef0123456789abcdef"
    signature = unquote(sign_request(SECRET, "GET", "/price/ohlc", date, nonce))
    message = f"(request-target): get /price/ohlc\ndate: {date}\nnonce: {nonce}"
    expected = base64.b64encode(
        hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).digest()
    )
    assert signature == expected.decode()


async def test_price_history_is_signed_scaled_and_paged() -> None:
    d1, d2, d3 = dt.date(2026, 12, 1), dt.date(2026, 12, 2), dt.date(2026, 12, 3)
    server = _Server(
        {
            "/price/ohlc": [
                httpx.Response(200, json=_ohlc([d1, d2], next_time=_epoch(d3))),
                httpx.Response(200, json=_ohlc([d3])),
            ]
        }
    )
    provider, _ = _provider(server)
    bars = await provider.get_price_history("HPG", d1, d3)
    assert [b.date for b in bars] == [d1, d2, d3]
    assert bars[0].close == Decimal(26_800)  # thousands of VND -> VND
    assert bars[0].volume == 1_000_000
    assert bars[0].adjusted is None  # not stated by DNSE
    source = bars[0].sources[0]
    assert isinstance(source, ApiSource)
    assert source.provider == "dnse"
    assert source.params["price_scale"] == "1000"
    first = server.requests[0]
    assert first.url.params["resolution"] == "1D"
    assert first.url.params["type"] == "STOCK"
    assert first.headers["x-api-key"] == KEY
    assert first.headers["version"] == "2026-07-23"
    assert 'keyId="test-key"' in first.headers["X-Signature"]
    assert SECRET not in str(first.headers)
    assert server.requests[1].url.params["from"] == str(_epoch(d3))


async def test_retries_on_server_errors_and_rate_limit() -> None:
    day = dt.date(2026, 12, 1)
    server = _Server(
        {
            "/price/ohlc": [
                httpx.Response(503, json={"code": "OA-503", "message": "busy"}),
                httpx.Response(
                    429, json={"error": "Rate Limit Exceeded"}, headers={"X-RateLimit-Reset": "7"}
                ),
                httpx.Response(200, json=_ohlc([day])),
            ]
        }
    )
    provider, slept = _provider(server)
    bars = await provider.get_price_history("HPG", day, day)
    assert len(bars) == 1
    assert slept == [1.0, 7.0]


async def test_auth_errors_are_not_retried() -> None:
    server = _Server(
        {"/price/ohlc": [httpx.Response(401, json={"code": "OA-401", "message": "bad"})]}
    )
    provider, slept = _provider(server)
    with pytest.raises(MarketDataError, match="API key"):
        await provider.get_price_history("HPG", dt.date(2026, 12, 1), dt.date(2026, 12, 1))
    assert slept == []
    assert len(server.requests) == 1


async def test_profile_from_instruments() -> None:
    body = {"data": [{"symbol": "ACB", "marketId": "STO", "name": "Ngân hàng TMCP Á Châu"}]}
    server = _Server({"/market/instruments": [httpx.Response(200, json=body)]})
    provider, _ = _provider(server)
    profile = await provider.get_company_profile("ACB")
    assert profile.exchange is Exchange.HOSE
    assert profile.name_vi == "Ngân hàng TMCP Á Châu"
    assert profile.shares_outstanding is None


async def test_foreign_trading_value_unit_is_calibrated_against_prices() -> None:
    day = dt.date(2026, 12, 1)
    snapshot = {
        "symbol": "HPG",
        "boardId": "G1",
        "totalBuyVolume": 200_000,
        "totalSellVolume": 50_000,
        "totalBuyTradedAmount": 5_340_000,  # thousand VND: 200k shares x ~26.7k VND
        "totalSellTradedAmount": 1_335_000,
        "foreignerBuyPossibleQuantity": 1_500_000_000,
        "time": "2026-12-01 14:45:00.000",
    }
    server = _Server(
        {
            "/price/ohlc": [httpx.Response(200, json=_ohlc([day]))],
            "/price/HPG/foreign-trading": [httpx.Response(200, json={"foreigners": [snapshot]})],
        }
    )
    provider, _ = _provider(server)
    (row,) = await provider.get_foreign_trading("HPG", day, day)
    assert row.net_volume == 150_000
    assert row.buy_value == Decimal(5_340_000_000)
    assert row.net_value == Decimal(4_005_000_000)
    assert row.room_remaining == 1_500_000_000
    request = server.requests[-1]
    assert request.url.params["boardId"] == "G1"
    assert int(request.url.params["to"]) - int(request.url.params["from"]) <= 86_400


async def test_foreign_value_unknown_when_no_unit_fits() -> None:
    day = dt.date(2026, 12, 1)
    snapshot = {"totalBuyVolume": 200_000, "totalSellVolume": 0, "totalBuyTradedAmount": 77}
    server = _Server(
        {
            "/price/ohlc": [httpx.Response(200, json=_ohlc([day]))],
            "/price/HPG/foreign-trading": [httpx.Response(200, json={"foreigners": [snapshot]})],
        }
    )
    provider, _ = _provider(server)
    (row,) = await provider.get_foreign_trading("HPG", day, day)
    assert row.buy_value is None
    assert row.net_volume == 200_000


async def test_missing_credentials_raise_a_clear_error() -> None:
    with pytest.raises(MarketDataNotConfiguredError, match="API key DNSE"):
        await DnseProvider(None).get_price_history("HPG", dt.date(2026, 1, 1), dt.date(2026, 1, 2))
