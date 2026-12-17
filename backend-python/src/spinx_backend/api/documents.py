"""Documents: ingest a local PDF/Excel file (streamed as a task), list, inspect, delete, rebuild
the search index, and render a page for the citation viewer."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Query, Response, status
from fastapi import Path as PathParam

from spinx_backend.api.deps import RuntimeDep
from spinx_backend.contracts.agent import RunCreated, RunKind, RunRequest
from spinx_backend.contracts.common import ErrorCode, Sha256Hex, Ticker
from spinx_backend.contracts.documents import (
    DocumentDetail,
    DocumentIndexStatus,
    DocumentIngestRequest,
    DocumentListItem,
)
from spinx_backend.documents.ingest import IngestError
from spinx_backend.documents.pdf import render_page_png
from spinx_backend.errors import ApiError
from spinx_backend.runtime import Runtime
from spinx_backend.services.documents import check_source
from spinx_backend.tasks.ingest import IndexRunner, IngestRunner

router = APIRouter(prefix="/v1/documents", tags=["documents"])

DocumentId = Annotated[Sha256Hex, PathParam()]


def _index_counts(runtime: Runtime) -> tuple[dict[str, tuple[int, int]], str | None]:
    embeddings = runtime.embeddings()
    model_id = embeddings.model_id if embeddings else None
    return runtime.chunks().index_counts(model_id), model_id


def _status(
    counts: dict[str, tuple[int, int]], model_id: str | None, document_id: str
) -> DocumentIndexStatus:
    chunks, vectors = counts.get(document_id, (0, 0))
    return DocumentIndexStatus(chunks=chunks, vectors=vectors, embedding_model=model_id)


@router.post("", response_model=RunCreated, status_code=status.HTTP_202_ACCEPTED)
async def ingest_document(request: DocumentIngestRequest, runtime: RuntimeDep) -> RunCreated:
    """Starts an ingest task; follow it at ``/v1/runs/{task_id}/events``."""
    path = Path(request.path)
    try:
        check_source(path)
    except IngestError as exc:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    record = runtime.tasks.start(
        RunRequest(kind=RunKind.INGEST, ticker=request.ticker, question=f"Bóc tách {path.name}"),
        IngestRunner(runtime, path, request.ticker, request.full_scan),
    )
    return RunCreated(task_id=record.task_id)


@router.get("", response_model=list[DocumentListItem])
async def list_documents(
    runtime: RuntimeDep, ticker: Annotated[Ticker | None, Query()] = None
) -> list[DocumentListItem]:
    db = runtime.database()
    counts, model_id = _index_counts(runtime)
    facts = db.fact_counts()
    return [
        DocumentListItem(
            meta=meta, index=_status(counts, model_id, meta.id), fact_count=facts.get(meta.id, 0)
        )
        for meta in db.list_documents(ticker)
    ]


@router.get("/{document_id}", response_model=DocumentDetail)
async def get_document(document_id: DocumentId, runtime: RuntimeDep) -> DocumentDetail:
    db = runtime.database()
    meta = db.get_document(document_id)
    if meta is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy tài liệu")
    counts, model_id = _index_counts(runtime)
    return DocumentDetail(
        meta=meta,
        index=_status(counts, model_id, document_id),
        warnings=db.document_warnings(document_id),
        facts=db.document_facts(document_id),
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: DocumentId, runtime: RuntimeDep) -> Response:
    if not runtime.database().delete_document(document_id):
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy tài liệu")
    runtime.documents().remove(document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{document_id}/index", response_model=RunCreated, status_code=status.HTTP_202_ACCEPTED
)
async def rebuild_index(document_id: DocumentId, runtime: RuntimeDep) -> RunCreated:
    """Rebuilds the full-text chunks and vectors of one document as a task."""
    meta = runtime.database().get_document(document_id)
    if meta is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy tài liệu")
    if runtime.documents().original(document_id) is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không còn file gốc của tài liệu")
    record = runtime.tasks.start(
        RunRequest(
            kind=RunKind.INDEX, ticker=meta.ticker, question=f"Tạo lại chỉ mục {meta.file_name}"
        ),
        IndexRunner(runtime, meta),
    )
    return RunCreated(task_id=record.task_id)


@router.get(
    "/{document_id}/pages/{page}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def page_image(
    document_id: DocumentId,
    page: Annotated[int, PathParam(ge=1, le=10_000)],
    runtime: RuntimeDep,
    dpi: Annotated[int, Query(ge=72, le=200)] = 120,
) -> Response:
    """A PDF page as PNG, to check a citation against the original."""
    path = runtime.documents().original(document_id)
    if path is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Không tìm thấy file gốc của tài liệu")
    if path.suffix.lower() != ".pdf":
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, "Chỉ xem được trang của file PDF")
    try:
        png = await asyncio.to_thread(render_page_png, path, page, dpi)
    except IndexError as exc:
        raise ApiError(404, ErrorCode.NOT_FOUND, f"Tài liệu không có trang {page}") from exc
    return Response(
        content=png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"}
    )
