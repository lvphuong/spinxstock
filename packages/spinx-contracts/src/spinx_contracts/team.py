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

from pydantic import ConfigDict, Field, JsonValue, SecretStr

from spinx_contracts.common import ContractModel, Sha256Hex, Ticker
from spinx_contracts.documents import DocumentMeta
from spinx_contracts.financials import FinancialFact
from spinx_contracts.market import CompanyProfile, ForeignTradingDay, PriceBarEOD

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
    model_id: str = Field(min_length=1, max_length=200)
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
