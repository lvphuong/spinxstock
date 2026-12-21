"""Analysis report produced by the agent: facts, interpretation and risks are kept apart."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from spinx_contracts.agent import Usage
from spinx_contracts.common import (
    ContractModel,
    DecimalStr,
    DocumentSource,
    PeriodId,
    SourceRef,
    Ticker,
)
from spinx_contracts.text import fold

DISCLAIMER_VI = (
    "Báo cáo được tạo tự động, chỉ phục vụ mục đích nghiên cứu và tham khảo cá nhân, "
    "không phải khuyến nghị mua, bán hay nắm giữ bất kỳ chứng khoán nào. Số liệu có thể "
    "chưa đầy đủ hoặc có sai sót trong quá trình bóc tách; hãy đối chiếu với tài liệu gốc "
    "được trích dẫn trước khi ra quyết định."
)

CitationId = Annotated[str, StringConstraints(pattern=r"^c\d+$")]
#: Ids the analysis task gives its reports (``rpt_`` and 16 hex digits).
REPORT_ID_PATTERN = r"^rpt_[0-9a-f]{16}$"
ReportId = Annotated[str, StringConstraints(pattern=REPORT_ID_PATTERN)]


class QuantityKind(StrEnum):
    """Unit family of a normalised quantity (what the grounding check compares)."""

    MONEY = "money"  # VND
    PER_SHARE = "per_share"  # VND / share
    PERCENT = "percent"  # 12.34 means 12.34 %
    TIMES = "times"
    SHARES = "shares"
    DAYS = "days"
    PLAIN = "plain"  # no unit known: compatible with every kind


class CitedQuantity(ContractModel):
    value: DecimalStr = Field(description="Giá trị chuẩn hoá: tiền theo đồng, tỷ lệ theo %.")
    kind: QuantityKind


class Citation(ContractModel):
    id: CitationId = Field(description="Được tham chiếu trong markdown dưới dạng [^c1].")
    source: SourceRef
    label: str | None = Field(
        default=None, description="Nhãn của giá trị agent đã thấy; null ở báo cáo cũ."
    )
    display: str | None = Field(
        default=None, description="Giá trị đã định dạng agent đã thấy, ví dụ '156.116 tỷ đồng'."
    )
    quantities: list[CitedQuantity] = Field(
        default_factory=list,
        description=(
            "Các đại lượng bước kiểm tra số liệu đã so khớp (đoạn văn: mọi con số in trong "
            "đoạn), để người nhận báo cáo kiểm tra lại được."
        ),
    )
    fact_ids: list[str] = Field(default_factory=list, description="Fact gốc của giá trị, nếu có.")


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


class DataAsOf(ContractModel):
    """The newest data the machine held when the report was written."""

    last_price_date: date | None = Field(
        default=None, description="Phiên giá cuối cùng có trong cache."
    )
    latest_period: PeriodId | None = Field(
        default=None, description="Kỳ BCTC mới nhất có số liệu của mã."
    )


class ReportAuthor(ContractModel):
    """Who shared a team report (set by the team server; null for this machine's reports)."""

    username: str
    display_name: str | None = None


class Report(ContractModel):
    id: str
    ticker: Ticker | None = None
    title: str
    created_at: datetime
    provider: str
    model: str = Field(description="Model đã cấu hình cho lượt chạy.")
    facts: ReportSection = Field(description="(1) Dữ liệu thực tế: chỉ số liệu có trích dẫn.")
    analysis: ReportSection = Field(description="(2) Phân tích / diễn giải.")
    risks_disclaimer: ReportSection = Field(description="(3) Rủi ro và miễn trừ trách nhiệm.")
    citations: list[Citation] = Field(default_factory=list)
    grounding: GroundingCheck
    # Run metadata (all optional: reports saved before these fields existed still load).
    question: str | None = Field(default=None, description="Câu hỏi đầy đủ của người dùng.")
    effort: str | None = Field(default=None, description="Mức effort đã gửi cho model.")
    answered_models: list[str] = Field(
        default_factory=list,
        description="Các model thực sự trả lời, theo thứ tự; khác `model` khi có fallback.",
    )
    usage: Usage | None = Field(default=None, description="Token đã dùng cho cả lượt chạy.")
    data_as_of: DataAsOf | None = None
    scope_document_ids: list[str] = Field(
        default_factory=list,
        description="Tài liệu người dùng giới hạn cho lượt chạy; rỗng = mọi tài liệu của mã.",
    )
    embedding_model_id: str | None = Field(
        default=None, description="model_id embedding dùng cho tìm kiếm tài liệu (RAG)."
    )
    app_version: str | None = None
    author: ReportAuthor | None = Field(
        default=None, description="Người chia sẻ (báo cáo nhóm); null = báo cáo của máy này."
    )


def report_search_text(report: Report) -> str:
    """What a shared report is found by (title, question and the three sections), folded like
    the documents' keyword index."""
    parts = (
        report.title,
        report.question or "",
        report.facts.markdown,
        report.analysis.markdown,
        report.risks_disclaimer.markdown,
    )
    return fold(" ".join(parts))


def cited_document_ids(report: Report) -> list[str]:
    """The documents a report's citations point to (sorted, once each): what a reader needs to
    open them. Computed sources need none (their inputs are facts, shown as a count)."""
    return sorted(
        {c.source.document_id for c in report.citations if isinstance(c.source, DocumentSource)}
    )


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
