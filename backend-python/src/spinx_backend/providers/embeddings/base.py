"""Embedding interface with a local option (bge-m3 on this machine) and an API option.

Vectors from different models live in different spaces. Every vector table therefore records the
``model_id`` and ``dim`` that produced it, and :func:`ensure_compatible` refuses to mix them:
switching provider or model requires a re-index (the UI warns before starting one).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    @property
    def kind(self) -> Literal["local", "api"]: ...

    @property
    def model_id(self) -> str:
        """Stable identifier, e.g. ``local:BAAI/bge-m3`` or ``api:voyage/<model>``."""
        ...

    @property
    def dim(self) -> int: ...

    @property
    def max_batch(self) -> int: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class EmbeddingError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class IndexSignature:
    """Which embedding model built a vector index."""

    model_id: str
    dim: int


class EmbeddingIndexMismatchError(RuntimeError):
    def __init__(self, index: IndexSignature, provider_model_id: str, provider_dim: int) -> None:
        super().__init__(
            f"Chỉ mục được tạo bằng {index.model_id} (dim={index.dim}) nhưng provider hiện tại là "
            f"{provider_model_id} (dim={provider_dim}). Cần tạo lại chỉ mục."
        )
        self.index = index


def ensure_compatible(index: IndexSignature, provider: EmbeddingProvider) -> None:
    if index.model_id != provider.model_id or index.dim != provider.dim:
        raise EmbeddingIndexMismatchError(index, provider.model_id, provider.dim)
