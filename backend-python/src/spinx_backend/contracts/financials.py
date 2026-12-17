"""Standardised financial-statement facts.

Every number the analytics engine or the agent uses is a :class:`FinancialFact` with at least one
:data:`SourceRef`. The canonical line-item taxonomy (``canonical_code``) is defined in Phase 2;
this module fixes only its shape.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from spinx_backend.contracts.common import (
    ContractModel,
    DecimalStr,
    PeriodId,
    SourceRef,
    Ticker,
    VerificationStatus,
)


class AccountingRegime(StrEnum):
    """Which template family a statement follows; drives line-item mapping."""

    TT200_2014 = "TT200_2014"  # doanh nghiệp, kỳ trước 2026
    TT99_2025 = "TT99_2025"  # doanh nghiệp, năm tài chính bắt đầu từ 01/01/2026
    BANK_SBV = "BANK_SBV"  # tổ chức tín dụng, mẫu của NHNN
    SECURITIES_TT334 = "SECURITIES_TT334"  # công ty chứng khoán
    INSURANCE = "INSURANCE"
    UNKNOWN = "UNKNOWN"


class StatementType(StrEnum):
    BALANCE_SHEET = "balance_sheet"  # BCĐKT / Báo cáo tình hình tài chính (TT99)
    INCOME_STATEMENT = "income_statement"
    CASH_FLOW = "cash_flow"
    EQUITY_CHANGES = "equity_changes"
    OFF_BALANCE_SHEET = "off_balance_sheet"  # chỉ tiêu ngoài bảng (ngân hàng)
    NOTES = "notes"  # thuyết minh


class CashFlowMethod(StrEnum):
    DIRECT = "direct"
    INDIRECT = "indirect"


class ReportScope(StrEnum):
    CONSOLIDATED = "consolidated"  # hợp nhất
    SEPARATE = "separate"  # riêng lẻ / công ty mẹ


class AuditStatus(StrEnum):
    AUDITED = "audited"  # đã kiểm toán
    REVIEWED = "reviewed"  # đã soát xét (bán niên)
    UNAUDITED = "unaudited"  # chưa kiểm toán (thường là BCTC quý)
    UNKNOWN = "unknown"


class Unit(StrEnum):
    VND = "VND"
    VND_PER_SHARE = "VND/share"
    SHARES = "shares"
    PERCENT = "percent"
    RATIO = "ratio"
    TIMES = "times"
    DAYS = "days"


CanonicalCode = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Z]+(\.[A-Z0-9_]+)+$"),
    Field(description="Mã chỉ tiêu chuẩn hoá của app, ví dụ BS.TOTAL_ASSETS, IS.NET_REVENUE."),
]


class LineItem(ContractModel):
    canonical_code: CanonicalCode
    label_vi: str = Field(description="Tên chỉ tiêu như in trên báo cáo.")
    source_code: str | None = Field(default=None, description="Mã số in trên BCTC (VD: 270, 440).")
    parent_code: CanonicalCode | None = None


class FinancialFact(ContractModel):
    id: str
    ticker: Ticker
    period: PeriodId
    period_end: date | None = None
    statement_type: StatementType
    scope: ReportScope
    regime: AccountingRegime
    line_item: LineItem
    value: DecimalStr | None = Field(description="null khi status = missing.")
    unit: Unit
    original_unit: str | None = Field(default=None, description="Đơn vị gốc, VD 'triệu đồng'.")
    original_text: str | None = Field(default=None, description="Chuỗi gốc, VD '(1.234.567)'.")
    status: VerificationStatus
    sources: list[SourceRef] = Field(default_factory=list)
    validation_notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _missing_iff_null(self) -> Self:
        if (self.value is None) != (self.status is VerificationStatus.MISSING):
            msg = "value phải là null khi và chỉ khi status = 'missing'"
            raise ValueError(msg)
        if self.value is not None and not self.sources:
            msg = "Mọi số liệu có giá trị phải kèm ít nhất một nguồn (sources)"
            raise ValueError(msg)
        return self


class FinancialStatement(ContractModel):
    ticker: Ticker
    period: PeriodId
    statement_type: StatementType
    scope: ReportScope
    regime: AccountingRegime
    audit_status: AuditStatus = AuditStatus.UNKNOWN
    cash_flow_method: CashFlowMethod | None = None
    facts: list[FinancialFact] = Field(default_factory=list)


class FinancialsView(ContractModel):
    """The chosen fact per (line, period) across all ingested documents of one ticker."""

    ticker: Ticker
    scope: ReportScope
    facts: list[FinancialFact] = Field(default_factory=list)
