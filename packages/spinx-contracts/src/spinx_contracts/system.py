"""Sidecar lifecycle: bootstrap message, handshake, health and the status shown in the UI."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from spinx_contracts.common import ContractModel, LogLevel

PROTOCOL_VERSION = 1
READY_PREFIX = "SPINX_READY "


class ProviderSecrets(ContractModel):
    """API keys read by Rust from Windows Credential Manager. Never written to disk by Python."""

    anthropic_api_key: str | None = None
    embedding_api_key: str | None = None
    dnse_api_key: str | None = None
    dnse_api_secret: str | None = None
    team_server_token: str | None = Field(
        default=None,
        description=(
            "Device token của máy chủ nhóm (Credential Manager, tài khoản team_server_token). "
            "Không phải API key: chỉ đăng nhập/đăng xuất ghi nó, màn hình API key không hiện."
        ),
    )


class SecretAccount(StrEnum):
    """Credential Manager entries (service ``com.spinxstock.app``) holding provider API keys."""

    ANTHROPIC_API_KEY = "anthropic_api_key"
    EMBEDDING_API_KEY = "embedding_api_key"
    DNSE_API_KEY = "dnse_api_key"
    DNSE_API_SECRET = "dnse_api_secret"  # noqa: S105 - an account name, not a secret


class SecretStatus(ContractModel):
    """Maintained by the Rust core for the settings screen; key values never leave Rust."""

    account: SecretAccount
    stored: bool = Field(description="Đã lưu trong Windows Credential Manager.")
    from_env: bool = Field(
        description="Có biến môi trường SPINX_<ACCOUNT>; chỉ dùng khi chưa lưu trong Credential "
        "Manager."
    )


class BootstrapMessage(ContractModel):
    """First line Rust writes to the sidecar's stdin (one JSON object, newline-terminated)."""

    protocol: int = Field(ge=1)
    auth_token: str = Field(min_length=32, description="Token ngẫu nhiên cho header Bearer.")
    data_dir: str = Field(description="Thư mục dữ liệu app do Rust quyết định.")
    config_path: str | None = None
    log_level: LogLevel = LogLevel.INFO
    secrets: ProviderSecrets = Field(default_factory=ProviderSecrets)


class Handshake(ContractModel):
    """Printed by the sidecar on stdout as ``SPINX_READY <json>`` once it accepts connections."""

    protocol: int
    port: int = Field(ge=1, le=65535)
    pid: int
    version: str


class HealthStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"


class Capabilities(ContractModel):
    llm_providers: list[str] = Field(default_factory=list)
    embedding_providers: list[str] = Field(default_factory=list)
    market_providers: list[str] = Field(default_factory=list)
    run_kinds: list[str] = Field(default_factory=list)


class Health(ContractModel):
    status: HealthStatus
    version: str
    protocol: int
    uptime_s: float = Field(ge=0)
    capabilities: Capabilities


class SidecarState(StrEnum):
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    RESTARTING = "restarting"
    FAILED = "failed"
    STOPPED = "stopped"


class SidecarMode(StrEnum):
    SPAWNED = "spawned"  # Rust started and supervises the process
    ATTACHED = "attached"  # dev: connected to a backend started by hand


class SidecarStatus(ContractModel):
    """Maintained by the Rust supervisor; pushed to the webview on event ``sidecar://status``."""

    state: SidecarState
    mode: SidecarMode
    pid: int | None = None
    port: int | None = None
    version: str | None = None
    restarts: int = Field(default=0, ge=0)
    last_error: str | None = None
