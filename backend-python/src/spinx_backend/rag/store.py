"""Chunk storage and hybrid retrieval in the app's SQLite database.

* Keyword search: FTS5 over the *folded* text (no diacritics, lower case), which also matches
  OCR output that lost its accents. Ranked by BM25.
* Vector search: cosine similarity over float32 vectors stored per chunk with the ``model_id``
  that produced them; only vectors of the active embedding model are used.
* The two rankings are merged with reciprocal rank fusion. Without an embedding provider (or
  before vectors exist) search degrades to keyword-only.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from spinx_backend.documents.text import fold
from spinx_backend.providers.embeddings.base import EmbeddingProvider
from spinx_backend.rag.chunking import Chunk
from spinx_backend.storage.db import Database, fts_text

RRF_K = 60
CANDIDATES = 60
_WORD = re.compile(r"[0-9a-z]+")


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: str
    document_id: str
    file_name: str
    ticker: str | None
    period: str | None
    page: int
    printed_page: str | None
    heading: str | None
    text: str
    score: float
    matched_by: tuple[str, ...]


def chunk_id(document_id: str, seq: int) -> str:
    return f"{document_id[:16]}-{seq:05d}"


def fts_query(text: str) -> str | None:
    """Folded words OR-ed together, each quoted (no FTS syntax from user text)."""
    words = [w for w in _WORD.findall(fold(text)) if len(w) > 1 or w.isdigit()]
    if not words:
        return None
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


class ChunkStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def replace_chunks(self, document_id: str, ticker: str | None, chunks: Sequence[Chunk]) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM chunks_fts WHERE chunk_id IN "
                "(SELECT id FROM chunks WHERE document_id = ?)",
                (document_id,),
            )
            conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
            rows = [
                (chunk_id(document_id, c.seq), document_id, ticker, c.seq, c.page,
                 c.printed_page, c.heading, c.text)
                for c in chunks
            ]  # fmt: skip
            conn.executemany(
                "INSERT INTO chunks (id, document_id, ticker, seq, page, printed_page, heading, "
                "text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.executemany(
                "INSERT INTO chunks_fts (chunk_id, folded) VALUES (?, ?)",
                [(r[0], fts_text(r[6], r[7])) for r in rows],
            )

    def document_chunks(self, document_id: str) -> list[Chunk]:
        rows = self._db.query(
            "SELECT seq, page, printed_page, heading, text FROM chunks WHERE document_id = ? "
            "ORDER BY seq",
            (document_id,),
        )
        return [
            Chunk(
                seq=int(r["seq"]),
                page=int(r["page"]),
                printed_page=r["printed_page"],
                heading=r["heading"],
                text=str(r["text"]),
            )
            for r in rows
        ]

    def document_vectors(self, document_id: str) -> dict[str, list[tuple[int, bytes]]]:
        """``model_id → [(seq, float32 bytes)]`` of one document, in ``seq`` order."""
        rows = self._db.query(
            "SELECT v.model_id, c.seq, v.vector FROM chunk_vectors v "
            "JOIN chunks c ON c.id = v.chunk_id WHERE c.document_id = ? ORDER BY v.model_id, c.seq",
            (document_id,),
        )
        out: dict[str, list[tuple[int, bytes]]] = {}
        for r in rows:
            out.setdefault(str(r["model_id"]), []).append((int(r["seq"]), bytes(r["vector"])))
        return out

    def chunk_count(self, document_id: str) -> int:
        rows = self._db.query(
            "SELECT COUNT(*) AS n FROM chunks WHERE document_id = ?", (document_id,)
        )
        return int(rows[0]["n"])

    def index_counts(self, model_id: str | None) -> dict[str, tuple[int, int]]:
        """``document_id → (chunks, chunks with a vector of model_id)`` for every document."""
        rows = self._db.query(
            "SELECT c.document_id AS doc, COUNT(*) AS chunks, COUNT(v.chunk_id) AS vectors "
            "FROM chunks c LEFT JOIN chunk_vectors v ON v.chunk_id = c.id AND v.model_id = ? "
            "GROUP BY c.document_id",
            (model_id or "",),
        )
        return {str(r["doc"]): (int(r["chunks"]), int(r["vectors"])) for r in rows}

    def vector_models(self) -> list[str]:
        rows = self._db.query("SELECT DISTINCT model_id FROM chunk_vectors ORDER BY model_id")
        return [str(r["model_id"]) for r in rows]

    def chunks_without_vectors(
        self, model_id: str, document_id: str | None = None
    ) -> list[tuple[str, str]]:
        sql = (
            "SELECT c.id, COALESCE(c.heading || '\n', '') || c.text AS body FROM chunks c "
            "LEFT JOIN chunk_vectors v ON v.chunk_id = c.id AND v.model_id = ? "
            "WHERE v.chunk_id IS NULL"
        )
        params: list[str] = [model_id]
        if document_id:
            sql += " AND c.document_id = ?"
            params.append(document_id)
        return [
            (str(r["id"]), str(r["body"])) for r in self._db.query(sql + " ORDER BY c.id", params)
        ]

    def save_vectors(self, model_id: str, items: Sequence[tuple[str, Sequence[float]]]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO chunk_vectors (chunk_id, model_id, dim, vector) "
                "VALUES (?, ?, ?, ?)",
                [
                    (cid, model_id, len(vec), np.asarray(vec, dtype=np.float32).tobytes())
                    for cid, vec in items
                ],
            )

    def drop_other_models(self, model_id: str) -> int:
        with self._db.transaction() as conn:
            return conn.execute(
                "DELETE FROM chunk_vectors WHERE model_id != ?", (model_id,)
            ).rowcount

    # ------------------------------------------------------------------ search

    def _filters(
        self, ticker: str | None, document_ids: Sequence[str] | None
    ) -> tuple[str, list[str]]:
        clauses, params = [], []
        if ticker:
            clauses.append("c.ticker = ?")
            params.append(ticker)
        if document_ids:
            clauses.append(f"c.document_id IN ({','.join('?' * len(document_ids))})")
            params.extend(document_ids)
        return (" AND " + " AND ".join(clauses)) if clauses else "", params

    def keyword_ranking(
        self, query: str, ticker: str | None, document_ids: Sequence[str] | None
    ) -> list[str]:
        match = fts_query(query)
        if match is None:
            return []
        where, params = self._filters(ticker, document_ids)
        rows = self._db.query(
            "SELECT f.chunk_id FROM chunks_fts f JOIN chunks c ON c.id = f.chunk_id "
            f"WHERE chunks_fts MATCH ?{where} ORDER BY bm25(chunks_fts) LIMIT {CANDIDATES}",
            [match, *params],
        )
        return [str(r["chunk_id"]) for r in rows]

    def vector_ranking(
        self,
        query_vector: Sequence[float],
        model_id: str,
        ticker: str | None,
        document_ids: Sequence[str] | None,
    ) -> list[str]:
        where, params = self._filters(ticker, document_ids)
        rows = self._db.query(
            "SELECT v.chunk_id, v.vector FROM chunk_vectors v JOIN chunks c ON c.id = v.chunk_id "
            f"WHERE v.model_id = ?{where}",
            [model_id, *params],
        )
        if not rows:
            return []
        matrix = np.vstack([np.frombuffer(r["vector"], dtype=np.float32) for r in rows])
        q = np.asarray(query_vector, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1) * (np.linalg.norm(q) or 1.0)
        scores = matrix @ q / np.where(norms == 0, 1.0, norms)
        order = np.argsort(-scores)[:CANDIDATES]
        return [str(rows[int(i)]["chunk_id"]) for i in order]

    def hits(self, scored: dict[str, tuple[float, tuple[str, ...]]]) -> list[SearchHit]:
        if not scored:
            return []
        ids = list(scored)
        rows = self._db.query(
            "SELECT c.*, d.meta_json, d.period AS doc_period, "
            "json_extract(d.meta_json, '$.file_name') AS file_name "
            f"FROM chunks c JOIN documents d ON d.id = c.document_id WHERE c.id IN "
            f"({','.join('?' * len(ids))})",
            ids,
        )
        out = [
            SearchHit(
                chunk_id=str(r["id"]),
                document_id=str(r["document_id"]),
                file_name=str(r["file_name"]),
                ticker=r["ticker"],
                period=r["doc_period"],
                page=int(r["page"]),
                printed_page=r["printed_page"],
                heading=r["heading"],
                text=str(r["text"]),
                score=scored[str(r["id"])][0],
                matched_by=scored[str(r["id"])][1],
            )
            for r in rows
        ]
        return sorted(out, key=lambda h: -h.score)


class Retriever:
    def __init__(self, store: ChunkStore, embeddings: EmbeddingProvider | None) -> None:
        self._store = store
        self._embeddings = embeddings
        self.warnings: list[str] = []

    async def search(
        self,
        query: str,
        *,
        ticker: str | None = None,
        document_ids: Sequence[str] | None = None,
        top_k: int = 8,
    ) -> list[SearchHit]:
        rankings: dict[str, list[str]] = {
            "keyword": self._store.keyword_ranking(query, ticker, document_ids)
        }
        if self._embeddings is not None:
            try:
                vector = await self._embeddings.embed_query(query)
                rankings["vector"] = self._store.vector_ranking(
                    vector, self._embeddings.model_id, ticker, document_ids
                )
            except Exception as exc:  # embedding service down: keyword results still help
                self.warnings.append(f"Tìm kiếm ngữ nghĩa không khả dụng: {exc}")
        fused: dict[str, tuple[float, tuple[str, ...]]] = {}
        for name, ranking in rankings.items():
            for rank, cid in enumerate(ranking):
                score, by = fused.get(cid, (0.0, ()))
                fused[cid] = (score + 1.0 / (RRF_K + rank + 1), (*by, name))
        best = dict(sorted(fused.items(), key=lambda kv: -kv[1][0])[:top_k])
        return self._store.hits(best)
