"""Phase 1 demo runner: synthetic events that exercise the whole UI → Rust → Python → UI pipe.

Everything it emits is labelled DEMO and carries no market data, so it can never be mistaken for
an analysis.
"""

from __future__ import annotations

import asyncio
import time
import uuid

from spinx_backend.contracts.agent import (
    MessageDeltaPayload,
    StepCompletedPayload,
    StepKind,
    StepOutcome,
    StepStartedPayload,
    ThinkingSummaryPayload,
    ToolCallPayload,
    ToolResultPayload,
)
from spinx_backend.contracts.common import ComputedSource
from spinx_backend.contracts.report import DISCLAIMER_VI
from spinx_backend.tasks.manager import RunOutcome, TaskContext

DEMO_LABEL = "DEMO — không phải dữ liệu thật"

_ANSWER = (
    f"**[{DEMO_LABEL}]** Đây là luồng chạy thử Giai đoạn 1 để kiểm tra kênh stream giữa "
    "giao diện, lõi Rust và backend Python. Chưa có dữ liệu thị trường hay BCTC nào được đọc, "
    "nên mọi chỉ tiêu tài chính ở đây đều là: Chưa có dữ liệu.\n\n"
    f"_{DISCLAIMER_VI}_"
)


class DemoRunner:
    provider: str | None = "demo"
    model: str | None = None

    def __init__(self, step_delay_s: float = 0.35) -> None:
        self._delay = step_delay_s

    async def _pause(self, factor: float = 1.0) -> None:
        if self._delay > 0:
            await asyncio.sleep(self._delay * factor)

    async def run(self, ctx: TaskContext) -> RunOutcome:
        ticker = ctx.request.ticker or "FPT"

        # Step 1: planning
        plan_id = "step-1"
        t0 = time.monotonic()
        await ctx.emit(
            StepStartedPayload(
                step_id=plan_id, step_kind=StepKind.PLANNING, title="Lập kế hoạch (DEMO)"
            )
        )
        await self._pause()
        await ctx.emit(
            ThinkingSummaryPayload(
                step_id=plan_id,
                text=f"[{DEMO_LABEL}] Kế hoạch: lấy hồ sơ doanh nghiệp {ticker}, rồi trả lời.",
            )
        )
        await ctx.emit(
            StepCompletedPayload(step_id=plan_id, outcome=StepOutcome.OK, duration_ms=_ms(t0))
        )

        # Step 2: one fake tool call
        tool_id = "step-2"
        call_id = f"call_{uuid.uuid4().hex[:8]}"
        t1 = time.monotonic()
        await ctx.emit(
            StepStartedPayload(
                step_id=tool_id, step_kind=StepKind.TOOL, title="Gọi tool get_company_profile"
            )
        )
        await ctx.emit(
            ToolCallPayload(
                step_id=tool_id,
                call_id=call_id,
                tool_name="get_company_profile",
                arguments={"ticker": ticker},
            )
        )
        await self._pause(2)
        await ctx.emit(
            ToolResultPayload(
                step_id=tool_id,
                call_id=call_id,
                tool_name="get_company_profile",
                outcome=StepOutcome.OK,
                duration_ms=_ms(t1),
                summary=f"[{DEMO_LABEL}] Không truy vấn nguồn dữ liệu nào.",
                sources=[
                    ComputedSource(formula_id="demo.noop", description=DEMO_LABEL),
                ],
            )
        )
        await ctx.emit(
            StepCompletedPayload(step_id=tool_id, outcome=StepOutcome.OK, duration_ms=_ms(t1))
        )

        # Step 3: streamed answer
        answer_id = "step-3"
        t2 = time.monotonic()
        await ctx.emit(
            StepStartedPayload(step_id=answer_id, step_kind=StepKind.ANSWER, title="Trả lời")
        )
        for chunk in _chunks(_ANSWER, size=48):
            await ctx.emit(MessageDeltaPayload(text=chunk))
            await self._pause(0.15)
        await ctx.emit(
            StepCompletedPayload(step_id=answer_id, outcome=StepOutcome.OK, duration_ms=_ms(t2))
        )
        return RunOutcome()


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def _chunks(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]
