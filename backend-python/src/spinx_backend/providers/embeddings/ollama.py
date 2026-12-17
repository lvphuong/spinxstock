"""Local embeddings served by Ollama (default model bge-m3: multilingual, 1024 dimensions)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import httpx

from spinx_backend.providers.embeddings.base import EmbeddingError

KNOWN_DIMS = {"bge-m3": 1024, "nomic-embed-text": 768, "mxbai-embed-large": 1024}


class OllamaEmbeddings:
    def __init__(
        self,
        model: str = "bge-m3",
        *,
        base_url: str = "http://127.0.0.1:11434",
        dim: int | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = model
        self._base = base_url.rstrip("/")
        self._dim = dim or KNOWN_DIMS.get(model.split(":")[0])
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=5.0))

    @property
    def kind(self) -> Literal["local", "api"]:
        return "local"

    @property
    def model_id(self) -> str:
        return f"local:ollama/{self._model}"

    @property
    def dim(self) -> int:
        if self._dim is None:
            raise EmbeddingError(
                f"Chưa biết số chiều của model '{self._model}'; đặt embeddings.local_dim."
            )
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
                f"Không kết nối được Ollama tại {self._base} để tạo embedding.", retryable=True
            ) from exc
        if response.status_code == 404:
            raise EmbeddingError(
                f"Ollama chưa có model '{self._model}'. Chạy: ollama pull {self._model}"
            )
        if response.status_code >= 400:
            raise EmbeddingError(f"Ollama trả lỗi {response.status_code}: {response.text[:200]}")
        vectors = [list(map(float, v)) for v in response.json().get("embeddings") or []]
        if len(vectors) != len(texts):
            raise EmbeddingError("Ollama trả về số vector không khớp số đoạn văn.")
        if vectors and self._dim is None:
            self._dim = len(vectors[0])
        return vectors

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.max_batch):
            out.extend(await self._embed(texts[i : i + self.max_batch]))
        return out

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text]))[0]
