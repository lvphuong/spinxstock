"""The analysis agent end to end over HTTP, with a scripted LLM and the Excel sample BCTC."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from spinx_backend.providers.llm.base import LLMRequest, Role, TextPart
from spinx_backend.runtime import Runtime
from tests.fakes import ScriptedLLM, text_turn, tool_result_json, tool_turn
from tests.test_api import parse_sse
from tests.test_api_data import FakeProvider, _ingest
from tests.test_doc_excel import _workbook


def _report(facts: str, analysis: str = "Tài sản tăng trưởng ổn định.") -> str:
    return (
        f"## 1. Dữ liệu thực tế\n{facts}\n\n## 2. Phân tích\n{analysis}\n\n"
        "## 3. Rủi ro\nChưa có dữ liệu về nợ tiềm tàng."
    )


def _total_assets(request: LLMRequest) -> str:
    """The cell the model was shown for total assets, e.g. '1,50 tỷ đồng [^c5]'."""
    data = tool_result_json(request, "get_financial_statement")
    row = next(r for r in data["rows"] if r["code"] == "BS.TOTAL_ASSETS")
    return str(row["values"]["2025FY"])


async def _setup(client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path) -> None:
    runtime.market_provider = FakeProvider()
    await _ingest(client, _workbook(tmp_path / "ABC_BCTC_2025.xlsx", one_sheet=False))


async def _run(client: httpx.AsyncClient, question: str = "Sức khỏe tài chính ABC?") -> list[Any]:
    response = await client.post(
        "/v1/runs", json={"kind": "analysis", "ticker": "ABC", "question": question}
    )
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    return parse_sse((await client.get(f"/v1/runs/{task_id}/events")).text)


async def test_agent_writes_a_grounded_report(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    await _setup(client, runtime, tmp_path)
    llm = ScriptedLLM(
        [
            tool_turn(
                ("list_documents", {}),
                ("get_financial_statement", {"statement": "balance_sheet", "max_periods": 2}),
                ("get_metrics", {"categories": ["profitability", "valuation"]}),
                ("search_documents", {"query": "tổng cộng tài sản"}),
            ),
            tool_turn(
                ("calc", {"expression": "c1 / 2", "label": "Nửa tổng tài sản", "unit": "đồng"})
            ),
            text_turn(
                lambda r: _report(
                    f"- Tổng tài sản 2025FY: {_total_assets(r)}.\n"
                    f"- Một nửa: {tool_result_json(r, 'calc')['result']}."
                )
            ),
        ]
    )
    runtime.llm_providers["anthropic"] = llm
    events = await _run(client)
    types = [e["event"] for e in events]
    assert types[0] == "run.started"
    assert types[-1] == "run.completed", events[-1]
    assert types.count("tool.call") == 5
    tool_results = [e["data"]["payload"] for e in events if e["event"] == "tool.result"]
    assert all(r["outcome"] == "ok" for r in tool_results), tool_results
    statement = next(r for r in tool_results if r["tool_name"] == "get_financial_statement")
    assert statement["sources"]
    assert statement["sources"][0]["kind"] == "document"
    search = next(r for r in tool_results if r["tool_name"] == "search_documents")
    assert "1 đoạn" in search["summary"] or "đoạn" in search["summary"]
    assert "thinking.summary" in types
    assert "message.delta" in types
    deltas = [e["data"]["payload"] for e in events if e["event"] == "message.delta"]
    assert all(d["message_id"] for d in deltas)

    completed = events[-1]["data"]["payload"]
    assert completed["usage"]["input_tokens"] == 400
    assert completed["usage"]["cache_read_input_tokens"] == 50
    report_id = completed["report_id"]
    artifact = next(e for e in events if e["event"] == "artifact.created")
    assert artifact["data"]["payload"]["artifact_id"] == report_id

    report = (await client.get(f"/v1/reports/{report_id}")).json()
    assert report["grounding"]["passed"], report["grounding"]
    assert report["grounding"]["checked_numbers"] == 2
    assert report["ticker"] == "ABC"
    assert report["provider"] == "anthropic"
    assert "Tổng tài sản" in report["facts"]["markdown"]
    assert "không phải khuyến nghị" in report["risks_disclaimer"]["markdown"]
    kinds = {c["source"]["kind"] for c in report["citations"]}
    assert kinds == {"document", "computed"}
    # each citation keeps what the model was shown and what the check compared, so a reader on
    # another machine can re-check the report without this run's in-memory registry
    for citation in report["citations"]:
        assert citation["label"]
        assert citation["display"]
        assert citation["quantities"]
    fact_citation = next(c for c in report["citations"] if c["source"]["kind"] == "document")
    assert fact_citation["fact_ids"]
    assert {"value": "1500000000", "kind": "money"} in fact_citation["quantities"]
    # run metadata
    assert report["question"] == "Sức khỏe tài chính ABC?"
    assert report["answered_models"] == [report["model"]]
    assert report["effort"] == runtime.settings.llm.effort
    assert report["usage"] == completed["usage"]
    last_bar = runtime.database().latest_prices("ABC", 1)[0]  # cached by get_metrics (valuation)
    assert report["data_as_of"] == {
        "last_price_date": last_bar.date.isoformat(),
        "latest_period": "2025FY",
    }
    assert report["scope_document_ids"] == []
    assert report["embedding_model_id"]  # the fake embedding provider's model_id
    assert report["app_version"]
    assert report["author"] is None

    listing = (await client.get("/v1/reports", params={"ticker": "ABC"})).json()
    assert [r["id"] for r in listing] == [report_id]
    assert listing[0]["grounding_passed"] is True

    first = llm.requests[0]
    assert first.tools
    assert {t.name for t in first.tools} >= {"calc", "search_documents"}
    assert first.messages[0].role is Role.USER
    assert "Câu hỏi: Sức khỏe tài chính ABC?" in first.messages[0].parts[0].text  # type: ignore[union-attr]
    assert all(r.system == first.system for r in llm.requests)  # unchanged prefix

    assert (await client.delete(f"/v1/reports/{report_id}")).status_code == 204
    assert (await client.get(f"/v1/reports/{report_id}")).status_code == 404


async def test_unmatched_number_gets_one_repair_turn(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    await _setup(client, runtime, tmp_path)
    llm = ScriptedLLM(
        [
            tool_turn(("get_financial_statement", {"statement": "balance_sheet"})),
            text_turn(lambda r: _report("- Tổng tài sản: 9,99 tỷ đồng [^c1].")),
            text_turn(lambda r: _report(f"- Tổng tài sản: {_total_assets(r)}.")),
        ]
    )
    runtime.llm_providers["anthropic"] = llm
    events = await _run(client)
    assert events[-1]["event"] == "run.completed", events[-1]
    repair = llm.requests[2].messages[-1]
    assert repair.role is Role.USER
    repair_text = repair.parts[0]
    assert isinstance(repair_text, TextPart)
    assert "9,99 tỷ đồng" in repair_text.text
    report_id = events[-1]["data"]["payload"]["report_id"]
    report = (await client.get(f"/v1/reports/{report_id}")).json()
    assert report["grounding"]["passed"]
    validations = [
        e["data"]["payload"]
        for e in events
        if e["event"] == "step.completed" and e["data"]["payload"]["outcome"] == "error"
    ]
    assert len(validations) == 1  # the first check failed, the second passed


async def test_report_that_stays_ungrounded_is_saved_with_a_warning(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    await _setup(client, runtime, tmp_path)
    invented = _report("- Lợi nhuận năm 2025 đạt 777 tỷ đồng.")
    runtime.llm_providers["anthropic"] = ScriptedLLM(
        [text_turn(lambda r: invented), text_turn(lambda r: invented)]
    )
    events = await _run(client)
    assert events[-1]["event"] == "run.completed", events[-1]
    report = (await client.get(f"/v1/reports/{events[-1]['data']['payload']['report_id']}")).json()
    assert not report["grounding"]["passed"]
    assert report["grounding"]["unmatched"] == [
        "“777 tỷ đồng” (Dữ liệu thực tế): không có trong dữ liệu đã truy xuất"
    ]
    assert report["facts"]["markdown"].startswith("> ⚠ Kiểm tra tự động")


async def test_invalid_tool_input_is_returned_to_the_model(
    client: httpx.AsyncClient, runtime: Runtime, tmp_path: Path
) -> None:
    await _setup(client, runtime, tmp_path)
    seen: dict[str, str] = {}

    def answer(request: LLMRequest) -> str:
        last = request.messages[-1].parts
        seen.update({p.call_id: p.content for p in last if hasattr(p, "content")})  # type: ignore[union-attr]
        return _report("Chưa có dữ liệu.")

    runtime.llm_providers["anthropic"] = ScriptedLLM(
        [
            tool_turn(
                ("get_financial_statement", {"statement": "bogus"}),
                ("calc", {"expression": "__import__('os')", "label": "abc", "unit": "%"}),
                ("no_such_tool", {}),
            ),
            text_turn(answer),
        ]
    )
    events = await _run(client)
    assert events[-1]["event"] == "run.completed", events[-1]
    results = [e["data"]["payload"] for e in events if e["event"] == "tool.result"]
    assert [r["outcome"] for r in results] == ["error", "error", "error"]
    contents = list(seen.values())
    assert '"error":"INVALID_INPUT"' in contents[0]
    assert '"error":"TOOL_ERROR"' in contents[1]
    assert "UNKNOWN_TOOL" in contents[2]


async def test_provider_failure_fails_the_run(client: httpx.AsyncClient, runtime: Runtime) -> None:
    from spinx_backend.providers.llm.base import LLMProviderError

    def boom(request: LLMRequest) -> list[Any]:
        raise LLMProviderError("Anthropic đang giới hạn tần suất; thử lại sau.", retryable=True)

    runtime.llm_providers["anthropic"] = ScriptedLLM([boom])
    events = await _run(client)
    assert events[-1]["event"] == "run.failed"
    error = events[-1]["data"]["payload"]["error"]
    assert error["code"] == "PROVIDER_UNAVAILABLE"
    assert error["retryable"] is True
