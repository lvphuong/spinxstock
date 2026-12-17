"""DNSE OpenAPI market-data adapter (https://developers.dnse.com.vn), called with the user's key.

Request signing follows DNSE's official SDK (github.com/dnse-tech/openapi-sdk,
``python/dnse/api/common.py``): HMAC-SHA256 over ``(request-target)``, the date header and a
per-request nonce, sent in ``X-Signature`` together with ``x-api-key`` and the pinned API
``version``. The query string is not part of the signed target.

Units the documentation does not state are handled explicitly instead of assumed:

* Prices: the reference examples (HPG 94.1, ACB 23.8) are thousands of VND, so prices are scaled
  by ``PRICE_SCALE`` = 1000 and the scale is recorded in every source's ``params``.
* Foreign traded value: unit unspecified. It is calibrated per day against that day's price
  range (the implied average price must fall between the low and the high); when no scale fits,
  the value is reported as unknown (``None``), never guessed.
* Price adjustment for corporate actions: unspecified, so ``adjusted`` is ``None``.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
import structlog
from pydantic import JsonValue, SecretStr

from spinx_backend.contracts.common import ApiSource, Exchange
from spinx_backend.contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_backend.providers.market.base import (
    MarketDataError,
    MarketDataNotConfiguredError,
)

log = structlog.get_logger(__name__)

PROVIDER = "dnse"
UPSTREAM = "DNSE OpenAPI"
DEFAULT_BASE_URL = "https://openapi.dnse.com.vn"
DEFAULT_API_VERSION = "2026-07-23"
PRICE_SCALE = Decimal(1000)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_OHLC_PAGES = 50
_EXCHANGES = {"STO": Exchange.HOSE, "STX": Exchange.HNX, "UPX": Exchange.UPCOM}
_VALUE_SCALES = (Decimal(1), Decimal(1000), Decimal(1_000_000))
_NO_RETRY = {400, 401, 403, 404, 405, 422}


@dataclass(frozen=True, slots=True)
class DnseCredentials:
    api_key: SecretStr
    api_secret: SecretStr


def sign_request(secret: str, method: str, path: str, date_value: str, nonce: str) -> str:
    """Base64(HMAC-SHA256) of the signing string, URL-encoded as in the official SDK."""
    message = f"(request-target): {method.lower()} {path}\ndate: {date_value}\nnonce: {nonce}"
    digest = hmac.new(secret.encode(), message.encode(), hashlib.sha256).digest()
    return quote(base64.b64encode(digest).decode(), safe="")


def _error_message(response: httpx.Response) -> tuple[str | None, str]:
    try:
        body = response.json()
    except ValueError:
        return None, response.text[:200]
    if isinstance(body, dict):
        code = body.get("code")
        message = body.get("message") or body.get("error") or ""
        return (str(code) if code else None), str(message)
    return None, str(body)[:200]


class DnseClient:
    """Signed GET requests with the retry policy from DNSE's error-code guide: no retry on
    400/401/403/422; retry 500/503/timeouts with exponential backoff (at most 3 times); on 429
    wait until ``X-RateLimit-Reset``."""

    def __init__(
        self,
        credentials: DnseCredentials,
        *,
        base_url: str = DEFAULT_BASE_URL,
        api_version: str = DEFAULT_API_VERSION,
        http: httpx.AsyncClient | None = None,
        max_retries: int = 3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        concurrency: int = 4,
    ) -> None:
        self._credentials = credentials
        self._base_url = base_url.rstrip("/")
        self._api_version = api_version
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        self._owns_http = http is None
        self._max_retries = max_retries
        self._sleep = sleep
        self._gate = asyncio.Semaphore(concurrency)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    def _headers(self, path: str) -> dict[str, str]:
        date_value = dt.datetime.now(dt.UTC).strftime("%a, %d %b %Y %H:%M:%S %z")  # as the SDK
        nonce = uuid.uuid4().hex
        key = self._credentials.api_key.get_secret_value()
        signature = sign_request(
            self._credentials.api_secret.get_secret_value(), "GET", path, date_value, nonce
        )
        return {
            "Date": date_value,
            "X-Signature": (
                f'Signature keyId="{key}",algorithm="hmac-sha256",'
                f'headers="(request-target) date",signature="{signature}",nonce="{nonce}"'
            ),
            "x-api-key": key,
            "version": self._api_version,
        }

    async def get(self, path: str, query: Mapping[str, str | int] | None = None) -> Any:
        attempt = 0
        while True:
            started = time.perf_counter()
            try:
                async with self._gate:
                    response = await self._http.get(
                        f"{self._base_url}{path}",
                        params=dict(query or {}),
                        headers=self._headers(path),
                    )
            except httpx.TransportError as exc:
                log.warning(
                    "dnse_request_failed", path=path, attempt=attempt, error=type(exc).__name__
                )
                if attempt >= self._max_retries:
                    raise MarketDataError(
                        f"Không kết nối được DNSE ({type(exc).__name__}).", retryable=True
                    ) from exc
                await self._sleep(2.0**attempt)
                attempt += 1
                continue
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            log.info(
                "dnse_request",
                path=path,
                query=dict(query or {}),
                status=response.status_code,
                duration_ms=elapsed_ms,
                remaining=response.headers.get("X-RateLimit-Remaining"),
            )
            if response.status_code < 300:
                return response.json()
            code, message = _error_message(response)
            if response.status_code == 429 and attempt < self._max_retries:
                await self._sleep(self._reset_delay(response))
                attempt += 1
                continue
            if response.status_code in (500, 502, 503, 504) and attempt < self._max_retries:
                await self._sleep(2.0**attempt)
                attempt += 1
                continue
            if response.status_code in (401, 403):
                raise MarketDataError(
                    f"DNSE từ chối yêu cầu ({response.status_code} {code or ''}): {message}. "
                    "Kiểm tra API key/secret, thời gian hệ thống hoặc hạn mức trong ngày.",
                    code=code,
                )
            raise MarketDataError(
                f"DNSE trả lỗi {response.status_code} {code or ''}: {message}".strip(),
                retryable=response.status_code not in _NO_RETRY,
                code=code,
            )

    @staticmethod
    def _reset_delay(response: httpx.Response) -> float:
        raw = response.headers.get("X-RateLimit-Reset")
        try:
            reset = float(raw) if raw else 0.0
        except ValueError:
            reset = 0.0
        now = time.time()
        if reset > 1e9:  # epoch seconds
            return min(max(reset - now, 1.0), 120.0)
        if reset > 0:  # seconds to wait
            return min(reset, 120.0)
        return 5.0


def _epoch(day: dt.date, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    return int(
        dt.datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=VN_TZ).timestamp()
    )


def _vn_date(epoch_seconds: int) -> dt.date:
    return dt.datetime.fromtimestamp(epoch_seconds, tz=VN_TZ).date()


def _price(raw: object) -> Decimal:
    return (Decimal(str(raw)) * PRICE_SCALE).quantize(Decimal(1))


class DnseProvider:
    """``MarketDataProvider`` backed by the DNSE OpenAPI."""

    def __init__(
        self,
        client: DnseClient | None,
        *,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self._client = client
        self._now = now

    @property
    def name(self) -> str:
        return PROVIDER

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def _require(self) -> DnseClient:
        if self._client is None:
            raise MarketDataNotConfiguredError(
                "Chưa có API key DNSE. Tạo key trong tài khoản DNSE (hướng dẫn tại "
                "developers.dnse.com.vn) rồi nhập trong phần Cài đặt."
            )
        return self._client

    def _source(self, dataset: str, params: dict[str, JsonValue]) -> ApiSource:
        return ApiSource(
            provider=PROVIDER,
            dataset=dataset,
            upstream=UPSTREAM,
            fetched_at=self._now(),
            params=params,
        )

    async def get_company_profile(self, ticker: str) -> CompanyProfile:
        client = self._require()
        try:
            body = await client.get("/market/instruments", {"symbol": ticker})
        except MarketDataError as exc:
            if exc.code not in ("OA-404", "RESOURCE_NOT_FOUND") and "404" not in str(exc):
                raise
            body = await client.get(
                "/instruments", {"symbol": ticker}
            )  # path in the 2026-07-23 spec
        items = body.get("data", []) if isinstance(body, dict) else []
        item = next((i for i in items if str(i.get("symbol", "")).upper() == ticker), None)
        if item is None:
            raise MarketDataError(f"DNSE không có thông tin mã {ticker}.")
        exchange = _EXCHANGES.get(str(item.get("marketId")))
        if exchange is None:
            raise MarketDataError(f"{ticker} không phải cổ phiếu niêm yết HOSE/HNX/UPCOM.")
        return CompanyProfile(
            ticker=ticker,
            name_vi=str(item.get("name") or item.get("shortName") or ticker),
            exchange=exchange,
            industry=None,
            shares_outstanding=None,
            sources=[self._source("instruments", {"symbol": ticker})],
        )

    async def get_price_history(
        self, ticker: str, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]:
        client = self._require()
        start_s, end_s = _epoch(start), _epoch(end, 23, 59, 59)
        bars: dict[dt.date, PriceBarEOD] = {}
        cursor = start_s
        for _ in range(MAX_OHLC_PAGES):
            params: dict[str, str | int] = {
                "type": "STOCK",
                "symbol": ticker,
                "resolution": "1D",
                "from": cursor,
                "to": end_s,
            }
            body = await client.get("/price/ohlc", params)
            source = self._source(
                "price/ohlc", {**params, "price_scale": str(PRICE_SCALE), "price_unit": "nghìn VND"}
            )
            times = body.get("t") or []
            for i, t in enumerate(times):
                day = _vn_date(int(t))
                if not start <= day <= end:
                    continue
                bars[day] = PriceBarEOD(
                    ticker=ticker,
                    date=day,
                    open=_price(body["o"][i]),
                    high=_price(body["h"][i]),
                    low=_price(body["l"][i]),
                    close=_price(body["c"][i]),
                    volume=int(body["v"][i]),
                    traded_value=None,
                    adjusted=None,
                    sources=[source],
                )
            next_time = int(body.get("nextTime") or 0)
            if next_time <= cursor or next_time > end_s:
                break
            cursor = next_time
        return [bars[d] for d in sorted(bars)]

    async def get_foreign_trading(
        self, ticker: str, start: dt.date, end: dt.date
    ) -> list[ForeignTradingDay]:
        """One call per trading day: the session's last snapshot (order-matching board G1)
        carries the day's cumulative foreign buy/sell totals."""
        client = self._require()
        bars = {b.date: b for b in await self.get_price_history(ticker, start, end)}
        out: list[ForeignTradingDay] = []
        for day in sorted(bars):
            params: dict[str, str | int] = {
                "boardId": "G1",
                "from": _epoch(day, 8, 30),
                "to": _epoch(day, 15, 30),
                "limit": 1,
                "order": "DESC",
            }
            body = await client.get(f"/price/{ticker}/foreign-trading", params)
            rows = body.get("foreigners") or [] if isinstance(body, dict) else []
            if not rows:
                continue
            row = rows[0]
            buy_volume = int(row.get("totalBuyVolume") or 0)
            sell_volume = int(row.get("totalSellVolume") or 0)
            scale = _value_scale(row, bars[day])
            buy_value = sell_value = net_value = None
            if scale is not None:
                buy_value = Decimal(str(row.get("totalBuyTradedAmount") or 0)) * scale
                sell_value = Decimal(str(row.get("totalSellTradedAmount") or 0)) * scale
                net_value = buy_value - sell_value
            room = row.get("foreignerBuyPossibleQuantity")
            out.append(
                ForeignTradingDay(
                    ticker=ticker,
                    date=day,
                    buy_volume=buy_volume,
                    sell_volume=sell_volume,
                    buy_value=buy_value,
                    sell_value=sell_value,
                    net_volume=buy_volume - sell_volume,
                    net_value=net_value,
                    room_remaining=int(room) if room is not None and int(room) >= 0 else None,
                    sources=[
                        self._source(
                            "price/foreign-trading",
                            {
                                **params,
                                "symbol": ticker,
                                "snapshot_time": str(row.get("time")),
                                "value_scale": str(scale) if scale is not None else None,
                            },
                        )
                    ],
                )
            )
        return out


def _value_scale(row: Mapping[str, Any], bar: PriceBarEOD) -> Decimal | None:
    """The traded-value unit that puts the implied average price inside the day's range."""
    low, high = Decimal(bar.low), Decimal(bar.high)
    for volume_key, amount_key in (
        ("totalBuyVolume", "totalBuyTradedAmount"),
        ("totalSellVolume", "totalSellTradedAmount"),
    ):
        volume = Decimal(str(row.get(volume_key) or 0))
        amount = Decimal(str(row.get(amount_key) or 0))
        if volume <= 0 or amount <= 0:
            continue
        fits = [
            s
            for s in _VALUE_SCALES
            if low * Decimal("0.98") <= amount * s / volume <= high * Decimal("1.02")
        ]
        return fits[0] if len(fits) == 1 else None
    return None


def provider_from_secrets(
    api_key: SecretStr | None, api_secret: SecretStr | None, **client_options: Any
) -> DnseProvider:
    if api_key is None or api_secret is None:
        return DnseProvider(None)
    return DnseProvider(DnseClient(DnseCredentials(api_key, api_secret), **client_options))
