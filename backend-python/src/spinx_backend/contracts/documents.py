"""Uploaded documents (BCTC, annual reports, AGM resolutions) and their ingestion state."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from spinx_backend.contracts.common import ContractModel, ErrorBody, PeriodId, Sha256Hex, Ticker
from spinx_backend.contracts.financials import AccountingRegime, AuditStatus, ReportScope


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
    uploaded_at: datetime
    error: ErrorBody | None = None
