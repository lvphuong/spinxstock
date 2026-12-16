"""Process-wide runtime state handed to the FastAPI app (no module-level globals)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr

from spinx_backend import __version__
from spinx_backend.config import AppSettings
from spinx_backend.contracts.system import ProviderSecrets
from spinx_backend.tasks.manager import TaskManager


@dataclass(frozen=True, slots=True)
class Secrets:
    anthropic_api_key: SecretStr | None = None
    embedding_api_key: SecretStr | None = None

    @classmethod
    def from_contract(cls, secrets: ProviderSecrets) -> Secrets:
        return cls(
            anthropic_api_key=_secret(secrets.anthropic_api_key),
            embedding_api_key=_secret(secrets.embedding_api_key),
        )


def _secret(value: str | None) -> SecretStr | None:
    return SecretStr(value) if value else None


def _noop_shutdown(_reason: str) -> None:
    return None


@dataclass(slots=True)
class Runtime:
    settings: AppSettings
    auth_token: SecretStr
    data_dir: Path
    secrets: Secrets = field(default_factory=Secrets)
    tasks: TaskManager = field(default_factory=TaskManager)
    version: str = __version__
    started_monotonic: float = field(default_factory=time.monotonic)
    request_shutdown: Callable[[str], None] = _noop_shutdown
    enable_docs: bool = False

    @property
    def uptime_s(self) -> float:
        return time.monotonic() - self.started_monotonic
