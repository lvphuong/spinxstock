"""Financial metrics computed by the analytics engine (pandas/NumPy), never by the LLM.

Every metric names its formula and the facts it was computed from (``ComputedSource``), so the
UI and the agent can trace a ratio back to the printed cells of the source documents.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from spinx_backend.contracts.common import (
    ContractModel,
    DecimalStr,
    PeriodId,
    SourceRef,
    Ticker,
    VerificationStatus,
)
from spinx_backend.contracts.financials import Unit


class MetricCategory(StrEnum):
    GROWTH = "growth"
    PROFITABILITY = "profitability"
    EFFICIENCY = "efficiency"
    LEVERAGE = "leverage"
    LIQUIDITY = "liquidity"
    CASH_FLOW = "cash_flow"
    PER_SHARE = "per_share"
    VALUATION = "valuation"
    BANK = "bank"


class Metric(ContractModel):
    id: str
    ticker: Ticker
    metric_id: str = Field(description="Mã công thức, ví dụ 'profitability.roe'.")
    label_vi: str
    category: MetricCategory
    period: PeriodId
    period_end: dt.date | None = None
    value: DecimalStr | None = Field(description="null khi status = missing.")
    unit: Unit
    status: VerificationStatus = Field(
        description=(
            "verified: mọi đầu vào đã kiểm chứng; unverified: có đầu vào chưa được đẳng thức "
            "nào xác nhận; missing: thiếu đầu vào (hiển thị 'Chưa có dữ liệu')."
        )
    )
    formula: str = Field(
        description="Công thức dạng chữ, ví dụ 'LNST cổ đông mẹ / VCSH bình quân'."
    )
    sources: list[SourceRef] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _missing_iff_null(self) -> Self:
        if (self.value is None) != (self.status is VerificationStatus.MISSING):
            msg = "value phải là null khi và chỉ khi status = 'missing'"
            raise ValueError(msg)
        return self


class MetricSet(ContractModel):
    ticker: Ticker
    as_of: dt.datetime
    metrics: list[Metric] = Field(default_factory=list)
