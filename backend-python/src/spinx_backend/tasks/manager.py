"""Registry of long-running tasks (agent runs now, ingest jobs later) and their event streams.

Each task keeps an in-memory replay buffer of :class:`TaskEvent`. Subscribers read from any
sequence number, so a client that reconnects with ``Last-Event-ID`` sees no gaps and no duplicates.
The manager, not the runner, owns the lifecycle events: it emits ``run.started`` and exactly one
terminal event (``run.completed`` / ``run.failed`` / ``run.cancelled``).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

import structlog

from spinx_backend.contracts.agent import (
    TERMINAL_EVENT_TYPES,
    EventPayload,
    RunCancelledPayload,
    RunCompletedPayload,
    RunFailedPayload,
    RunKind,
    RunRequest,
    RunStartedPayload,
    RunState,
    RunStatus,
    TaskEvent,
    Usage,
)
from spinx_backend.contracts.common import ErrorBody, ErrorCode
from spinx_backend.errors import ApiError

log = structlog.stdlib.get_logger(__name__)

MAX_EVENTS_PER_TASK = 20_000


@dataclass(frozen=True, slots=True)
class RunOutcome:
    usage: Usage = field(default_factory=Usage)
    report_id: str | None = None


class TaskContext(Protocol):
    @property
    def task_id(self) -> str: ...

    @property
    def request(self) -> RunRequest: ...

    async def emit(self, payload: EventPayload) -> TaskEvent: ...


class Runner(Protocol):
    """Work executed inside a task. Raise to fail; cancellation arrives as CancelledError."""

    @property
    def provider(self) -> str | None: ...

    @property
    def model(self) -> str | None: ...

    async def run(self, ctx: TaskContext) -> RunOutcome: ...


class EventBufferOverflowError(RuntimeError):
    pass


@dataclass(slots=True)
class TaskRecord:
    task_id: str
    request: RunRequest
    created_at: datetime
    state: RunState = RunState.QUEUED
    finished_at: datetime | None = None
    finished_monotonic: float | None = None
    error: ErrorBody | None = None
    events: list[TaskEvent] = field(default_factory=list)
    closed: bool = False
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task[None] | None = None
    cancel_reason: str | None = None

    @property
    def kind(self) -> RunKind:
        return self.request.kind

    def status(self) -> RunStatus:
        return RunStatus(
            task_id=self.task_id,
            kind=self.kind,
            state=self.state,
            created_at=self.created_at,
            finished_at=self.finished_at,
            last_seq=len(self.events),
            error=self.error,
        )


class _Context:
    def __init__(self, manager: TaskManager, record: TaskRecord) -> None:
        self._manager = manager
        self._record = record

    @property
    def task_id(self) -> str:
        return self._record.task_id

    @property
    def request(self) -> RunRequest:
        return self._record.request

    async def emit(self, payload: EventPayload) -> TaskEvent:
        if payload.type in TERMINAL_EVENT_TYPES:
            msg = "Runner không được tự phát event kết thúc; TaskManager quản lý vòng đời"
            raise ValueError(msg)
        return await self._manager._append(self._record, payload)


class TaskManager:
    def __init__(
        self,
        *,
        retention_s: float = 3600.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._tasks: dict[str, TaskRecord] = {}
        self._retention_s = retention_s
        self._clock = clock

    # ---------------------------------------------------------------- lifecycle

    def start(self, request: RunRequest, runner: Runner) -> TaskRecord:
        self._purge_expired()
        record = TaskRecord(task_id=uuid.uuid4().hex, request=request, created_at=self._clock())
        self._tasks[record.task_id] = record
        record.task = asyncio.create_task(
            self._drive(record, runner), name=f"task-{record.task_id}"
        )
        log.info("task_created", task_id=record.task_id, kind=request.kind.value)
        return record

    async def _drive(self, record: TaskRecord, runner: Runner) -> None:
        structlog.contextvars.bind_contextvars(task_id=record.task_id)
        started = time.monotonic()
        record.state = RunState.RUNNING
        terminal: EventPayload
        try:
            await self._append(
                record,
                RunStartedPayload(
                    kind=record.kind,
                    ticker=record.request.ticker,
                    provider=runner.provider,
                    model=runner.model,
                ),
            )
            outcome = await runner.run(_Context(self, record))
            record.state = RunState.COMPLETED
            terminal = RunCompletedPayload(usage=outcome.usage, report_id=outcome.report_id)
        except asyncio.CancelledError:
            record.state = RunState.CANCELLED
            terminal = RunCancelledPayload(reason=record.cancel_reason or "cancelled")
        except ApiError as exc:
            record.state = RunState.FAILED
            record.error = exc.body
            terminal = RunFailedPayload(error=exc.body)
        except Exception as exc:
            log.exception("task_failed")
            record.state = RunState.FAILED
            record.error = ErrorBody(
                code=ErrorCode.INTERNAL,
                message="Tác vụ gặp lỗi không mong muốn",
                detail=f"{type(exc).__name__}: {exc}",
            )
            terminal = RunFailedPayload(error=record.error)
        record.finished_at = self._clock()
        record.finished_monotonic = time.monotonic()
        await self._append(record, terminal, force=True)
        async with record.cond:
            record.closed = True
            record.cond.notify_all()
        log.info(
            "task_finished",
            state=record.state.value,
            duration_ms=int((time.monotonic() - started) * 1000),
            events=len(record.events),
        )
        structlog.contextvars.unbind_contextvars("task_id")

    async def _append(
        self, record: TaskRecord, payload: EventPayload, *, force: bool = False
    ) -> TaskEvent:
        async with record.cond:
            if record.closed:
                msg = f"Task {record.task_id} đã kết thúc"
                raise RuntimeError(msg)
            if len(record.events) >= MAX_EVENTS_PER_TASK and not force:
                raise EventBufferOverflowError(f"Vượt quá {MAX_EVENTS_PER_TASK} event")
            event = TaskEvent(
                task_id=record.task_id,
                seq=len(record.events) + 1,
                ts=self._clock(),
                payload=payload,
            )
            record.events.append(event)
            record.cond.notify_all()
        log.debug("task_event", seq=event.seq, type=payload.type)
        return event

    # ---------------------------------------------------------------- queries & control

    def get(self, task_id: str) -> TaskRecord:
        record = self._tasks.get(task_id)
        if record is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy tác vụ", detail=task_id)
        return record

    async def cancel(self, task_id: str, reason: str = "user_cancelled") -> RunStatus:
        record = self.get(task_id)
        if record.closed or record.task is None or record.task.done():
            raise ApiError(409, ErrorCode.TASK_FINISHED, "Tác vụ đã kết thúc", detail=task_id)
        record.cancel_reason = reason
        record.task.cancel()
        # Wait until the terminal event is recorded so the returned status is final.
        await asyncio.wait({record.task}, timeout=5.0)
        return record.status()

    async def subscribe(
        self,
        task_id: str,
        *,
        after_seq: int = 0,
        heartbeat_s: float | None = None,
    ) -> AsyncIterator[TaskEvent | None]:
        """Yield events with ``seq > after_seq``; ``None`` marks an idle heartbeat tick.

        Ends after the terminal event has been yielded.
        """
        record = self.get(task_id)
        index = max(0, after_seq)
        while True:
            async with record.cond:
                if len(record.events) <= index and not record.closed:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(record.cond.wait(), timeout=heartbeat_s)
                batch = record.events[index:]
                closed = record.closed
            if not batch:
                if closed:
                    return
                yield None
                continue
            for event in batch:
                yield event
            index += len(batch)
            if closed and index >= len(record.events):
                return

    async def shutdown(self) -> None:
        running = [r.task for r in self._tasks.values() if r.task is not None and not r.task.done()]
        for record in self._tasks.values():
            if record.task is not None and not record.task.done():
                record.cancel_reason = "backend_shutdown"
                record.task.cancel()
        if running:
            await asyncio.wait(running, timeout=5.0)

    def _purge_expired(self) -> None:
        now = time.monotonic()
        expired = [
            task_id
            for task_id, record in self._tasks.items()
            if record.finished_monotonic is not None
            and now - record.finished_monotonic > self._retention_s
        ]
        for task_id in expired:
            del self._tasks[task_id]
