from __future__ import annotations

import asyncio

import pytest

from spinx_backend.contracts.agent import (
    MessageDeltaPayload,
    RunCompletedPayload,
    RunKind,
    RunRequest,
    TaskEvent,
)
from spinx_backend.contracts.common import ErrorCode
from spinx_backend.errors import ApiError
from spinx_backend.tasks.manager import RunOutcome, TaskContext, TaskManager


class _Runner:
    provider: str | None = "test"
    model: str | None = "m"

    def __init__(self, *, fail: Exception | None = None, wait: asyncio.Event | None = None):
        self._fail = fail
        self._wait = wait

    async def run(self, ctx: TaskContext) -> RunOutcome:
        await ctx.emit(MessageDeltaPayload(text="a"))
        if self._wait is not None:
            await self._wait.wait()
        if self._fail is not None:
            raise self._fail
        return RunOutcome()


def _request() -> RunRequest:
    return RunRequest(kind=RunKind.DEMO, question="q")


async def _collect(manager: TaskManager, task_id: str, after: int = 0) -> list[TaskEvent]:
    return [
        e async for e in manager.subscribe(task_id, after_seq=after) if isinstance(e, TaskEvent)
    ]


async def test_lifecycle_events_are_owned_by_manager() -> None:
    manager = TaskManager()
    record = manager.start(_request(), _Runner())
    events = await _collect(manager, record.task_id)
    assert [e.payload.type for e in events] == ["run.started", "message.delta", "run.completed"]
    started = events[0].payload
    assert started.type == "run.started"
    assert (started.provider, started.model) == ("test", "m")


async def test_runner_exception_becomes_run_failed() -> None:
    manager = TaskManager()
    record = manager.start(_request(), _Runner(fail=ValueError("boom")))
    events = await _collect(manager, record.task_id)
    last = events[-1].payload
    assert last.type == "run.failed"
    assert last.error.code is ErrorCode.INTERNAL
    assert "boom" in (last.error.detail or "")


async def test_api_error_keeps_its_code() -> None:
    manager = TaskManager()
    failure = ApiError(503, ErrorCode.PROVIDER_UNAVAILABLE, "down", retryable=True)
    record = manager.start(_request(), _Runner(fail=failure))
    events = await _collect(manager, record.task_id)
    last = events[-1].payload
    assert last.type == "run.failed"
    assert last.error.code is ErrorCode.PROVIDER_UNAVAILABLE
    assert last.error.retryable


async def test_runner_cannot_emit_terminal_event() -> None:
    class Bad(_Runner):
        async def run(self, ctx: TaskContext) -> RunOutcome:
            await ctx.emit(RunCompletedPayload())
            return RunOutcome()

    manager = TaskManager()
    record = manager.start(_request(), Bad())
    events = await _collect(manager, record.task_id)
    assert [e.payload.type for e in events] == ["run.started", "run.failed"]


async def test_subscriber_gets_heartbeats_while_idle() -> None:
    manager = TaskManager()
    gate = asyncio.Event()
    record = manager.start(_request(), _Runner(wait=gate))
    items: list[TaskEvent | None] = []

    async def consume() -> None:
        async for item in manager.subscribe(record.task_id, heartbeat_s=0.02):
            items.append(item)

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0.15)
    gate.set()
    await asyncio.wait_for(consumer, timeout=2)
    assert None in items
    events = [i for i in items if i is not None]
    assert events[-1].payload.type == "run.completed"


async def test_shutdown_cancels_running_tasks() -> None:
    manager = TaskManager()
    record = manager.start(_request(), _Runner(wait=asyncio.Event()))
    await asyncio.sleep(0.01)
    await manager.shutdown()
    events = await _collect(manager, record.task_id)
    assert events[-1].payload.type == "run.cancelled"
    assert events[-1].payload.reason == "backend_shutdown"


async def test_get_unknown_raises_not_found() -> None:
    with pytest.raises(ApiError) as info:
        TaskManager().get("missing")
    assert info.value.body.code is ErrorCode.NOT_FOUND
