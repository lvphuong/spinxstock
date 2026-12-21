"""Voyage AI embeddings API (https://docs.voyageai.com), default model voyage-4 (multilingual).

Documents and queries are embedded with ``input_type`` "document" / "query", as Voyage
recommends for retrieval.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import httpx
from pydantic import SecretStr

from spinx_backend.providers.embeddings.base import EmbeddingError
from spinx_contracts.embedding import voyage_model_id

VOYAGE_URL = "https://api.voyageai.com/v1/embeddings"


class VoyageEmbeddings:
    def __init__(
        self,
        api_key: SecretStr,
        *,
        model: str = "voyage-4",
        dim: int = 1024,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._key = api_key
        self._model = model
        self._dim = dim
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))

    @property
    def kind(self) -> Literal["local", "api"]:
        return "api"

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
            raise EmbeddingError("Voyage AI từ chối API key; kiểm tra lại trong Cài đặt.")
        if response.status_code == 429:
            raise EmbeddingError("Voyage AI đang giới hạn tần suất.", retryable=True)
        if response.status_code >= 400:
            raise EmbeddingError(f"Voyage AI trả lỗi {response.status_code}: {response.text[:200]}")
        data = sorted(response.json().get("data") or [], key=lambda d: int(d["index"]))
        if len(data) != len(texts):
            raise EmbeddingError("Voyage AI trả về số vector không khớp số đoạn văn.")
        return [list(map(float, d["embedding"])) for d in data]

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.max_batch):
            out.extend(await self._embed(texts[i : i + self.max_batch], "document"))
        return out

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([text], "query"))[0]
