"""Server settings, read from ``SPINX_SERVER_*`` environment variables (see deploy/.env.example)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from spinx_contracts.documents import EXTRACTOR_VERSION


class ServerSettings(BaseSettings):
    # env_ignore_empty: docker compose passes unset optional values as empty strings
    model_config = SettingsConfigDict(
        env_prefix="SPINX_SERVER_", extra="ignore", env_ignore_empty=True
    )

    database_url: SecretStr = Field(
        description="postgresql+asyncpg://user:password@host:5432/db. The API uses a role that "
        "is not the owner of the tables; migrations run with the owner role."
    )
    name: str = "spinxstock team"
    min_client_version: str = Field(default="0.1.0", pattern=r"^\d+\.\d+\.\d+$")
    share_market_data: bool = Field(
        default=True, description="Switch off to stop accepting and serving market data."
    )
    expose_docs: bool = Field(default=False, description="/docs and /openapi.json (dev only).")
    trust_proxy: bool = Field(
        default=False,
        description="Take the client address from the last X-Forwarded-For entry (the API sits "
        "behind the host's nginx and is reachable only on 127.0.0.1).",
    )

    token_ttl_days: int = Field(default=90, ge=1, le=365)
    login_window_minutes: int = Field(default=15, ge=1)
    login_max_failures_per_user: int = Field(default=5, ge=1)
    login_max_failures_per_ip: int = Field(default=20, ge=1)
    login_delay_base_s: float = Field(
        default=0.25, ge=0, description="Failed attempt n waits base * 2^(n-1) seconds."
    )
    login_delay_max_s: float = Field(default=4.0, ge=0)
    password_hash_concurrency: int = Field(
        default=2, ge=1, description="Argon2id uses 64 MiB per hash: cap parallel hashes."
    )

    max_file_mb: int = Field(default=300, ge=1)
    max_body_mb: int = Field(default=5, ge=1)
    max_bulk_mb: int = Field(
        default=64, ge=1, description="Fact sets, chunks, vectors and OCR pages of one document."
    )
    max_extractor_version: int = Field(
        default=EXTRACTOR_VERSION,
        ge=1,
        description="Newest extractor version accepted for fact sets (default: the one this server "
        "was built with). A newer version replaces the facts on every member's machine, so an "
        "invented one must not get in; raise it when apps with a newer extractor come out first.",
    )
    blob_dir: Path = Field(
        default=Path("/data/blobs"), description="Original files, as <blob_dir>/ab/<sha256>."
    )

    # Optional: the server's own embedding model (the `worker` service fills in missing vectors of
    # it; the API embeds a search query that came without a vector). Off by default.
    embed_provider: Literal["none", "voyage", "ollama"] = "none"
    embed_model: str | None = Field(
        default=None, description="Default voyage-4 (Voyage) or bge-m3 (Ollama)."
    )
    embed_dim: int | None = Field(
        default=None,
        ge=1,
        le=4096,
        description="Voyage output dimension (default 1024); for Ollama, a model the app does not "
        "know.",
    )
    voyage_api_key: SecretStr | None = None
    ollama_url: str = "http://host.docker.internal:11434"
    worker_idle_s: float = Field(
        default=30, gt=0, description="Pause of the worker when nothing needs a vector."
    )

    log_level: str = "info"
    log_json: bool = True
