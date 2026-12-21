"""Contracts of the team server API (``/api/v1``), shared by the server and the sidecar's client.

The team server is optional (ADR 0011): nothing here is used while the app runs on its own.

Requests are strict (``extra="forbid"``): the server rejects a field it does not know. Replies are
lenient (``extra="ignore"``): a server may add a field within the same protocol version without
breaking older clients. A change that older clients cannot ignore raises :data:`TEAM_PROTOCOL`.
Errors use :class:`spinx_contracts.common.ErrorBody`, like the sidecar.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from pydantic import ConfigDict, Field, JsonValue, SecretStr, model_validator

from spinx_contracts.common import ContractModel, PeriodId, Sha256Hex, Ticker
from spinx_contracts.documents import DocumentMeta, DocumentType
from spinx_contracts.financials import FinancialFact
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD
from spinx_contracts.report import Report, ReportAuthor

#: Version of the team server API. Every request except ``GET /meta`` sends it in
#: :data:`PROTOCOL_HEADER`; the server refuses any other value.
TEAM_PROTOCOL = 1
PROTOCOL_HEADER = "X-Spinx-Team-Protocol"
#: The app version (``0.1.0``) of the client, checked against ``min_client_version``.
CLIENT_VERSION_HEADER = "X-Spinx-Client-Version"

#: Upper bounds shared by the server (validation) and the client (batching).
MAX_CHECK_BATCH = 200
MAX_FACTS = 20_000
MAX_CHUNKS = 50_000
MAX_VECTOR_DIM = 4_096
MAX_OCR_PAGES_PER_REQUEST = 200
MAX_MARKET_ROWS = 5_000  # sessions per upload (20 years of trading days)
MAX_MARKET_DAYS = 3_700  # calendar days per read
MAX_REPORT_DOCUMENTS = MAX_CHECK_BATCH  # documents one shared report may cite
MAX_REPORT_LIST = 500
MAX_SEARCH_HITS = 30
MAX_SEARCH_FILTER = 50  # tickers, document types or periods in one search
#: An embedding model's name as the app writes it (``api:voyage/voyage-4@1024``,
#: ``local:ollama/bge-m3``). Printable ASCII only: members send it, admins read it in a terminal.
MODEL_ID_PATTERN = r"^[A-Za-z0-9:/@._+-]{1,200}$"


class TeamReply(ContractModel):
    """Base of every server reply: unknown fields are ignored, see the module docstring."""

    model_config = ConfigDict(extra="ignore")


class TeamRole(StrEnum):
    ADMIN = "admin"  # member, and may withdraw what others shared
    MEMBER = "member"  # read, upload, share, withdraw own content
    READER = "reader"  # read only


class TeamFeatures(TeamReply):
    share_market_data: bool = Field(
        description="Máy chủ nhận và phát dữ liệu giá/khối ngoại do thành viên đóng góp."
    )
    vector_models: list[str] = Field(
        default_factory=list, description="Các model embedding máy chủ có vector."
    )
    search: bool = Field(default=False, description="Có POST /search (tìm toàn kho).")
    embedding_model: str | None = Field(
        default=None,
        description="Model embedding máy chủ tự chạy (tuỳ chọn): máy chủ tự nhúng câu tìm kiếm "
        "và tạo vector cho các đoạn văn chưa có vector của model này.",
    )


class TeamLimits(TeamReply):
    max_file_mb: int = Field(ge=1, description="Cỡ tối đa một file tài liệu tải lên.")
    max_body_mb: int = Field(ge=1, description="Cỡ tối đa body của các request khác.")
    max_bulk_mb: int = Field(
        default=64, ge=1, description="Cỡ tối đa một lần gửi số liệu, chunk, vector, trang OCR."
    )


class TeamServerInfo(TeamReply):
    """``GET /api/v1/meta``: what a client checks before signing in. No sign-in needed."""

    name: str
    server_version: str
    protocol: int
    min_client_version: str
    features: TeamFeatures
    limits: TeamLimits


class TeamUser(TeamReply):
    id: str
    username: str
    display_name: str | None = None
    role: TeamRole


class LoginRequest(ContractModel):
    """``POST /api/v1/auth/login``. The password is used once and never stored by the client."""

    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=1024)
    device_name: str = Field(
        min_length=1, max_length=100, description="Tên máy, để người dùng nhận ra phiên đăng nhập."
    )


class LoginResponse(TeamReply):
    token: str = Field(description="Device token 'spx_…'; chỉ trả một lần, máy chủ chỉ lưu hash.")
    expires_at: datetime = Field(description="Hết hạn trượt: mỗi lần dùng lại được gia hạn.")
    user: TeamUser


class TeamSession(TeamReply):
    """``GET /api/v1/me``: who the token belongs to."""

    user: TeamUser
    device_name: str
    expires_at: datetime


# --------------------------------------------------------------------------------------------
# Documents: the original file, its fact set, its search chunks (+ vectors) and its OCR pages.
# A document is identified by the SHA-256 of its file and never changes; derived data is keyed by
# the version of the code that produced it (``extractor_version``, ``chunker_version``).
# --------------------------------------------------------------------------------------------


class TeamDocument(TeamReply):
    """What the server holds for one document."""

    meta: DocumentMeta = Field(description="Meta do người tải lên gửi; id = sha256 của file.")
    has_file: bool = Field(description="Máy chủ đã có file gốc.")
    fact_set_version: int | None = Field(
        default=None, description="extractor_version mới nhất trên máy chủ; null = chưa có số liệu."
    )
    chunker_version: int | None = Field(default=None, description="null = chưa có chỉ mục.")
    chunk_count: int = Field(default=0, ge=0)
    chunk_set_sha256: Sha256Hex | None = Field(
        default=None, description="chunk_set_digest của bộ đoạn văn máy chủ đang giữ."
    )
    vector_models: list[str] = Field(default_factory=list)
    ocr_pages: int = Field(default=0, ge=0, description="Số trang OCR đã chia sẻ.")
    uploaded_by: str = Field(description="Tên hiển thị (hoặc tên đăng nhập) người tải lên.")
    uploaded_at: datetime


class DocumentCheckRequest(ContractModel):
    """``POST /documents/check``: which of these documents the server already has."""

    sha256: list[Sha256Hex] = Field(min_length=1, max_length=MAX_CHECK_BATCH)


class DocumentCheckResponse(TeamReply):
    documents: list[TeamDocument] = Field(description="Chỉ những tài liệu máy chủ đã có.")


class DocumentUpload(ContractModel):
    """``PUT /documents/{sha256}``: register a document. The first upload wins; repeating it is a
    no-op. The file follows with ``PUT /documents/{sha256}/file``."""

    meta: DocumentMeta


class PutResult(TeamReply):
    created: bool = Field(description="false = máy chủ đã có, giữ bản đầu tiên.")
    detail: str | None = None


class FactSetUpload(ContractModel):
    """``PUT /documents/{sha256}/fact-sets/{extractor_version}``. Every fact must come from this
    document: its id starts with the first 12 hex digits of the hash and every document source
    names this hash."""

    facts: list[FinancialFact] = Field(max_length=MAX_FACTS)
    warnings: list[str] = Field(default_factory=list, max_length=500)


class FactSetDownload(TeamReply):
    """``GET /documents/{sha256}/fact-sets/latest``."""

    extractor_version: int = Field(ge=1)
    facts: list[FinancialFact]
    warnings: list[str] = Field(default_factory=list)
    uploaded_by: str
    uploaded_at: datetime


class TeamChunk(ContractModel):
    seq: int = Field(ge=0)
    page: int = Field(ge=1)
    printed_page: str | None = Field(default=None, max_length=20)
    heading: str | None = Field(default=None, max_length=500)
    text: str = Field(min_length=1, max_length=20_000)


def chunk_set_digest(chunks: Iterable[TeamChunk]) -> str:
    """SHA-256 (hex) of a chunk set's content in ``seq`` order. Two members may chunk one
    document differently (other settings), so vectors are accepted only for the exact chunk set
    they were computed from."""
    digest = hashlib.sha256()
    for c in sorted(chunks, key=lambda c: c.seq):
        row = [c.seq, c.page, c.printed_page, c.heading, c.text]
        digest.update(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


class ChunkSetUpload(ContractModel):
    """``PUT /documents/{sha256}/chunks``: the full-text chunks of a document (one set per
    document; a higher ``chunker_version`` replaces the stored set, with its vectors)."""

    chunker_version: int = Field(ge=1)
    params: dict[str, JsonValue] = Field(
        default_factory=dict, description="chunk_chars, max_pages, pages_read…"
    )
    chunks: list[TeamChunk] = Field(min_length=1, max_length=MAX_CHUNKS)


class VectorItem(ContractModel):
    seq: int = Field(ge=0)
    data: str = Field(description="base64 của float32 little-endian, dài dim × 4 byte.")


class VectorSetUpload(ContractModel):
    """``PUT /documents/{sha256}/vectors``: embeddings of the stored chunk set, one model at a time.
    Accepted only for the chunk set the server holds (same version and content); the first vector
    of a chunk wins."""

    chunker_version: int = Field(ge=1)
    chunk_set_sha256: Sha256Hex = Field(description="chunk_set_digest của bộ đoạn văn đã nhúng.")
    model_id: str = Field(pattern=MODEL_ID_PATTERN)
    dim: int = Field(ge=1, le=MAX_VECTOR_DIM)
    vectors: list[VectorItem] = Field(min_length=1, max_length=MAX_CHUNKS)


class ChunkSetDownload(TeamReply):
    """``GET /documents/{sha256}/chunks?model_id=``: the chunk set, with the vectors of
    ``model_id`` when the server has them (``vectors`` empty otherwise)."""

    chunker_version: int
    chunk_set_sha256: Sha256Hex | None = None
    params: dict[str, JsonValue] = Field(default_factory=dict)
    chunks: list[TeamChunk]
    model_id: str | None = None
    dim: int | None = None
    vectors: list[VectorItem] = Field(default_factory=list)


class OcrPage(ContractModel):
    """One OCR'd page, as the client's page cache stores it (``data`` is opaque to the server)."""

    page: int = Field(ge=1)
    engine: str = Field(min_length=1, max_length=100)
    data: dict[str, JsonValue]


class PageSetUpload(ContractModel):
    """``PUT /documents/{sha256}/pages``: OCR results, so another member re-extracting the
    document does not have to OCR it again. The first result per (page, engine) wins."""

    pages: list[OcrPage] = Field(min_length=1, max_length=MAX_OCR_PAGES_PER_REQUEST)


class PageSetDownload(TeamReply):
    """``GET /documents/{sha256}/pages?start=&end=``."""

    pages: list[OcrPage]


# --------------------------------------------------------------------------------------------
# Market data members fetched with their own provider key (DNSE): end-of-day prices, foreign
# trading, company profiles. Sessions are final data and never change: per (ticker, provider,
# date) the first upload wins, and a later one with other values is logged for the admin. A
# profile changes over time: the most recently fetched one wins.
# --------------------------------------------------------------------------------------------


class MarketBarsUpload(ContractModel):
    """``POST /market/{ticker}/eod``. Every bar is of this ticker and cites the provider it came
    from (one ``ApiSource``). Sessions not final yet (before 15:30 Vietnam time) are skipped."""

    bars: list[PriceBarEOD] = Field(min_length=1, max_length=MAX_MARKET_ROWS)


class MarketBarsDownload(TeamReply):
    """``GET /market/{ticker}/eod?provider=&start=&end=``: the sessions the server has, by date."""

    bars: list[PriceBarEOD]


class ForeignUpload(ContractModel):
    """``POST /market/{ticker}/foreign``, with the same rules as :class:`MarketBarsUpload`."""

    days: list[ForeignTradingDay] = Field(min_length=1, max_length=MAX_MARKET_ROWS)


class ForeignDownload(TeamReply):
    """``GET /market/{ticker}/foreign?provider=&start=&end=``."""

    days: list[ForeignTradingDay]


class MarketUploadResult(TeamReply):
    accepted: int = Field(ge=0, description="Phiên mới được lưu.")
    unchanged: int = Field(ge=0, description="Máy chủ đã có, cùng giá trị.")
    conflicts: int = Field(
        ge=0, description="Máy chủ đã có với giá trị khác: giữ bản đầu, ghi vào market_conflicts."
    )
    skipped: int = Field(ge=0, description="Phiên chưa chốt (trước 15:30 giờ Việt Nam).")


class ProfileUpload(ContractModel):
    """``PUT /market/{ticker}/profile``: replaces the stored profile when fetched later."""

    profile: CompanyProfile
    fetched_at: datetime = Field(description="Lúc lấy từ nhà cung cấp (có múi giờ).")


class ProfileDownload(TeamReply):
    """``GET /market/{ticker}/profile`` (404 when the server has none)."""

    profile: CompanyProfile
    fetched_at: datetime


# --------------------------------------------------------------------------------------------
# Analysis reports members chose to share. A report never changes once shared: its author (or an
# admin) may withdraw it, and to correct it shares a new one. Every document its citations point
# to must be on the server first, so whoever opens the report can open its sources.
# --------------------------------------------------------------------------------------------


class ReportShare(ContractModel):
    """``POST /reports``. Sharing the same report again is a no-op; the author, set by the
    server from the token, is left out (``report.author`` is ignored)."""

    report: Report


class TeamReportSummary(TeamReply):
    id: str
    ticker: Ticker | None = None
    title: str
    created_at: datetime = Field(description="Lúc báo cáo được viết.")
    shared_at: datetime | None = Field(
        default=None, description="Lúc chia sẻ; null = bản lưu trên máy, máy chủ không trả lời."
    )
    provider: str
    model: str
    grounding_passed: bool
    citation_count: int = Field(ge=0)
    author: ReportAuthor


class TeamReportList(TeamReply):
    """``GET /reports?ticker=&author=&since=&limit=``: newest shared first."""

    reports: list[TeamReportSummary]


class TeamReportDownload(TeamReply):
    """``GET /reports/{id}`` (404 once withdrawn): ``report.author`` is the member who shared it."""

    report: Report
    shared_at: datetime


# --------------------------------------------------------------------------------------------
# Search over every member's documents. Keyword search runs on the folded text
# (:func:`spinx_contracts.text.fold`, as in the app); vectors are compared only within one
# embedding model. The two rankings are merged with reciprocal rank fusion, as in the app.
# --------------------------------------------------------------------------------------------


class SearchMatch(StrEnum):
    KEYWORD = "keyword"
    VECTOR = "vector"


class TeamSearchRequest(ContractModel):
    """``POST /search``: hybrid search over every member's documents (keyword on folded text,
    plus cosine similarity when the server has vectors of ``model_id``), merged with RRF."""

    query: str = Field(min_length=2, max_length=300)
    model_id: str | None = Field(
        default=None,
        pattern=MODEL_ID_PATTERN,
        description="Model đã nhúng query_vector; chỉ so với vector cùng model.",
    )
    query_vector: str | None = Field(
        default=None, description="base64 của float32 little-endian: câu tìm kiếm đã nhúng."
    )
    tickers: list[Ticker] = Field(default_factory=list, max_length=MAX_SEARCH_FILTER)
    doc_types: list[DocumentType] = Field(default_factory=list, max_length=MAX_SEARCH_FILTER)
    periods: list[PeriodId] = Field(default_factory=list, max_length=MAX_SEARCH_FILTER)
    k: int = Field(default=8, ge=1, le=MAX_SEARCH_HITS)

    @model_validator(mode="after")
    def _vector_with_model(self) -> TeamSearchRequest:
        if (self.model_id is None) != (self.query_vector is None):
            raise ValueError("model_id và query_vector phải đi cùng nhau")
        return self


class TeamSearchHit(TeamReply):
    document_id: Sha256Hex
    file_name: str
    ticker: str | None = None
    doc_type: DocumentType
    period: str | None = None
    seq: int
    page: int
    printed_page: str | None = None
    heading: str | None = None
    text: str
    score: float
    matched_by: list[SearchMatch]
    uploaded_by: str | None = Field(default=None, description="Người đưa tài liệu lên.")


class TeamSearchResult(TeamReply):
    hits: list[TeamSearchHit]
    vector_model: str | None = Field(
        default=None, description="Model của phần tìm theo nghĩa; trống: chỉ tìm theo từ khoá."
    )
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------------
# Sidecar ↔ app: the team server as the desktop app sees it. Login and logout go through the
# Rust core only (it stores the token); the webview gets a TeamStatus, never the token.
# --------------------------------------------------------------------------------------------


class TeamState(StrEnum):
    OFF = "off"  # not signed in: the app runs on its own
    ONLINE = "online"
    OFFLINE = "offline"  # signed in, the server does not answer: local data only
    EXPIRED = "expired"  # the server refused the token (revoked, expired, account disabled)
    INCOMPATIBLE = "incompatible"  # other protocol, or the app is older than the server allows


class TeamStatus(ContractModel):
    state: TeamState
    server_url: str | None = None
    server_name: str | None = None
    user: TeamUser | None = None
    upload_documents: bool = Field(
        description="Tự tải lên tài liệu, số liệu, chỉ mục và trang OCR sau khi nạp."
    )
    upload_market: bool = Field(
        default=True, description="Tải lên giá, khối ngoại và hồ sơ lấy bằng key DNSE của máy này."
    )
    market_shared: bool | None = Field(
        default=None,
        description="Máy chủ có nhận và phát dữ liệu thị trường; null = chưa hỏi được máy chủ.",
    )
    auto_share_reports: bool = Field(
        default=False, description="Tự chia sẻ báo cáo phân tích mới (kèm câu hỏi và nguồn)."
    )
    outbox_pending: int = Field(default=0, ge=0, description="Mục đang chờ tải lên.")
    outbox_failed: int = Field(default=0, ge=0, description="Mục máy chủ từ chối, cần xem lại.")
    last_error: str | None = None


class TeamLoginRequest(ContractModel):
    """Rust → sidecar ``POST /v1/team/login`` (not reachable from the webview)."""

    server_url: str = Field(min_length=1, max_length=300)
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=1024)


class TeamLoginResult(ContractModel):
    """Sidecar → Rust only: Rust stores ``token`` and passes ``status`` on to the webview."""

    token: str
    status: TeamStatus


class TeamPreferences(ContractModel):
    """``PUT /v1/team/preferences``: a field left out (null) keeps its value."""

    upload_documents: bool | None = None
    upload_market: bool | None = None
    auto_share_reports: bool | None = None


class TeamSyncResult(ContractModel):
    """``POST /v1/team/sync/{ticker}``: what one check against the server brought in."""

    ticker: Ticker
    state: TeamState
    imported: int = Field(default=0, ge=0, description="Tài liệu mới chép về máy.")
    updated: int = Field(default=0, ge=0, description="Tài liệu được thay số liệu mới hơn.")
    skipped: bool = Field(default=False, description="Vừa kiểm tra gần đây, chưa hỏi lại.")
    message: str | None = None


class TeamQueued(ContractModel):
    queued: int = Field(ge=0)


class ReportShareState(StrEnum):
    NOT_SHARED = "not_shared"
    QUEUED = "queued"  # waits in the upload queue (with the documents it cites)
    SHARED = "shared"
    FAILED = "failed"  # the server refused it; see ``error``


class ReportShareStatus(ContractModel):
    """``/v1/team/reports/{id}/share``: where one of this machine's reports stands on the
    server it is signed in to."""

    report_id: str
    state: ReportShareState
    shared_at: datetime | None = None
    error: str | None = None


class TeamReportListing(ContractModel):
    """``GET /v1/team/reports``: what members shared. When the server does not answer, the
    reports opened before on this machine (``shared_at`` null) and the reason in ``message``."""

    state: TeamState
    reports: list[TeamReportSummary]
    message: str | None = None
