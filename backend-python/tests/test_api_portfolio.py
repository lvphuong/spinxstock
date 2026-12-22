"""Portfolio endpoints (ADR 0012): ledger, valuation at stored closes, and privacy.

The ledger stays on this machine. Signed out, nothing reaches the team server; signed in, the
server sees price requests by ticker and date, never quantities, costs or transactions.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from spinx_backend.agent.tools import TOOLS
from spinx_backend.runtime import Runtime
from spinx_backend.team.uploads import process_due
from spinx_contracts.portfolio import PortfolioView
from tests.test_api_data import FakeProvider, _ingest
from tests.test_doc_excel import _workbook
from tests.test_team import _signed_in
from tests.test_team_market import MarketServer

UNKNOWN = "pf_" + "0" * 16


async def _portfolio(client: httpx.AsyncClient, name: str = "DNSE", **extra: Any) -> str:
    response = await client.post("/v1/portfolios", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _add(client: httpx.AsyncClient, pid: str, **fields: Any) -> httpx.Response:
    return await client.post(f"/v1/portfolios/{pid}/transactions", json=fields)


async def _view(client: httpx.AsyncClient, pid: str, *, refresh: bool = False) -> PortfolioView:
    response = await client.get(f"/v1/portfolios/{pid}", params={"refresh": refresh})
    assert response.status_code == 200, response.text
    return PortfolioView.model_validate(response.json())


async def test_portfolios_are_created_renamed_and_deleted(client: httpx.AsyncClient) -> None:
    pid = await _portfolio(client, broker="DNSE", buy_fee_pct="0.15")
    listed = (await client.get("/v1/portfolios")).json()
    assert [(p["id"], p["name"], p["buy_fee_pct"]) for p in listed] == [(pid, "DNSE", "0.15")]

    taken = await client.post("/v1/portfolios", json={"name": "dnse"})
    assert taken.status_code == 422
    assert taken.json()["message"] == "Đã có danh mục tên “dnse”."
    other = await _portfolio(client, "TCBS")
    renamed = await client.put(f"/v1/portfolios/{other}", json={"name": "TCBS dài hạn"})
    assert renamed.json()["name"] == "TCBS dài hạn"
    assert (await client.put(f"/v1/portfolios/{other}", json={"name": "DNSE"})).status_code == 422

    assert (await client.delete(f"/v1/portfolios/{other}")).status_code == 204
    assert (await client.get(f"/v1/portfolios/{other}")).status_code == 404
    assert (await client.delete(f"/v1/portfolios/{other}")).status_code == 404
    assert (await client.get(f"/v1/portfolios/{UNKNOWN}/transactions")).status_code == 404
    assert (await client.get("/v1/portfolios/pf_bad")).status_code == 422


async def test_holdings_are_valued_at_the_latest_close_with_fundamentals(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    runtime.market_provider = FakeProvider()  # closes at 40 000 every weekday
    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))
    pid = await _portfolio(client)
    opening = await _add(
        client,
        pid,
        kind="opening",
        trade_date="2026-01-05",
        ticker="ABC",
        quantity=1000,
        price="30000",
    )
    assert opening.status_code == 201, opening.text
    assert opening.json()["seq"] == 1
    buy = await _add(
        client,
        pid,
        kind="buy",
        trade_date="2026-02-03",
        ticker="ABC",
        quantity=500,
        price="36000",
        fee="27000",
    )
    assert buy.status_code == 201, buy.text

    view = await _view(client, pid, refresh=True)
    [abc] = view.holdings
    assert (abc.quantity, abc.name_vi) == (1500, "Công ty ABC")
    assert (str(abc.cost_value), str(abc.avg_cost)) == ("48027000", "32018")
    assert abc.last_close is not None
    assert str(abc.last_close.close) == "40000"
    assert abc.last_close.sources[0].kind == "api"
    assert (str(abc.market_value), str(abc.unrealized_pl)) == ("60000000", "11973000")
    assert (abc.unrealized_pct, abc.weight_pct) == (24.93, 100.0)
    metrics = {m.metric_id: m for m in abc.key_metrics}
    assert str(metrics["valuation.pe_ttm"].value) == "10"
    assert (abc.latest_period, abc.document_count) == ("2025FY", 1)
    pe = next(a for a in view.aggregates if a.metric_id == "portfolio.pe_weighted")
    assert (pe.value, pe.included, pe.coverage_pct) == (Decimal(10), ["ABC"], 100.0)
    assert pe.sources[0].kind == "computed"
    assert pe.sources[0].input_fact_ids == [metrics["valuation.pe_ttm"].id]

    totals = view.totals
    assert not totals.partial
    assert (str(totals.market_value), str(totals.total_pl)) == ("60000000", "11973000")
    assert str(totals.trading_fees) == "27000"
    assert totals.cash is None  # cash not tracked: never shown
    assert totals.price_date == abc.last_close.date
    assert view.transaction_count == 2


async def test_without_prices_nothing_is_valued_at_zero(client: httpx.AsyncClient) -> None:
    pid = await _portfolio(client, track_cash=True)
    await _add(client, pid, kind="deposit", trade_date="2026-01-02", amount="10000000")
    await _add(
        client,
        pid,
        kind="buy",
        trade_date="2026-01-05",
        ticker="HPG",
        quantity=100,
        price="25000",
    )
    view = await _view(client, pid, refresh=True)  # no DNSE key: nothing to refresh from
    [hpg] = view.holdings
    assert (hpg.market_value, hpg.unrealized_pl, hpg.weight_pct) == (None, None, None)
    assert any("DNSE" in n for n in hpg.notes)
    totals = view.totals
    assert totals.partial
    assert totals.missing_prices == ["HPG"]
    assert (totals.market_value, totals.nav, totals.total_pl) == (None, None, None)
    assert (str(totals.cost_value), str(totals.cash)) == ("2500000", "7500000")
    assert str(totals.net_deposits) == "10000000"


async def test_the_ledger_is_kept_consistent(client: httpx.AsyncClient) -> None:
    pid = await _portfolio(client)
    buy = (
        await _add(
            client,
            pid,
            kind="buy",
            trade_date="2026-01-05",
            ticker="HPG",
            quantity=1000,
            price="25000",
        )
    ).json()
    too_many = await _add(
        client,
        pid,
        kind="sell",
        trade_date="2026-03-02",
        ticker="HPG",
        quantity=2000,
        price="30000",
    )
    assert too_many.status_code == 422
    assert too_many.json()["message"] == "Bán 2.000 HPG ngày 02/03/2026 vượt số đang nắm (1.000)."
    sell = await _add(
        client,
        pid,
        kind="sell",
        trade_date="2026-03-02",
        ticker="HPG",
        quantity=600,
        price="30000",
        fee="27000",
        tax="18000",
    )
    assert sell.status_code == 201

    blocked = await client.delete(f"/v1/portfolios/{pid}/transactions/{buy['id']}")
    assert blocked.status_code == 422
    assert blocked.json()["message"].startswith("Không xoá được: Bán 600 HPG")
    shrink = {**{k: buy[k] for k in ("kind", "trade_date", "ticker", "price")}, "quantity": 100}
    edited = await client.put(f"/v1/portfolios/{pid}/transactions/{buy['id']}", json=shrink)
    assert edited.status_code == 422
    assert edited.json()["message"].startswith("Không sửa được: ")

    incomplete = await _add(client, pid, kind="buy", trade_date="2026-03-03", ticker="HPG")
    assert incomplete.status_code == 422
    assert incomplete.json()["message"] == "Giao dịch Mua cần số lượng, giá."

    listed = (await client.get(f"/v1/portfolios/{pid}/transactions")).json()
    assert [t["kind"] for t in listed] == ["sell", "buy"]  # newest first
    sells = await client.get(f"/v1/portfolios/{pid}/transactions", params={"kind": "sell"})
    assert [t["kind"] for t in sells.json()] == ["sell"]
    early = await client.get(f"/v1/portfolios/{pid}/transactions", params={"to": "2026-02-01"})
    assert [t["id"] for t in early.json()] == [buy["id"]]
    missing = f"/v1/portfolios/{pid}/transactions/tx_{'0' * 16}"
    assert (await client.delete(missing)).status_code == 404

    view = await _view(client, pid)
    assert str(view.totals.realized_pl) == str(18_000_000 - 27_000 - 18_000 - 15_000_000)


# ---------------------------------------------------------------------- privacy


async def test_signed_out_the_portfolio_never_reaches_the_team_server(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"team server called while signed out: {request.url}")

    runtime.team_transport = httpx.MockTransport(forbidden)
    runtime.market_provider = FakeProvider()
    pid = await _portfolio(client)
    await _add(
        client,
        pid,
        kind="buy",
        trade_date="2026-01-05",
        ticker="ABC",
        quantity=1234,
        price="31415",
    )
    assert (await _view(client, pid, refresh=True)).holdings[0].last_close is not None
    performance = await client.get(f"/v1/portfolios/{pid}/performance", params={"refresh": True})
    assert performance.json()["points"]
    assert (await client.get("/v1/portfolios/positions/ABC")).json()[0]["quantity"] == 1234
    assert runtime.team() is None
    db = runtime.database()
    assert db.query("SELECT COUNT(*) AS n FROM team_outbox")[0]["n"] == 0


async def test_signed_in_the_team_server_only_sees_tickers_and_dates(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    server = MarketServer()
    team = _signed_in(runtime, server)
    runtime.market_provider = FakeProvider()
    pid = await _portfolio(client, name="Riêng tư Qx")
    await _add(
        client,
        pid,
        kind="buy",
        trade_date="2026-01-05",
        ticker="ABC",
        quantity=739153,
        price="28461.37",
        fee="2718.28",
        note="ghichu-zq",
    )
    view = await _view(client, pid, refresh=True)
    assert view.holdings[0].last_close is not None
    performance = await client.get(f"/v1/portfolios/{pid}/performance", params={"refresh": True})
    assert performance.status_code == 200
    await client.get("/v1/portfolios/positions/ABC")
    await process_due(team)  # what the provider returned is shared, as on every screen

    assert server.market_reads()  # prices were asked by ticker
    secrets = ("739153", "28461", "2718.28", "ghichu", "Qx", pid)
    trade_date = dt.date(2026, 1, 5).isoformat()
    for request in server.requests:
        path = request.url.path
        assert path.startswith(("/api/v1/market/", "/api/v1/meta", "/api/v1/me")), path
        sent = str(request.url) + request.content.decode("utf-8", "replace")
        for secret in secrets:
            assert secret not in sent, (secret, path)
        # a shared price history holds a bar for the trade date like for any other day; no
        # requested range starts or ends on it (history is asked for by quarter)
        assert trade_date not in str(request.url), path
    kinds = {r["kind"] for r in runtime.database().query("SELECT kind FROM team_outbox")}
    assert kinds <= {"eod", "foreign", "profile"}


def test_the_agent_has_no_way_to_read_the_portfolio() -> None:
    """No tool reads the ledger: a portfolio is never part of an AI request (ADR 0012)."""
    names = {tool.name for tool in TOOLS}
    assert not {n for n in names if "portfolio" in n or "holding" in n or "transaction" in n}
    for tool in TOOLS:
        assert "spinx_backend.portfolio" not in tool.handler.__module__, tool.name
        assert "danh mục" not in tool.description.lower(), tool.name
