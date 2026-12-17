from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from tests.conftest import TOKEN


def parse_sse(body: str) -> list[dict[str, Any]]:
    """Parse an SSE body into a list of {id, event, data} dicts (comments/retry skipped)."""
    events: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        fields: dict[str, Any] = {}
        for line in block.splitlines():
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(": ")
            fields[name] = value
        if "data" in fields:
            fields["data"] = json.loads(fields["data"])
            events.append(fields)
    return events


async def _start_demo(client: httpx.AsyncClient) -> str:
    response = await client.post(
        "/v1/runs", json={"kind": "demo", "question": "Thử", "ticker": "FPT"}
    )
    assert response.status_code == 202, response.text
    task_id: str = response.json()["task_id"]
    return task_id


class TestAuth:
    async def test_missing_token_is_rejected(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/v1/health", headers={"Authorization": ""})
        assert response.status_code == 401
        assert response.json()["code"] == "AUTH_INVALID"

    async def test_wrong_token_is_rejected(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/v1/health", headers={"Authorization": "Bearer nope"})
        assert response.status_code == 401

    async def test_protocol_mismatch(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/v1/health", headers={"X-Spinx-Protocol": "99"})
        assert response.status_code == 400
        assert response.json()["code"] == "PROTOCOL_MISMATCH"

    async def test_docs_disabled_in_sidecar_mode(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/docs")).status_code == 404


async def test_health(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["protocol"] == 1
    assert "demo" in body["capabilities"]["run_kinds"]


async def test_validation_error_shape(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/runs", json={"kind": "demo", "question": ""})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_analysis_rejects_unknown_agent_profile(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/v1/runs",
        json={"kind": "analysis", "question": "FPT?", "options": {"agent_profile": "nope"}},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_unknown_task_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/runs/does-not-exist/events")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


class TestRunStream:
    async def test_demo_run_streams_ordered_events(self, client: httpx.AsyncClient) -> None:
        task_id = await _start_demo(client)
        response = await client.get(f"/v1/runs/{task_id}/events")
        assert response.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(response.text)

        seqs = [int(e["id"]) for e in events]
        assert seqs == list(range(1, len(seqs) + 1))
        types = [e["event"] for e in events]
        assert types[0] == "run.started"
        assert types[-1] == "run.completed"
        assert "tool.call" in types
        assert "tool.result" in types
        assert all(e["data"]["payload"]["type"] == e["event"] for e in events)
        assert all(e["data"]["task_id"] == task_id for e in events)

        text = "".join(
            e["data"]["payload"]["text"] for e in events if e["event"] == "message.delta"
        )
        assert "DEMO" in text
        assert "Chưa có dữ liệu" in text

        status = (await client.get(f"/v1/runs/{task_id}")).json()
        assert status["state"] == "completed"
        assert status["last_seq"] == len(events)

    async def test_resume_with_last_event_id(self, client: httpx.AsyncClient) -> None:
        task_id = await _start_demo(client)
        full = parse_sse((await client.get(f"/v1/runs/{task_id}/events")).text)
        resumed = parse_sse(
            (await client.get(f"/v1/runs/{task_id}/events", headers={"Last-Event-ID": "3"})).text
        )
        assert [int(e["id"]) for e in resumed] == [int(e["id"]) for e in full[3:]]

    async def test_invalid_last_event_id(self, client: httpx.AsyncClient) -> None:
        task_id = await _start_demo(client)
        response = await client.get(f"/v1/runs/{task_id}/events", headers={"Last-Event-ID": "abc"})
        assert response.status_code == 400

    async def test_cancel(self, client: httpx.AsyncClient, runtime: Any) -> None:
        runtime.settings.demo_step_delay_s = 0.5
        task_id = await _start_demo(client)
        await asyncio.sleep(0.05)
        cancelled = await client.post(f"/v1/runs/{task_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == "cancelled"

        events = parse_sse((await client.get(f"/v1/runs/{task_id}/events")).text)
        assert events[-1]["event"] == "run.cancelled"
        assert events[-1]["data"]["payload"]["reason"] == "user_cancelled"

        again = await client.post(f"/v1/runs/{task_id}/cancel")
        assert again.status_code == 409
        assert again.json()["code"] == "TASK_FINISHED"


async def test_shutdown_calls_runtime_hook(client: httpx.AsyncClient, runtime: Any) -> None:
    reasons: list[str] = []
    runtime.request_shutdown = reasons.append
    response = await client.post("/v1/shutdown")
    assert response.status_code == 202
    assert reasons == ["api_shutdown"]


def test_token_fixture_is_long_enough() -> None:
    assert len(TOKEN) >= 32
