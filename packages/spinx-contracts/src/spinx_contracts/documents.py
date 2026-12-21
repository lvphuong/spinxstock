"""Uploaded documents (BCTC, annual reports, AGM resolutions) and their ingestion state."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from spinx_contracts.common import ContractModel, ErrorBody, PeriodId, Sha256Hex, Ticker
from spinx_contracts.financials import (
    AccountingRegime,
    AuditStatus,
    FinancialFact,
    ReportScope,
)


class DocumentType(StrEnum):
    BCTC_QUARTERLY = "bctc_quarterly"
    BCTC_SEMIANNUAL = "bctc_semiannual"
    BCTC_ANNUAL = "bctc_annual"
    ANNUAL_REPORT = "annual_report"  # báo cáo thường niên
    AGM_RESOLUTION = "agm_resolution"  # nghị quyết / tài liệu ĐHĐCĐ
    OTHER = "other"


class IngestStatus(StrEnum):
    PENDING = "pending"
    PARSING = "parsing"
    EXTRACTING = "extracting"
    INDEXING = "indexing"
    DONE = "done"
    NEEDS_REVIEW = "needs_review"  # extracted, but some tables failed validation
    FAILED = "failed"


class PageQuality(StrEnum):
    TEXT_OK = "text_ok"  # usable Unicode text layer
    FONT_LEGACY = "font_legacy"  # TCVN3/VNI or broken ToUnicode map: text is garbled
    SCANNED = "scanned"  # image only, needs OCR
    EMPTY = "empty"


#: Version of the extraction pipeline that produced a document's facts (``DocumentMeta.
#: extractor_version``). Bump it whenever reading, classification, table parsing, period
#: resolution, line mapping, scaling or validation can change the facts of an existing file;
#: backend-python's ``tests/test_extractor_version.py`` fails until the version and its
#: fingerprint are updated. A higher version replaces a lower one when syncing with the team
#: server (ADR 0011), which therefore refuses versions above the one it was built with.
EXTRACTOR_VERSION = 1


class PageQualitySummary(ContractModel):
    text_ok: int = Field(default=0, ge=0)
    font_legacy: int = Field(default=0, ge=0)
    scanned: int = Field(default=0, ge=0)
    empty: int = Field(default=0, ge=0)


class DocumentMeta(ContractModel):
    id: Sha256Hex
    file_name: str
    mime_type: str
    size_bytes: int = Field(ge=0)
    page_count: int | None = Field(default=None, ge=0)
    doc_type: DocumentType = DocumentType.OTHER
    ticker: Ticker | None = None
    period: PeriodId | None = None
    scope: ReportScope | None = None
    audit_status: AuditStatus = AuditStatus.UNKNOWN
    regime: AccountingRegime = AccountingRegime.UNKNOWN
    ingest_status: IngestStatus = IngestStatus.PENDING
    page_quality: PageQualitySummary = Field(default_factory=PageQualitySummary)
    extractor_version: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Phiên bản bộ bóc tách đã tạo số liệu của tài liệu; null = nạp trước khi có trường "
            "này. Bản cao hơn thay bản thấp hơn khi đồng bộ với máy chủ nhóm."
        ),
    )
    uploaded_at: datetime
    error: ErrorBody | None = None


class DocumentOrigin(StrEnum):
    LOCAL = "local"  # ingested on this machine
    TEAM = "team"  # copied from the team server (facts and chunks; the file may follow later)


class DocumentIngestRequest(ContractModel):
    """Ingest a local file (the Rust core passes the path the user picked)."""

    path: str = Field(min_length=1, description="Đường dẫn tuyệt đối tới file PDF/Excel.")
    ticker: Ticker | None = Field(
        default=None, description="Mã cổ phiếu; bỏ trống thì đoán từ tên file."
    )
    full_scan: bool = Field(
        default=False, description="Đọc hết tài liệu thay vì dừng sau các bảng BCTC."
    )


class DocumentIndexStatus(ContractModel):
    """Full-text search index of one document (Phase 3 RAG)."""

    chunks: int = Field(ge=0, description="Số đoạn văn đã chia; 0 = chưa có chỉ mục.")
    vectors: int = Field(ge=0, description="Số đoạn đã có vector của model embedding hiện tại.")
    embedding_model: str | None = Field(
        default=None, description="model_id embedding hiện tại; null = chỉ tìm theo từ khoá."
    )


class DocumentListItem(ContractModel):
    meta: DocumentMeta
    index: DocumentIndexStatus
    fact_count: int = Field(ge=0)
    origin: DocumentOrigin = DocumentOrigin.LOCAL
    contributed_by: str | None = Field(
        default=None, description="Người tải tài liệu lên máy chủ nhóm (khi origin = team)."
    )
    has_original: bool = Field(
        default=True, description="Máy này có file gốc (cần để xem trang và tạo lại chỉ mục)."
    )


class DocumentDetail(ContractModel):
    meta: DocumentMeta
    index: DocumentIndexStatus
    origin: DocumentOrigin = DocumentOrigin.LOCAL
    contributed_by: str | None = None
    has_original: bool = True
    warnings: list[str] = Field(default_factory=list)
    facts: list[FinancialFact] = Field(default_factory=list)
