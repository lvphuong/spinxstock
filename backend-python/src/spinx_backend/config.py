"""Runtime configuration.

Sources, highest priority first: environment variables ``SPINX_*`` (nested with ``__``), then
``<data_dir>/config/settings.toml``. API keys are *not* configuration: they arrive through the
bootstrap message (see :class:`~spinx_backend.contracts.system.ProviderSecrets`).

Tool definitions live in code; how a tool runs (enabled, timeout, limits) lives here, so the two
can change independently.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

Effort = Literal["low", "medium", "high", "xhigh", "max"]

DATA_SUBDIRS: tuple[str, ...] = ("config", "db", "vectors", "documents", "models", "logs")


class LLMSettings(BaseModel):
    provider: Literal["anthropic", "local"] = "anthropic"
    model: str = "claude-opus-5-5"
    effort: Effort = "high"
    max_tokens: int = Field(default=64_000, ge=1_024)
    local_base_url: str = Field(
        default="http://127.0.0.1:11434",
        description=(
            "Endpoint của model chạy trên máy (Ollama/llama.cpp), dùng khi provider = local."
        ),
    )


class AgentProfile(BaseModel):
    """Per-agent overrides of :class:`LLMSettings`."""

    provider: Literal["anthropic", "local"] | None = None
    model: str | None = None
    effort: Effort | None = None
    max_tokens: int | None = Field(default=None, ge=1_024)


class EmbeddingSettings(BaseModel):
    provider: Literal["local", "api"] = "local"
    local_model: str = "BAAI/bge-m3"
    api_provider: str = "voyage"
    api_model: str | None = None


class MarketSettings(BaseModel):
    provider: str = "vnstock"
    upstream_priority: list[str] = Field(default_factory=lambda: ["KBS", "VCI"])
    max_requests_per_minute: int = Field(default=20, ge=1)


class ToolSettings(BaseModel):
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


def prepare_data_dir(data_dir: Path) -> None:
    """Create the app data layout (idempotent)."""
    for name in DATA_SUBDIRS:
        (data_dir / name).mkdir(parents=True, exist_ok=True)
