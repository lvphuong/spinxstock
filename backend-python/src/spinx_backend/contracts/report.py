"""Analysis report produced by the agent: facts, interpretation and risks are kept apart."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from spinx_backend.contracts.common import ContractModel, SourceRef, Ticker

DISCLAIMER_VI = (
    "Báo cáo được tạo tự động, chỉ phục vụ mục đích nghiên cứu và tham khảo cá nhân, "
    "không phải khuyến nghị mua, bán hay nắm giữ bất kỳ chứng khoán nào. Số liệu có thể "
    "chưa đầy đủ hoặc có sai sót trong quá trình bóc tách; hãy đối chiếu với tài liệu gốc "
    "được trích dẫn trước khi ra quyết định."
)

CitationId = Annotated[str, StringConstraints(pattern=r"^c\d+$")]


class Citation(ContractModel):
    id: CitationId = Field(description="Được tham chiếu trong markdown dưới dạng [^c1].")
    source: SourceRef


class ReportTable(ContractModel):
    id: str
    title: str
    columns: list[str]
    rows: list[list[str | None]] = Field(description="null hiển thị là 'Chưa có dữ liệu'.")
    citation_ids: list[CitationId] = Field(default_factory=list)


class ReportSection(ContractModel):
    markdown: str
    tables: list[ReportTable] = Field(default_factory=list)


class GroundingCheck(ContractModel):
    """Result of matching every number in the report against tool outputs."""

    checked_numbers: int = Field(ge=0)
    unmatched: list[str] = Field(default_factory=list)
    passed: bool


class Report(ContractModel):
    id: str
    ticker: Ticker | None = None
    title: str
    created_at: datetime
    provider: str
    model: str
    facts: ReportSection = Field(description="(1) Dữ liệu thực tế: chỉ số liệu có trích dẫn.")
    analysis: ReportSection = Field(description="(2) Phân tích / diễn giải.")
    risks_disclaimer: ReportSection = Field(description="(3) Rủi ro và miễn trừ trách nhiệm.")
    citations: list[Citation] = Field(default_factory=list)
    grounding: GroundingCheck


class ReportSummary(ContractModel):
    id: str
    ticker: Ticker | None = None
    title: str
    created_at: datetime
    provider: str
    model: str
    grounding_passed: bool
    citation_count: int = Field(ge=0)

    @classmethod
    def of(cls, report: Report) -> ReportSummary:
        return cls(
            id=report.id,
            ticker=report.ticker,
            title=report.title,
            created_at=report.created_at,
            provider=report.provider,
            model=report.model,
            grounding_passed=report.grounding.passed,
            citation_count=len(report.citations),
        )
