"""Runs (agent analyses, demo) and the streamed event protocol.

Wire format of one SSE message (see docs/ipc-protocol.md)::

    id: <seq>
    event: <payload.type>
    data: <TaskEvent as JSON>

``seq`` starts at 1 and increases by one per task; the stream ends after a terminal event
(``run.completed``, ``run.failed`` or ``run.cancelled``).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, JsonValue

from spinx_contracts.common import ContractModel, ErrorBody, SourceRef, Ticker


class RunKind(StrEnum):
    DEMO = "demo"  # Phase 1 pipe test: synthetic events, no real data
    ANALYSIS = "analysis"  # Phase 3 agent
    INGEST = "ingest"  # document ingest job (OCR + extraction), streamed like a run
    INDEX = "index"  # rebuild the full-text/vector search index of one document


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RunOptions(ContractModel):
    agent_profile: str | None = Field(
        default=None, description="Tên cấu hình agent trong settings."
    )
    document_ids: list[str] = Field(default_factory=list)


class RunRequest(ContractModel):
    kind: RunKind
    ticker: Ticker | None = None
    question: str = Field(min_length=1, max_length=4000)
    options: RunOptions = Field(default_factory=RunOptions)


class RunCreated(ContractModel):
    task_id: str


class Usage(ContractModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)


class RunStatus(ContractModel):
    task_id: str
    kind: RunKind
    state: RunState
    created_at: datetime
    finished_at: datetime | None = None
    last_seq: int = Field(ge=0)
    error: ErrorBody | None = None


# --------------------------------------------------------------------------------------------
# Event payloads (discriminated by ``type``)
# --------------------------------------------------------------------------------------------


class StepKind(StrEnum):
    PLANNING = "planning"
    TOOL = "tool"
    ANSWER = "answer"
    VALIDATION = "validation"
    SYNC = "sync"  # copying the ticker's data from the team server (signed in only)


class StepOutcome(StrEnum):
    OK = "ok"
    ERROR = "error"


class ArtifactKind(StrEnum):
    TABLE = "table"
    CHART = "chart"
    REPORT = "report"
    DOCUMENT = "document"  # an ingested document; artifact_id = document id


class RunStartedPayload(ContractModel):
    type: Literal["run.started"] = "run.started"
    kind: RunKind
    ticker: Ticker | None = None
    provider: str | None = None
    model: str | None = None


class StepStartedPayload(ContractModel):
    type: Literal["step.started"] = "step.started"
    step_id: str
    step_kind: StepKind
    title: str


class StepCompletedPayload(ContractModel):
    type: Literal["step.completed"] = "step.completed"
    step_id: str
    outcome: StepOutcome
    duration_ms: int = Field(ge=0)


class ThinkingSummaryPayload(ContractModel):
    type: Literal["thinking.summary"] = "thinking.summary"
    step_id: str
    text: str


class ToolCallPayload(ContractModel):
    type: Literal["tool.call"] = "tool.call"
    step_id: str
    call_id: str
    tool_name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class ToolResultPayload(ContractModel):
    type: Literal["tool.result"] = "tool.result"
    step_id: str
    call_id: str
    tool_name: str
    outcome: StepOutcome
    duration_ms: int = Field(ge=0)
    summary: str
    sources: list[SourceRef] = Field(default_factory=list)
    error: ErrorBody | None = None


class MessageDeltaPayload(ContractModel):
    type: Literal["message.delta"] = "message.delta"
    text: str
    message_id: str | None = Field(
        default=None,
        description="Gom các đoạn của cùng một lượt trả lời (step_id của lượt đó).",
    )


class ArtifactCreatedPayload(ContractModel):
    type: Literal["artifact.created"] = "artifact.created"
    artifact_id: str
    artifact_kind: ArtifactKind
    title: str


class JobProgressPayload(ContractModel):
    type: Literal["job.progress"] = "job.progress"
    stage: str
    current: int = Field(ge=0)
    total: int | None = Field(default=None, ge=0)
    message: str | None = None


class RunCompletedPayload(ContractModel):
    type: Literal["run.completed"] = "run.completed"
    usage: Usage = Field(default_factory=Usage)
    report_id: str | None = None


class RunFailedPayload(ContractModel):
    type: Literal["run.failed"] = "run.failed"
    error: ErrorBody


class RunCancelledPayload(ContractModel):
    type: Literal["run.cancelled"] = "run.cancelled"
    reason: str


EventPayload = Annotated[
    RunStartedPayload
    | StepStartedPayload
    | StepCompletedPayload
    | ThinkingSummaryPayload
    | ToolCallPayload
    | ToolResultPayload
    | MessageDeltaPayload
    | ArtifactCreatedPayload
    | JobProgressPayload
    | RunCompletedPayload
    | RunFailedPayload
    | RunCancelledPayload,
    Field(discriminator="type"),
]

TERMINAL_EVENT_TYPES: frozenset[str] = frozenset({"run.completed", "run.failed", "run.cancelled"})


class TaskEvent(ContractModel):
    task_id: str
    seq: int = Field(ge=1)
    ts: datetime
    payload: EventPayload


# --------------------------------------------------------------------------------------------
# Webview channel messages (produced by the Rust core, never by Python)
# --------------------------------------------------------------------------------------------


class StreamEventMessage(ContractModel):
    """A backend event forwarded unchanged by Rust to the webview."""

    kind: Literal["event"] = "event"
    event: TaskEvent


class StreamErrorMessage(ContractModel):
    """Rust lost the event stream and could not resume it."""

    kind: Literal["stream_error"] = "stream_error"
    error: ErrorBody


UiStreamMessage = Annotated[
    StreamEventMessage | StreamErrorMessage,
    Field(discriminator="kind"),
]
