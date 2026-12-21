"""Searching every member's documents on the team server (ADR 0011), for the agent's
``search_documents`` with ``scope="team"``.

The query is embedded here with the app's own model when the server holds vectors of it (else the
server embeds it with its own model, if it has one, or searches by keyword). The documents of the
hits are copied to this machine afterwards, so a citation of them opens like any other: the
copy runs on even when the agent stops waiting for it.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np
import structlog

from spinx_backend.team.client import TeamError
from spinx_backend.team.sync import ensure_documents
from spinx_contracts.team import TeamSearchHit, TeamSearchRequest, TeamSearchResult

if TYPE_CHECKING:
    from spinx_backend.team.service import TeamService

log = structlog.get_logger(__name__)

#: How long a search waits for the documents of its hits to be copied here.
COPY_WAIT_S = 8.0


def encode_query_vector(values: Sequence[float]) -> str:
    return base64.b64encode(np.asarray(values, dtype="<f4").tobytes()).decode()


async def search_team(
    service: TeamService, query: str, *, tickers: Sequence[str] = (), k: int = 8
) -> TeamSearchResult:
    """Raises :class:`TeamError` when the server does not answer."""
    notes: list[str] = []
    model_id: str | None = None
    vector: str | None = None
    embeddings = service.runtime.embeddings()
    features = service.features
    if embeddings is not None and (
        features is None or embeddings.model_id in features.vector_models
    ):
        try:
            vector = encode_query_vector(await embeddings.embed_query(query))
            model_id = embeddings.model_id
        except Exception as exc:  # the model is down: the server can still search by keyword
            notes.append(f"Không nhúng được câu tìm kiếm trên máy này: {exc}")
    request = TeamSearchRequest(
        query=query, model_id=model_id, query_vector=vector, tickers=list(tickers), k=k
    )
    try:
        result = await service.client.search(request)
    except TeamError as exc:
        service.note(exc)
        raise
    service.note_ok()
    result.notes[:0] = notes
    return result


async def copy_hit_documents(service: TeamService, hits: Sequence[TeamSearchHit]) -> int:
    by_ticker: dict[str, list[str]] = {}
    for hit in hits:
        ids = by_ticker.setdefault(hit.ticker or "", [])
        if hit.document_id not in ids:
            ids.append(hit.document_id)
    copied = 0
    for ticker, ids in by_ticker.items():
        copied += await ensure_documents(service, ids, ticker)
    return copied


async def keep_hit_documents(service: TeamService, hits: Sequence[TeamSearchHit]) -> None:
    """Copy the hits' documents here, waiting at most :data:`COPY_WAIT_S`; past that the copy
    goes on in the background. A failure only means a citation opens later, so it is logged."""
    if not hits:
        return
    task = service.spawn(copy_hit_documents(service, hits))
    try:
        await asyncio.wait_for(asyncio.shield(task), COPY_WAIT_S)
    except TimeoutError:
        log.info("team_search_copy_continues", documents=len({h.document_id for h in hits}))
    except TeamError as exc:
        service.note(exc)
        log.warning("team_search_copy_failed", error=exc.message)
    except Exception as exc:  # never fail the search over a copy: the citation opens later
        log.warning("team_search_copy_failed", error=str(exc))
