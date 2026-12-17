"""Phase 4 endpoints behind the UI: watchlist, settings, page images."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import httpx
import pymupdf
import pytest

from spinx_backend.config import env_overrides
from spinx_backend.runtime import Runtime
from tests.test_api_data import FakeProvider, _ingest
from tests.test_doc_excel import _workbook


async def test_watchlist_add_list_remove(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    runtime.market_provider = FakeProvider()
    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))

    created = await client.put("/v1/watchlist/ABC")
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["name_vi"] == "Công ty ABC"  # profile fetched on add
    assert item["latest_period"] == "2025FY"
    assert item["document_count"] == 1
    assert item["last_close"]["close"] == "40000"
    assert item["last_close"]["change_pct"] == 0.0
    assert item["last_close"]["sources"][0]["kind"] == "api"
    by_id = {m["metric_id"]: m for m in item["key_metrics"]}
    assert by_id["valuation.pe_ttm"]["value"] == "10"
    assert by_id["profitability.roe_ttm"]["value"] == "0.25"

    assert (await client.put("/v1/watchlist/ABC")).status_code == 200  # already listed
    assert (await client.put("/v1/watchlist/XYZ")).status_code == 201
    listed = (await client.get("/v1/watchlist")).json()
    assert [i["ticker"] for i in listed] == ["ABC", "XYZ"]
    xyz = listed[1]
    assert xyz["key_metrics"] == []
    assert any("Chưa có BCTC" in n for n in xyz["notes"])

    assert (await client.delete("/v1/watchlist/XYZ")).status_code == 204
    assert (await client.delete("/v1/watchlist/XYZ")).status_code == 404
    assert (await client.put("/v1/watchlist/ab")).status_code == 422


async def test_watchlist_without_market_key_explains_missing_prices(
    client: httpx.AsyncClient,
) -> None:
    item = (await client.put("/v1/watchlist/HPG")).json()
    assert item["last_close"] is None
    assert any("DNSE" in n for n in item["notes"])


async def test_settings_roundtrip_writes_only_changed_values(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in list(os.environ):
        if key.upper().startswith("SPINX_"):
            monkeypatch.delenv(key)
    config = tmp_path / "config" / "settings.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[tools.calc]\ntimeout_s = 5.0\n\n[llm]\nmodel = "x"\n', encoding="utf-8")
    runtime.config_path = config

    view = (await client.get("/v1/settings")).json()
    assert view["settings"]["llm"]["effort"] == "high"
    assert view["defaults"]["llm"]["model"] == "claude-opus-5-5"
    assert view["env_overrides"] == []

    body = view["settings"]
    body["llm"]["model"] = "claude-opus-5-5"  # back to the default: dropped from the file
    body["llm"]["effort"] = "max"
    body["embeddings"]["provider"] = "api"
    saved = await client.put("/v1/settings", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["settings"]["llm"]["effort"] == "max"
    assert runtime.settings.llm.effort == "max"
    assert runtime.settings.tools["calc"].timeout_s == 5.0

    written = tomllib.loads(config.read_text(encoding="utf-8"))
    assert written["llm"] == {"effort": "max"}
    assert written["embeddings"] == {"provider": "api"}
    assert "rag" not in written
    assert written["tools"] == {"calc": {"timeout_s": 5.0}}

    body["llm"]["effort"] = "huge"
    assert (await client.put("/v1/settings", json=body)).status_code == 422


def test_env_overrides_map_nested_variables() -> None:
    env = {
        "SPINX_LLM__MODEL": "a",
        "spinx_rag__top_k": "3",
        "SPINX_EMBEDDINGS": "{}",
        "SPINX_DNSE_API_KEY": "secret",
        "SPINX_TOOLS__CALC__TIMEOUT_S": "1",
        "OTHER": "1",
    }
    assert env_overrides(env) == ["embeddings", "llm.model", "rag.top_k"]


async def test_page_image_renders_pdf_pages(client: httpx.AsyncClient, runtime: Runtime) -> None:
    doc_id = "a" * 64
    path = runtime.data_dir / "documents" / f"{doc_id}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as pdf:  # type: ignore[no-untyped-call]
        pdf.new_page().insert_text((72, 72), "Tong cong tai san")
        pdf.new_page()
        pdf.save(path)

    response = await client.get(f"/v1/documents/{doc_id}/pages/2", params={"dpi": 72})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")
    assert (await client.get(f"/v1/documents/{doc_id}/pages/3")).status_code == 404
    assert (await client.get(f"/v1/documents/{'b' * 64}/pages/1")).status_code == 404
    assert (await client.get(f"/v1/documents/{doc_id}/pages/1?dpi=999")).status_code == 422
