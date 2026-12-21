"""The analysis agent: a manual tool-use loop over a provider-neutral LLM.

One run = model turns and tool calls until the model writes its final report, then the grounding
check. A report that fails the check (or lacks the 3-section structure) gets one repair turn; if
it still fails it is saved with the problems listed, so nothing unverified is shown as verified.
Every tool call is logged with its arguments, duration and outcome.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import time
import uuid
from typing import TYPE_CHECKING

import structlog

from spinx_backend import __version__
from spinx_backend.agent.citations import CitationRegistry, cited_ids
from spinx_backend.agent.grounding import (
    Sections,
    check_grounding,
    repair_prompt,
    split_sections,
)
from spinx_backend.agent.prompt import SYSTEM_PROMPT, first_message
from spinx_backend.agent.tools import Tool, ToolContext, enabled_tools, run_tool
from spinx_backend.errors import ApiError
from spinx_backend.providers.factory import AgentConfig
from spinx_backend.providers.llm.base import (
    ChatMessage,
    LLMProvider,
    LLMProviderError,
    LLMRefusalError,
    LLMRequest,
    Role,
    TextDelta,
    TextPart,
    ThinkingSummary,
    ToolResultPart,
    ToolUsePart,
    TurnCompleted,
    UsageReport,
)
from spinx_backend.storage.db import Database
from spinx_backend.tasks.manager import RunOutcome, TaskContext
from spinx_backend.team.reports import queue_report_share
from spinx_backend.team.sync import ensure_ticker
from spinx_contracts.agent import (
    ArtifactCreatedPayload,
    ArtifactKind,
    MessageDeltaPayload,
    RunRequest,
    StepCompletedPayload,
    StepKind,
    StepOutcome,
    StepStartedPayload,
    ThinkingSummaryPayload,
    ToolCallPayload,
    ToolResultPayload,
    Usage,
)
from spinx_contracts.common import ErrorBody, ErrorCode, Period
from spinx_contracts.report import (
    DISCLAIMER_VI,
    DataAsOf,
    GroundingCheck,
    Report,
    ReportSection,
)

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime

log = structlog.get_logger(__name__)

MAX_REPAIRS = 1
TEAM_SYNC_TIMEOUT_S = 10.0


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


class AnalysisRunner:
    def __init__(self, runtime: Runtime, config: AgentConfig, llm: LLMProvider) -> None:
        self._runtime = runtime
        self._config = config
        self._llm = llm
        self._usage = Usage()
        self._steps = 0
        self._answered_models: list[str] = []

    @property
    def provider(self) -> str | None:
        return self._llm.name

    @property
    def model(self) -> str | None:
        return self._config.model

    def _step_id(self) -> str:
        self._steps += 1
        return f"step-{self._steps}"

    def _add_usage(self, report: UsageReport) -> None:
        u = self._usage
        self._usage = Usage(
            input_tokens=u.input_tokens + report.input_tokens,
            output_tokens=u.output_tokens + report.output_tokens,
            cache_read_input_tokens=u.cache_read_input_tokens + report.cache_read_input_tokens,
            cache_creation_input_tokens=u.cache_creation_input_tokens
            + report.cache_creation_input_tokens,
        )

    async def _model_turn(
        self, ctx: TaskContext, messages: list[ChatMessage], tools: list[Tool], title: str
    ) -> tuple[TurnCompleted, str]:
        step_id = self._step_id()
        started = time.monotonic()
        await ctx.emit(
            StepStartedPayload(step_id=step_id, step_kind=StepKind.PLANNING, title=title)
        )
        request = LLMRequest(
            model=self._config.model,
            system=SYSTEM_PROMPT,
            messages=list(messages),
            tools=[t.spec() for t in tools],
            max_tokens=self._config.max_tokens,
            effort=self._config.effort,
            metadata={"task_id": ctx.task_id},
        )
        text: list[str] = []
        completed: TurnCompleted | None = None
        try:
            async for event in self._llm.stream(request):
                if isinstance(event, TextDelta):
                    text.append(event.text)
                    await ctx.emit(MessageDeltaPayload(text=event.text, message_id=step_id))
                elif isinstance(event, ThinkingSummary):
                    await ctx.emit(ThinkingSummaryPayload(step_id=step_id, text=event.text))
                elif isinstance(event, UsageReport):
                    self._add_usage(event)
                elif isinstance(event, TurnCompleted):
                    completed = event
                    if event.model and event.model not in self._answered_models:
                        self._answered_models.append(event.model)
        except LLMProviderError as exc:
            await ctx.emit(
                StepCompletedPayload(
                    step_id=step_id, outcome=StepOutcome.ERROR, duration_ms=_ms(started)
                )
            )
            if isinstance(exc, LLMRefusalError):
                raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
            raise ApiError(
                503 if exc.retryable else 502,
                ErrorCode.PROVIDER_UNAVAILABLE,
                str(exc),
                retryable=exc.retryable,
            ) from exc
        await ctx.emit(
            StepCompletedPayload(step_id=step_id, outcome=StepOutcome.OK, duration_ms=_ms(started))
        )
        if completed is None:
            raise ApiError(502, ErrorCode.PROVIDER_UNAVAILABLE, "Model ngắt giữa chừng.")
        return completed, "".join(text)

    async def _call_tools(
        self, ctx: TaskContext, calls: list[ToolUsePart], tools: list[Tool], tctx: ToolContext
    ) -> list[ToolResultPart]:
        by_name = {t.name: t for t in tools}
        results: list[ToolResultPart] = []
        for call in calls:
            step_id = self._step_id()
            started = time.monotonic()
            await ctx.emit(
                StepStartedPayload(
                    step_id=step_id, step_kind=StepKind.TOOL, title=f"Gọi công cụ {call.name}"
                )
            )
            await ctx.emit(
                ToolCallPayload(
                    step_id=step_id,
                    call_id=call.call_id,
                    tool_name=call.name,
                    arguments=dict(call.arguments),
                )
            )
            tool = by_name.get(call.name)
            if tool is None:
                content = f'{{"error":"UNKNOWN_TOOL","message":"Không có công cụ {call.name}."}}'
                output_summary, is_error, sources = "Công cụ không tồn tại", True, []
            else:
                output = await run_tool(tool, tctx, call.arguments)
                content, output_summary = output.content, output.summary
                is_error, sources = output.is_error, output.sources
            duration = _ms(started)
            log.info(
                "agent_tool_call",
                task_id=ctx.task_id,
                tool=call.name,
                arguments=dict(call.arguments),
                duration_ms=duration,
                is_error=is_error,
                summary=output_summary,
                citations=len(tctx.registry),
            )
            outcome = StepOutcome.ERROR if is_error else StepOutcome.OK
            await ctx.emit(
                ToolResultPayload(
                    step_id=step_id,
                    call_id=call.call_id,
                    tool_name=call.name,
                    outcome=outcome,
                    duration_ms=duration,
                    summary=output_summary,
                    sources=sources,
                    error=ErrorBody(code=ErrorCode.VALIDATION_ERROR, message=output_summary)
                    if is_error
                    else None,
                )
            )
            await ctx.emit(
                StepCompletedPayload(step_id=step_id, outcome=outcome, duration_ms=duration)
            )
            results.append(ToolResultPart(call.call_id, content, is_error))
        return results

    async def _validate(
        self, ctx: TaskContext, text: str, registry: CitationRegistry
    ) -> tuple[Sections | None, GroundingCheck | None]:
        step_id = self._step_id()
        started = time.monotonic()
        await ctx.emit(
            StepStartedPayload(
                step_id=step_id,
                step_kind=StepKind.VALIDATION,
                title="Kiểm tra số liệu và trích dẫn",
            )
        )
        sections = split_sections(text)
        check = check_grounding(sections, registry) if sections else None
        ok = check is not None and check.passed
        summary = (
            "Thiếu cấu trúc 3 mục"
            if sections is None
            else f"{check.checked_numbers} con số, {len(check.unmatched)} chưa khớp"
            if check
            else ""
        )
        await ctx.emit(ThinkingSummaryPayload(step_id=step_id, text=summary))
        await ctx.emit(
            StepCompletedPayload(
                step_id=step_id,
                outcome=StepOutcome.OK if ok else StepOutcome.ERROR,
                duration_ms=_ms(started),
            )
        )
        log.info("agent_grounding", task_id=ctx.task_id, summary=summary, passed=ok)
        return sections, check

    async def _team_sync(self, ctx: TaskContext, ticker: str | None) -> None:
        """Signed in to a team server: copy the ticker's data first, for at most
        TEAM_SYNC_TIMEOUT_S. Whatever happens, the run goes on with the local data."""
        team = self._runtime.team()
        if team is None or ticker is None:
            return
        step_id = self._step_id()
        started = time.monotonic()
        await ctx.emit(
            StepStartedPayload(
                step_id=step_id, step_kind=StepKind.SYNC, title="Đồng bộ dữ liệu nhóm"
            )
        )
        ok = False
        try:
            result = await asyncio.wait_for(ensure_ticker(team, ticker), TEAM_SYNC_TIMEOUT_S)
        except TimeoutError:
            summary = "Máy chủ nhóm trả lời chậm; dùng dữ liệu trên máy."
        else:
            ok = result.message is None
            if result.message:
                summary = f"{result.message} Dùng dữ liệu trên máy."
            elif result.skipped:
                summary = "Vừa đồng bộ gần đây."
            else:
                summary = f"{result.imported} tài liệu mới, {result.updated} tài liệu cập nhật"
        await ctx.emit(ThinkingSummaryPayload(step_id=step_id, text=summary))
        await ctx.emit(
            StepCompletedPayload(
                step_id=step_id,
                outcome=StepOutcome.OK if ok else StepOutcome.ERROR,
                duration_ms=_ms(started),
            )
        )

    async def run(self, ctx: TaskContext) -> RunOutcome:
        request = ctx.request
        ticker = request.ticker
        await self._team_sync(ctx, ticker)
        registry = CitationRegistry()
        tools = enabled_tools(self._runtime)
        tctx = ToolContext(
            runtime=self._runtime,
            registry=registry,
            ticker=ticker,
            document_ids=list(request.options.document_ids),
        )
        market_configured = self._runtime.provider().configured
        messages: list[ChatMessage] = [
            ChatMessage(
                Role.USER,
                [
                    TextPart(
                        first_message(
                            question=request.question,
                            ticker=ticker,
                            today=dt.date.today(),
                            document_ids=list(request.options.document_ids),
                            market_configured=market_configured,
                        )
                    )
                ],
            )
        ]
        repairs = 0
        final_text = ""
        sections: Sections | None = None
        check: GroundingCheck | None = None
        for turn in range(1, self._config.max_turns + 1):
            completed, text = await self._model_turn(
                ctx, messages, tools, "Phân tích" if turn == 1 else f"Phân tích (lượt {turn})"
            )
            messages.append(completed.assistant_message)
            calls = [p for p in completed.assistant_message.parts if isinstance(p, ToolUsePart)]
            if completed.stop_reason == "max_tokens":
                raise ApiError(
                    502,
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    "Model dừng vì chạm giới hạn max_tokens; tăng llm.max_tokens trong cài đặt.",
                )
            if calls:
                results = await self._call_tools(ctx, calls, tools, tctx)
                messages.append(ChatMessage(Role.USER, results))
                continue
            final_text = text.strip()
            sections, check = await self._validate(ctx, final_text, registry)
            if (sections is not None and check is not None and check.passed) or (
                repairs >= MAX_REPAIRS
            ):
                break
            repairs += 1
            messages.append(
                ChatMessage(Role.USER, [TextPart(repair_prompt(check, sections is not None))])
            )
        else:
            raise ApiError(
                502,
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Agent chưa xong sau {self._config.max_turns} lượt; hãy thu hẹp câu hỏi.",
            )
        report = self._build_report(request.question, ticker, final_text, sections, check, registry)
        report = Report.model_validate({**report.model_dump(), **self._run_metadata(request)})
        self._runtime.database().save_report(report)
        queue_report_share(self._runtime, report.id)  # signed in with auto-share on only
        await ctx.emit(
            ArtifactCreatedPayload(
                artifact_id=report.id, artifact_kind=ArtifactKind.REPORT, title=report.title
            )
        )
        log.info(
            "agent_report_saved",
            task_id=ctx.task_id,
            report_id=report.id,
            citations=len(report.citations),
            grounding_passed=report.grounding.passed,
            unmatched=len(report.grounding.unmatched),
        )
        return RunOutcome(usage=self._usage, report_id=report.id)

    def _build_report(
        self,
        question: str,
        ticker: str | None,
        text: str,
        sections: Sections | None,
        check: GroundingCheck | None,
        registry: CitationRegistry,
    ) -> Report:
        if sections is None:
            sections = Sections(facts="", analysis=text, risks="")
            check = GroundingCheck(
                checked_numbers=check.checked_numbers if check else 0,
                unmatched=["Báo cáo không theo cấu trúc 3 mục; chưa kiểm tra được số liệu."],
                passed=False,
            )
        assert check is not None
        facts = sections.facts
        if not check.passed:
            facts = (
                f"> ⚠ Kiểm tra tự động: {len(check.unmatched)} con số/trích dẫn chưa khớp nguồn "
                "(xem danh sách ở cuối báo cáo). Hãy đối chiếu trước khi sử dụng.\n\n" + facts
            )
        risks = f"{sections.risks}\n\n---\n\n_{DISCLAIMER_VI}_".strip()
        title_question = question if len(question) <= 80 else question[:77] + "..."
        return Report(
            id=f"rpt_{uuid.uuid4().hex[:16]}",
            ticker=ticker,
            title=f"{ticker + ': ' if ticker else ''}{title_question}",
            created_at=dt.datetime.now(dt.UTC),
            provider=self._llm.name,
            model=self._config.model,
            facts=ReportSection(markdown=facts),
            analysis=ReportSection(markdown=sections.analysis),
            risks_disclaimer=ReportSection(markdown=risks),
            citations=registry.citations(cited_ids(text)),
            grounding=check,
        )

    def _run_metadata(self, request: RunRequest) -> dict[str, object]:
        """What a reader of the report (possibly on another machine) needs to judge it."""
        embeddings = self._runtime.embeddings()
        return {
            "question": request.question,
            "effort": self._config.effort,
            "answered_models": list(self._answered_models),
            "usage": self._usage,
            "data_as_of": data_as_of(self._runtime.database(), request.ticker),
            "scope_document_ids": list(request.options.document_ids),
            "embedding_model_id": embeddings.model_id if embeddings else None,
            "app_version": __version__,
        }


def data_as_of(db: Database, ticker: str | None) -> DataAsOf | None:
    """The newest price session and statement period stored for ``ticker`` (no network)."""
    if ticker is None:
        return None
    bars = db.latest_prices(ticker, 1)
    periods = db.fact_periods(ticker)
    latest = max(periods, key=lambda p: Period.parse(p).end_order) if periods else None
    return DataAsOf(last_price_date=bars[0].date if bars else None, latest_period=latest)
