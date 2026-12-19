"""Server settings, read from ``SPINX_SERVER_*`` environment variables (see deploy/.env.example)."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ServerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SPINX_SERVER_", extra="ignore")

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
    blob_dir: Path = Field(
        default=Path("/data/blobs"), description="Original files, as <blob_dir>/ab/<sha256>."
    )

    log_level: str = "info"
    log_json: bool = True
