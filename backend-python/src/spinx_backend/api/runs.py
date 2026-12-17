"""Run endpoints: create, inspect, cancel and stream events over SSE."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import StreamingResponse

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.agent import RunCreated, RunKind, RunRequest, RunStatus, TaskEvent
from spinx_backend.contracts.common import ErrorCode
from spinx_backend.errors import ApiError
from spinx_backend.providers.factory import resolve_agent
from spinx_backend.tasks.analysis import AnalysisRunner
from spinx_backend.tasks.demo import DemoRunner
from spinx_backend.tasks.manager import Runner

router = APIRouter(prefix="/v1/runs", tags=["runs"])

SSE_RETRY_MS = 1000


@router.post("", response_model=RunCreated, status_code=status.HTTP_202_ACCEPTED)
async def create_run(request: RunRequest, runtime: RuntimeDep) -> RunCreated:
    runner: Runner
    match request.kind:
        case RunKind.DEMO:
            runner = DemoRunner(step_delay_s=runtime.settings.demo_step_delay_s)
        case RunKind.ANALYSIS:
            profile = request.options.agent_profile
            if profile and profile not in runtime.settings.agents:
                raise ApiError(
                    422, ErrorCode.VALIDATION_ERROR, f"Không có cấu hình agent '{profile}'"
                )
            config = resolve_agent(runtime.settings, profile)
            runner = AnalysisRunner(runtime, config, runtime.llm(config.provider))
        case RunKind.INGEST:
            raise ApiError(422, ErrorCode.VALIDATION_ERROR, "Nạp tài liệu qua POST /v1/documents")
    record = runtime.tasks.start(request, runner)
    return RunCreated(task_id=record.task_id)


@router.get("/{task_id}", response_model=RunStatus)
async def get_run(task_id: str, runtime: RuntimeDep) -> RunStatus:
    return runtime.tasks.get(task_id).status()


@router.post("/{task_id}/cancel", response_model=RunStatus)
async def cancel_run(task_id: str, runtime: RuntimeDep) -> RunStatus:
    return await runtime.tasks.cancel(task_id)


@router.get(
    "/{task_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def run_events(
    task_id: str,
    runtime: RuntimeDep,
    last_event_id: Annotated[str | None, Header()] = None,
    after: Annotated[int | None, Query(ge=0)] = None,
) -> StreamingResponse:
    after_seq = _resume_point(last_event_id, after)
    runtime.tasks.get(task_id)  # 404 before the stream starts, not inside it
    stream = runtime.tasks.subscribe(
        task_id, after_seq=after_seq, heartbeat_s=runtime.settings.sse_heartbeat_s
    )
    return StreamingResponse(
        _sse(stream),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _resume_point(last_event_id: str | None, after: int | None) -> int:
    if last_event_id is not None and last_event_id.strip():
        try:
            value = int(last_event_id.strip())
        except ValueError as exc:
            raise ApiError(
                400, ErrorCode.VALIDATION_ERROR, "Last-Event-ID không hợp lệ", detail=last_event_id
            ) from exc
        if value < 0:
            raise ApiError(400, ErrorCode.VALIDATION_ERROR, "Last-Event-ID phải >= 0")
        return value
    return after or 0


def format_sse(event: TaskEvent) -> str:
    data = event.model_dump_json()
    return f"id: {event.seq}\nevent: {event.payload.type}\ndata: {data}\n\n"


async def _sse(stream: AsyncIterator[TaskEvent | None]) -> AsyncIterator[str]:
    yield f"retry: {SSE_RETRY_MS}\n\n"
    async for item in stream:
        yield ": ping\n\n" if item is None else format_sse(item)
