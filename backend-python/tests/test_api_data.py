"""Phase 2 HTTP endpoints: document ingest task, financials, analytics, market data."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.runtime import Runtime
from spinx_contracts.common import ApiSource, Exchange
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from tests.test_api import parse_sse
from tests.test_doc_excel import _workbook


class FakeProvider:
    name = "fake"
    configured = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dt.date, dt.date]] = []

    def _source(self) -> ApiSource:
        return ApiSource(provider="fake", dataset="ohlc", fetched_at=dt.datetime.now(dt.UTC))

    async def get_company_profile(self, ticker: str) -> CompanyProfile:
        return CompanyProfile(
            ticker=ticker, name_vi="Công ty ABC", exchange=Exchange.HOSE, sources=[self._source()]
        )

    async def get_price_history(
        self, ticker: str, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]:
        self.calls.append(("prices", start, end))
        out = []
        day = start
        while day <= end:
            if day.weekday() < 5:
                out.append(
                    PriceBarEOD(
                        ticker=ticker,
                        date=day,
                        open=Decimal(40_000),
                        high=Decimal(41_000),
                        low=Decimal(39_000),
                        close=Decimal(40_000),
                        volume=1000,
                        traded_value=None,
                        adjusted=None,
                        sources=[self._source()],
                    )
                )
            day += dt.timedelta(days=1)
        return out

    async def get_foreign_trading(
        self, ticker: str, start: dt.date, end: dt.date
    ) -> list[ForeignTradingDay]:
        self.calls.append(("foreign", start, end))
        return [
            ForeignTradingDay(
                ticker=ticker,
                date=b.date,
                buy_volume=10,
                sell_volume=4,
                buy_value=None,
                sell_value=None,
                net_volume=6,
                net_value=None,
                sources=[self._source()],
            )
            for b in await self.get_price_history(ticker, start, end)
        ]


class FailingProvider(FakeProvider):
    async def get_price_history(
        self, ticker: str, start: dt.date, end: dt.date
    ) -> list[PriceBarEOD]:
        raise MarketDataError("DNSE trả lỗi 503", retryable=True)


async def _ingest(client: httpx.AsyncClient, path: Path) -> list[dict[str, Any]]:
    response = await client.post("/v1/documents", json={"path": str(path), "ticker": "ABC"})
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    events = parse_sse((await client.get(f"/v1/runs/{task_id}/events")).text)
    assert events[-1]["event"] == "run.completed", events[-1]
    return events


async def test_ingest_then_read_financials_and_metrics(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    runtime.market_provider = FakeProvider()
    path = _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False)
    events = await _ingest(client, path)
    types = [e["event"] for e in events]
    assert "job.progress" in types
    assert "artifact.created" in types

    documents = (await client.get("/v1/documents", params={"ticker": "ABC"})).json()
    assert len(documents) == 1
    doc_id = documents[0]["meta"]["id"]
    assert documents[0]["meta"]["file_name"] == "ABC_BCTC_2025.xlsx"
    assert documents[0]["fact_count"] > 40
    assert documents[0]["index"]["chunks"] > 0
    assert (runtime.data_dir / "documents" / f"{doc_id}.xlsx").is_file()  # original kept

    detail = (await client.get(f"/v1/documents/{doc_id}")).json()
    assert detail["meta"]["period"] == "2025FY"
    assert len(detail["facts"]) > 40

    view = (await client.get("/v1/financials/ABC")).json()
    total_assets = [
        f
        for f in view["facts"]
        if f["line_item"]["canonical_code"] == "BS.TOTAL_ASSETS" and f["period"] == "2025FY"
    ]
    assert total_assets[0]["value"] == "1500000000"

    metrics = (await client.get("/v1/analytics/ABC")).json()["metrics"]
    by_id = {(m["metric_id"], m["period"]): m for m in metrics}
    assert by_id[("profitability.roe_ttm", "2025FY")]["value"] == "0.25"
    pe = by_id[("valuation.pe_ttm", "2025FY")]
    assert pe["value"] == "10"  # 40,000 / 4,000
    assert any(s["kind"] == "api" for s in pe["sources"])

    assert (await client.delete(f"/v1/documents/{doc_id}")).status_code == 204
    assert (await client.get(f"/v1/documents/{doc_id}")).status_code == 404
    assert not (runtime.data_dir / "documents" / f"{doc_id}.xlsx").exists()


async def test_ingest_rejects_bad_paths(client: httpx.AsyncClient, tmp_path: Path) -> None:
    missing = await client.post("/v1/documents", json={"path": str(tmp_path / "nope.pdf")})
    assert missing.status_code == 422
    assert missing.json()["code"] == "VALIDATION_ERROR"
    other = tmp_path / "notes.txt"
    other.write_text("x")
    assert (await client.post("/v1/documents", json={"path": str(other)})).status_code == 422


async def test_ingest_failure_is_reported_on_the_stream(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    path = _workbook(tmp_path / "unknown.xlsx", one_sheet=True)  # no ticker in the name
    response = await client.post("/v1/documents", json={"path": str(path)})
    task_id = response.json()["task_id"]
    events = parse_sse((await client.get(f"/v1/runs/{task_id}/events")).text)
    assert events[-1]["event"] == "run.failed"
    data = events[-1]["data"]
    assert isinstance(data, dict)
    assert "mã cổ phiếu" in data["payload"]["error"]["message"]


async def test_market_endpoints_need_a_key(client: httpx.AsyncClient) -> None:
    status = (await client.get("/v1/market/status")).json()
    assert status == {
        "provider": "dnse",
        "configured": False,
        "team": False,
        "message": "Chưa nhập API key/secret DNSE trong Cài đặt.",
    }
    response = await client.get("/v1/market/HPG/prices")
    assert response.status_code == 409
    assert "API key DNSE" in response.json()["message"]


async def test_prices_are_cached(client: httpx.AsyncClient, runtime: Runtime) -> None:
    provider = FakeProvider()
    runtime.market_provider = provider
    params = {"start": "2026-11-02", "end": "2026-11-27"}
    first = (await client.get("/v1/market/HPG/prices", params=params)).json()
    second = (await client.get("/v1/market/HPG/prices", params=params)).json()
    assert len(first) == 20
    assert first == second
    assert len(provider.calls) == 1
    foreign = (await client.get("/v1/market/HPG/foreign", params=params)).json()
    assert foreign[0]["net_volume"] == 6
    profile = (await client.get("/v1/market/HPG/profile")).json()
    assert profile["exchange"] == "HOSE"


async def test_valuation_missing_when_prices_fail(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    runtime.market_provider = FakeProvider()
    await _ingest(client, _workbook(tmp_path / "ABC_2025.xlsx", one_sheet=True))
    runtime.market_provider = FailingProvider()
    metrics = (await client.get("/v1/analytics/ABC")).json()["metrics"]
    pe = next(m for m in metrics if m["metric_id"] == "valuation.pe_ttm")
    assert pe["status"] == "missing"
    assert pe["value"] is None
    assert "503" in pe["notes"][-1]
