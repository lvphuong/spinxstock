"""The server's optional embedding model (``SPINX_SERVER_EMBED_PROVIDER``): Voyage AI with a key
set on the server, or an Ollama the server can reach.

It names its model and builds the text to embed with ``spinx_contracts.embedding``, as the app
does, so its vectors share a space with the vectors members upload for that model. Nothing here
runs unless the admin configures it; the key is never logged.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

import httpx
from pydantic import SecretStr

from spinx_contracts.embedding import (
    OLLAMA_DEFAULT_MODEL,
    OLLAMA_DIMS,
    VOYAGE_DEFAULT_MODEL,
    ollama_model_id,
    voyage_model_id,
)
from spinx_server.config import ServerSettings

VOYAGE_URL = "https://api.voyageai.com/v1/embeddings"


class EmbeddingError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class Embedder(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def dim(self) -> int: ...

    @property
    def max_batch(self) -> int: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...

    async def aclose(self) -> None: ...


def _checked(vectors: list[list[float]], count: int, dim: int, who: str) -> list[list[float]]:
    if len(vectors) != count:
        raise EmbeddingError(f"{who} trả về {len(vectors)} vector cho {count} đoạn văn.")
    if any(len(v) != dim for v in vectors):
        raise EmbeddingError(f"{who} trả về vector khác {dim} chiều.")
    return vectors


class VoyageEmbedder:
    def __init__(
        self, api_key: SecretStr, model: str, dim: int, http: httpx.AsyncClient | None = None
    ) -> None:
        self._key = api_key
        self._model = model
        self._dim = dim
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))

    @property
    def model_id(self) -> str:
        return voyage_model_id(self._model, self._dim)

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def max_batch(self) -> int:
        return 128

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _embed(self, texts: Sequence[str], input_type: str) -> list[list[float]]:
        try:
            response = await self._http.post(
                VOYAGE_URL,
                headers={"Authorization": f"Bearer {self._key.get_secret_value()}"},
                json={
                    "input": list(texts),
                    "model": self._model,
                    "input_type": input_type,
                    "output_dimension": self._dim,
                },
            )
        except httpx.TransportError as exc:
            raise EmbeddingError("Không kết nối được Voyage AI.", retryable=True) from exc
        if response.status_code in (401, 403):
            raise EmbeddingError("Voyage AI từ chối API key của máy chủ.")
        if response.status_code == 429 or response.status_code >= 500:
            raise EmbeddingError(f"Voyage AI tạm lỗi ({response.status_code}).", retryable=True)
        if response.status_code >= 400:
            raise EmbeddingError(f"Voyage AI trả lỗi {response.status_code}.")
        data = sorted(response.json().get("data") or [], key=lambda d: int(d["index"]))
        vectors = [list(map(float, d["embedding"])) for d in data]
        return _checked(vectors, len(texts), self._dim, "Voyage AI")

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return await self._embed(texts, "document")

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text], "query"))[0]


class OllamaEmbedder:
    def __init__(
        self, base_url: str, model: str, dim: int, http: httpx.AsyncClient | None = None
    ) -> None:
        self._base = base_url.rstrip("/")
        self._model = model
        self._dim = dim
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=5.0))

    @property
    def model_id(self) -> str:
        return ollama_model_id(self._model)

    @property
    def dim(self) -> int:
        return self._dim

    @property
    def max_batch(self) -> int:
        return 32

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        try:
            response = await self._http.post(
                f"{self._base}/api/embed", json={"model": self._model, "input": list(texts)}
            )
        except httpx.TransportError as exc:
            raise EmbeddingError(
                f"Không kết nối được Ollama tại {self._base}.", retryable=True
            ) from exc
        if response.status_code == 404:
            raise EmbeddingError(f"Ollama chưa có model '{self._model}' (ollama pull).")
        if response.status_code >= 400:
            raise EmbeddingError(
                f"Ollama trả lỗi {response.status_code}.", retryable=response.status_code >= 500
            )
        vectors = [list(map(float, v)) for v in response.json().get("embeddings") or []]
        return _checked(vectors, len(texts), self._dim, "Ollama")

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return await self._embed(texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text]))[0]


def build_embedder(
    settings: ServerSettings, http: httpx.AsyncClient | None = None
) -> Embedder | None:
    """The configured model, or None when the server has none. Raises ValueError for a setting
    that cannot work (Voyage without a key, an Ollama model of unknown dimension)."""
    if settings.embed_provider == "voyage":
        if settings.voyage_api_key is None:
            raise ValueError("SPINX_SERVER_EMBED_PROVIDER=voyage cần SPINX_SERVER_VOYAGE_API_KEY")
        return VoyageEmbedder(
            settings.voyage_api_key,
            settings.embed_model or VOYAGE_DEFAULT_MODEL,
            settings.embed_dim or 1024,
            http,
        )
    if settings.embed_provider == "ollama":
        model = settings.embed_model or OLLAMA_DEFAULT_MODEL
        dim = settings.embed_dim or OLLAMA_DIMS.get(model.split(":")[0])
        if dim is None:
            raise ValueError(f"Chưa biết số chiều của model Ollama '{model}': đặt EMBED_DIM")
        return OllamaEmbedder(settings.ollama_url, model, dim, http)
    return None
