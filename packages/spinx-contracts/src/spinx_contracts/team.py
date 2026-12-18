"""Contracts of the team server API (``/api/v1``), shared by the server and the sidecar's client.

The team server is optional (ADR 0011): nothing here is used while the app runs on its own.

Requests are strict (``extra="forbid"``): the server rejects a field it does not know. Replies are
lenient (``extra="ignore"``): a server may add a field within the same protocol version without
breaking older clients. A change that older clients cannot ignore raises :data:`TEAM_PROTOCOL`.
Errors use :class:`spinx_contracts.common.ErrorBody`, like the sidecar.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import ConfigDict, Field, SecretStr

from spinx_contracts.common import ContractModel

#: Version of the team server API. Every request except ``GET /meta`` sends it in
#: :data:`PROTOCOL_HEADER`; the server refuses any other value.
TEAM_PROTOCOL = 1
PROTOCOL_HEADER = "X-Spinx-Team-Protocol"
#: The app version (``0.1.0``) of the client, checked against ``min_client_version``.
CLIENT_VERSION_HEADER = "X-Spinx-Client-Version"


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
