"""Runtime configuration.

Sources, highest priority first: environment variables ``SPINX_*`` (nested with ``__``), then
``<data_dir>/config/settings.toml``. API keys are *not* configuration: they arrive through the
bootstrap message (see :class:`~spinx_contracts.system.ProviderSecrets`).

Tool definitions live in code; how a tool runs (enabled, timeout, limits) lives here, so the two
can change independently.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import tomli_w
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

Effort = Literal["low", "medium", "high", "xhigh", "max"]

DATA_SUBDIRS: tuple[str, ...] = ("config", "db", "vectors", "documents", "models", "logs")


class SettingsModel(BaseModel):
    """Base of the settings sections. Unknown keys in ``settings.toml`` are ignored (a typo must
    not stop the sidecar); the settings screen serialises every field, so output schemas mark
    defaulted fields as required (see :class:`~spinx_contracts.common.ContractModel`)."""

    model_config = ConfigDict(extra="ignore", json_schema_serialization_defaults_required=True)


class LLMSettings(SettingsModel):
    provider: Literal["anthropic", "local"] = "anthropic"
    model: str = Field(default="claude-opus-5-5", description="Model khi provider = anthropic.")
    effort: Effort = "high"
    max_tokens: int = Field(default=64_000, ge=1_024)
    fallbacks: bool = Field(
        default=True,
        description=(
            "Anthropic: khi model từ chối vì chính sách an toàn, máy chủ chạy lại trên model "
            "dự phòng mặc định (server-side fallback)."
        ),
    )
    local_base_url: str = Field(
        default="http://127.0.0.1:11434",
        description="Endpoint Ollama trên máy, dùng khi provider = local.",
    )
    local_model: str = Field(
        default="qwen3:14b",
        description="Model Ollama hỗ trợ tool calling, dùng khi provider = local.",
    )
    local_num_ctx: int = Field(
        default=32_768, ge=4_096, description="Cửa sổ ngữ cảnh cho model cục bộ (Ollama num_ctx)."
    )
    max_agent_turns: int = Field(default=24, ge=2, le=100, description="Số lượt gọi model tối đa.")


class AgentProfile(SettingsModel):
    """Per-agent overrides of :class:`LLMSettings`."""

    provider: Literal["anthropic", "local"] | None = None
    model: str | None = None
    effort: Effort | None = None
    max_tokens: int | None = Field(default=None, ge=1_024)


class EmbeddingSettings(SettingsModel):
    provider: Literal["local", "api"] = "local"
    local_base_url: str = "http://127.0.0.1:11434"
    local_model: str = Field(default="bge-m3", description="Model embedding trong Ollama.")
    api_provider: Literal["voyage"] = "voyage"
    api_model: str = "voyage-4"
    api_dim: int = Field(
        default=1024, description="output_dimension của Voyage: 256/512/1024/2048."
    )


class RagSettings(SettingsModel):
    index_full_text: bool = Field(
        default=True, description="Đọc toàn văn tài liệu (cả thuyết minh) để tạo chỉ mục tìm kiếm."
    )
    max_pages: int = Field(default=400, ge=1)
    chunk_chars: int = Field(default=1_200, ge=300, le=4_000)
    top_k: int = Field(default=8, ge=1, le=30)


class MarketSettings(SettingsModel):
    """End-of-day market data, called with the user's own DNSE OpenAPI key (see ADR 0006)."""

    provider: Literal["dnse"] = "dnse"
    dnse_base_url: str = "https://openapi.dnse.com.vn"
    dnse_api_version: str = "2026-07-23"
    max_concurrency: int = Field(default=4, ge=1, le=16)
    history_days: int = Field(default=400, ge=30, description="Cửa sổ giá mặc định cho định giá.")


class TeamSettings(SettingsModel):
    """The optional team server (ADR 0011). Written by sign-in and sign-out, not by the settings
    screen; without a sign-in nothing here is used."""

    enabled: bool = False
    server_url: str = ""
    upload_documents: bool = Field(
        default=True, description="Tự tải lên tài liệu, số liệu, chỉ mục và trang OCR sau khi nạp."
    )
    upload_market: bool = Field(
        default=True,
        description="Tải lên giá, khối ngoại và hồ sơ lấy bằng key DNSE (máy chủ có thể tắt).",
    )
    auto_share_reports: bool = Field(
        default=False,
        description="Tự chia sẻ mọi báo cáo phân tích mới, kèm câu hỏi và tài liệu được trích dẫn.",
    )
    sync_ttl_min: int = Field(
        default=10, ge=1, le=1_440, description="Không hỏi lại máy chủ về một mã trong khoảng này."
    )
    connect_timeout_s: float = Field(default=5.0, gt=0, le=60)
    request_timeout_s: float = Field(default=20.0, gt=0, le=600)
    max_download_mb: int = Field(default=300, ge=1, le=2_000)


class ToolSettings(SettingsModel):
    enabled: bool = True
    timeout_s: float = Field(default=60.0, gt=0)
    max_rows: int | None = Field(default=None, ge=1)


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SPINX_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    llm: LLMSettings = Field(default_factory=LLMSettings)
    agents: dict[str, AgentProfile] = Field(default_factory=dict)
    embeddings: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    market: MarketSettings = Field(default_factory=MarketSettings)
    rag: RagSettings = Field(default_factory=RagSettings)
    team: TeamSettings = Field(default_factory=TeamSettings)
    tools: dict[str, ToolSettings] = Field(default_factory=dict)
    demo_step_delay_s: float = Field(default=0.35, ge=0)
    sse_heartbeat_s: float = Field(default=15.0, gt=0)


def load_settings(config_path: Path | None) -> AppSettings:
    """Load settings from env + an optional TOML file chosen at runtime."""
    toml_file = config_path if config_path is not None and config_path.is_file() else None

    class _RuntimeSettings(AppSettings):
        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
            if toml_file is not None:
                sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml_file))
            return tuple(sources)

    return _RuntimeSettings()


EDITABLE_SECTIONS: tuple[str, ...] = ("llm", "embeddings", "rag", "market")
_ENV_PREFIX = "SPINX_"
_FILE_HEADER = (
    "# Cấu hình spinxstock. Màn hình Cài đặt ghi lại các mục llm/embeddings/rag/market\n"
    "# (chỉ những giá trị khác mặc định) và giữ nguyên các mục khác; chú thích không được giữ.\n"
    "# API key KHÔNG nằm ở đây: chúng ở Windows Credential Manager.\n\n"
)


class SettingsFileError(ValueError):
    """``settings.toml`` exists but cannot be read or written."""


def env_overrides(environ: Mapping[str, str] | None = None) -> list[str]:
    """Dotted paths of editable settings set by ``SPINX_*`` variables (they win over the file),
    e.g. ``SPINX_LLM__MODEL`` → ``llm.model``; a whole-section variable gives ``llm``."""
    env = os.environ if environ is None else environ
    paths: set[str] = set()
    for key in env:
        upper = key.upper()
        if not upper.startswith(_ENV_PREFIX):
            continue
        parts = upper[len(_ENV_PREFIX) :].lower().split("__")
        if parts[0] in EDITABLE_SECTIONS and len(parts) <= 2:
            paths.add(".".join(parts))
    return sorted(paths)


def read_settings_file(config_path: Path) -> dict[str, object]:
    if not config_path.is_file():
        return {}
    try:
        return tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SettingsFileError(f"Không đọc được {config_path.name}: {exc}") from exc


def save_settings_sections(config_path: Path, sections: Mapping[str, SettingsModel]) -> None:
    """Rewrite the given sections of ``settings.toml`` with their non-default values only, so a
    later change of a default still applies; every other table (agents, tools…) is kept."""
    document = read_settings_file(config_path)
    for name, model in sections.items():
        values = model.model_dump(mode="json", exclude_defaults=True)
        if values:
            document[name] = values
        else:
            document.pop(name, None)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_name(config_path.name + ".tmp")
    try:
        tmp.write_text(_FILE_HEADER + tomli_w.dumps(document), encoding="utf-8")
        os.replace(tmp, config_path)
    except OSError as exc:
        raise SettingsFileError(f"Không ghi được {config_path.name}: {exc}") from exc


def prepare_data_dir(data_dir: Path) -> None:
    """Create the app data layout (idempotent)."""
    for name in DATA_SUBDIRS:
        (data_dir / name).mkdir(parents=True, exist_ok=True)
