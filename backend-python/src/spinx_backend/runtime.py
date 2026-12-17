"""Process-wide runtime state handed to the FastAPI app (no module-level globals)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr

from spinx_backend import __version__
from spinx_backend.config import AppSettings, load_settings
from spinx_backend.documents.ocr import OcrEngine, RapidOcrEngine
from spinx_backend.providers.embeddings.base import EmbeddingProvider
from spinx_backend.providers.factory import build_embeddings, build_llm
from spinx_backend.providers.llm.base import LLMProvider
from spinx_backend.providers.market.base import MarketDataProvider
from spinx_backend.providers.market.dnse import provider_from_secrets
from spinx_backend.rag.store import ChunkStore, Retriever
from spinx_backend.runtime_secrets import Secrets
from spinx_backend.services.documents import DocumentStore
from spinx_backend.services.market import MarketService
from spinx_backend.storage.db import Database, database_path
from spinx_backend.tasks.manager import TaskManager


def _noop_shutdown(_reason: str) -> None:
    return None


@dataclass(slots=True)
class Runtime:
    settings: AppSettings
    auth_token: SecretStr
    data_dir: Path
    config_path: Path | None = None
    secrets: Secrets = field(default_factory=Secrets)
    tasks: TaskManager = field(default_factory=TaskManager)
    version: str = __version__
    started_monotonic: float = field(default_factory=time.monotonic)
    request_shutdown: Callable[[str], None] = _noop_shutdown
    enable_docs: bool = False
    market_provider: MarketDataProvider | None = None  # tests inject a fake
    llm_providers: dict[str, LLMProvider] = field(default_factory=dict)  # tests inject fakes
    embedding_provider: EmbeddingProvider | None = None
    ingest_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1))
    _db: Database | None = None
    _ocr: OcrEngine | None = None
    _retired: list[object] = field(default_factory=list)

    @property
    def uptime_s(self) -> float:
        return time.monotonic() - self.started_monotonic

    def database(self) -> Database:
        if self._db is None:
            self._db = Database(database_path(self.data_dir))
        return self._db

    def documents(self) -> DocumentStore:
        return DocumentStore(self.data_dir / "documents")

    def ocr_engine(self) -> OcrEngine | None:
        """Loaded on first use (model load takes a few seconds)."""
        if self._ocr is None:
            self._ocr = RapidOcrEngine()
        return self._ocr

    def provider(self) -> MarketDataProvider:
        if self.market_provider is None:
            market = self.settings.market
            self.market_provider = provider_from_secrets(
                self.secrets.dnse_api_key,
                self.secrets.dnse_api_secret,
                base_url=market.dnse_base_url,
                api_version=market.dnse_api_version,
                concurrency=market.max_concurrency,
            )
        return self.market_provider

    def market(self) -> MarketService:
        return MarketService(self.database(), self.provider())

    def llm(self, provider: str) -> LLMProvider:
        if provider not in self.llm_providers:
            self.llm_providers[provider] = build_llm(self.settings, self.secrets, provider)
        return self.llm_providers[provider]

    def embeddings(self) -> EmbeddingProvider | None:
        """``None`` when the API option is chosen without a key (keyword search only)."""
        if self.embedding_provider is None:
            self.embedding_provider = build_embeddings(self.settings, self.secrets)
        return self.embedding_provider

    def reload_settings(self) -> AppSettings:
        """Re-read ``settings.toml`` (+ env) after the settings screen saved it. Providers are
        rebuilt on next use; the old ones may still serve a running task, so they are closed
        only at shutdown."""
        self.settings = load_settings(self.config_path)
        self._retired.extend(self.llm_providers.values())
        self.llm_providers = {}
        if self.embedding_provider is not None:
            self._retired.append(self.embedding_provider)
            self.embedding_provider = None
        if self.market_provider is not None:
            self._retired.append(self.market_provider)
            self.market_provider = None
        return self.settings

    def chunks(self) -> ChunkStore:
        return ChunkStore(self.database())

    def retriever(self) -> Retriever:
        return Retriever(self.chunks(), self.embeddings())

    async def aclose(self) -> None:
        for closeable in (
            self.market_provider,
            *self.llm_providers.values(),
            self.embedding_provider,
            *self._retired,
        ):
            aclose = getattr(closeable, "aclose", None)
            if aclose is not None:
                await aclose()
        self.market_provider = None
        self.llm_providers.clear()
        self.embedding_provider = None
        self._retired.clear()
        if self._db is not None:
            self._db.close()
            self._db = None
