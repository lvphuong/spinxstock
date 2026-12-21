"""Documents and their derived data: the original file, fact sets, chunks with vectors, OCR pages.

Everyone signed in may read; members and admins may upload. Uploads are idempotent and never
edit what is stored: the first registration of a document, the first fact set of an extractor
version, the first vector of a chunk and the first OCR result of a page win. A higher chunker
version replaces the chunk set (and its vectors).

The server never parses an uploaded file. It checks that the bytes hash to the declared SHA-256
and start like a PDF or an xlsx, and checks derived data against the document it belongs to.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import sys
from array import array
from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from sqlalchemy import Text, bindparam, cast, delete, func, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncConnection

from spinx_contracts.common import DocumentSource, ErrorCode, Sha256Hex, Ticker
from spinx_contracts.documents import DocumentMeta
from spinx_contracts.financials import FinancialFact
from spinx_contracts.team import (
    MAX_OCR_PAGES_PER_REQUEST,
    MODEL_ID_PATTERN,
    ChunkSetDownload,
    ChunkSetUpload,
    DocumentCheckRequest,
    DocumentCheckResponse,
    DocumentUpload,
    FactSetDownload,
    FactSetUpload,
    OcrPage,
    PageSetDownload,
    PageSetUpload,
    PutResult,
    TeamChunk,
    TeamDocument,
    TeamRole,
    VectorItem,
    VectorSetUpload,
    chunk_set_digest,
)
from spinx_contracts.text import chunk_search_text
from spinx_server.audit import audit
from spinx_server.blobstore import BlobError, BlobStore, BlobTooLargeError
from spinx_server.db import (
    Vector,
    chunk_sets,
    chunk_vectors,
    chunks,
    document_pages,
    documents,
    fact_sets,
    facts,
    users,
    vector_sets,
)
from spinx_server.deps import EngineDep, Session, SessionDep, SettingsDep, check_protocol, client_ip
from spinx_server.deps import require_role as _require_role
from spinx_server.errors import ApiError
from spinx_server.limits import MB

router = APIRouter(dependencies=[Depends(check_protocol)])

DocSha = Annotated[Sha256Hex, PathParam()]
Uploader = Annotated[Session, Depends(_require_role(TeamRole.ADMIN, TeamRole.MEMBER))]
MAX_OCR_PAGE_BYTES = 4 * MB
NOT_FOUND = "Máy chủ nhóm chưa có tài liệu này."


def get_blobs(request: Request) -> BlobStore:
    blobs: BlobStore = request.app.state.blobs
    return blobs


BlobsDep = Annotated[BlobStore, Depends(get_blobs)]


def _invalid(message: str, problems: Sequence[str] = ()) -> ApiError:
    return ApiError(
        422, ErrorCode.VALIDATION_ERROR, message, detail="; ".join(problems[:10]) or None
    )


# ------------------------------------------------------------------------------------ reading


def _uploader_name(row: Row[Any]) -> str:
    return str(row.display_name or row.username or "?")


def _documents_query() -> Any:
    fact_version = (
        select(func.max(fact_sets.c.extractor_version))
        .where(fact_sets.c.document_sha256 == documents.c.sha256)
        .scalar_subquery()
    )
    models = (
        select(func.array_agg(vector_sets.c.model_id))
        .where(vector_sets.c.chunk_set_id == chunk_sets.c.id)
        .scalar_subquery()
    )
    pages = (
        select(func.count())
        .select_from(document_pages)
        .where(document_pages.c.document_sha256 == documents.c.sha256)
        .scalar_subquery()
    )
    return (
        select(
            documents.c.sha256,
            documents.c.meta,
            documents.c.file_uploaded_at,
            documents.c.uploaded_at,
            users.c.username,
            users.c.display_name,
            fact_version.label("fact_set_version"),
            chunk_sets.c.chunker_version,
            chunk_sets.c.chunk_count,
            chunk_sets.c.content_sha256,
            models.label("vector_models"),
            pages.label("ocr_pages"),
        )
        .select_from(
            documents.outerjoin(users, users.c.id == documents.c.uploaded_by).outerjoin(
                chunk_sets, chunk_sets.c.document_sha256 == documents.c.sha256
            )
        )
        .where(documents.c.withdrawn_at.is_(None))
    )


def _team_document(row: Row[Any]) -> TeamDocument:
    return TeamDocument(
        meta=DocumentMeta.model_validate(row.meta),
        has_file=row.file_uploaded_at is not None,
        fact_set_version=row.fact_set_version,
        chunker_version=row.chunker_version,
        chunk_count=row.chunk_count or 0,
        chunk_set_sha256=row.content_sha256,
        vector_models=sorted(row.vector_models or []),
        ocr_pages=row.ocr_pages or 0,
        uploaded_by=_uploader_name(row),
        uploaded_at=row.uploaded_at,
    )


async def _document(conn: AsyncConnection, sha256: str) -> DocumentMeta:
    """The stored meta of a document that has not been withdrawn (404 otherwise)."""
    row = (
        await conn.execute(
            select(documents.c.meta).where(
                documents.c.sha256 == sha256, documents.c.withdrawn_at.is_(None)
            )
        )
    ).first()
    if row is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND)
    return DocumentMeta.model_validate(row.meta)


@router.post("/documents/check")
async def check_documents(
    body: DocumentCheckRequest, _session: SessionDep, engine: EngineDep
) -> DocumentCheckResponse:
    async with engine.connect() as conn:
        rows = await conn.execute(
            _documents_query().where(documents.c.sha256.in_(sorted(set(body.sha256))))
        )
        return DocumentCheckResponse(documents=[_team_document(r) for r in rows])


@router.get("/tickers/{ticker}/documents")
async def ticker_documents(
    ticker: Annotated[Ticker, PathParam()], _session: SessionDep, engine: EngineDep
) -> list[TeamDocument]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            _documents_query()
            .where(documents.c.ticker == ticker)
            .order_by(documents.c.uploaded_at.desc())
        )
        return [_team_document(r) for r in rows]


@router.get("/documents/{sha256}")
async def get_document(sha256: DocSha, _session: SessionDep, engine: EngineDep) -> TeamDocument:
    async with engine.connect() as conn:
        row = (await conn.execute(_documents_query().where(documents.c.sha256 == sha256))).first()
    if row is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND)
    return _team_document(row)


# ------------------------------------------------------------------------------------ document


@router.put("/documents/{sha256}")
async def put_document(
    sha256: DocSha,
    body: DocumentUpload,
    session: Uploader,
    engine: EngineDep,
    settings: SettingsDep,
    request: Request,
    response: Response,
) -> PutResult:
    meta = body.meta
    if meta.id != sha256:
        raise _invalid("meta.id phải bằng sha256 trong đường dẫn.")
    if meta.size_bytes > settings.max_file_mb * MB:
        raise _invalid(f"File lớn hơn {settings.max_file_mb} MB.")
    async with engine.begin() as conn:
        inserted = (
            await conn.execute(
                pg_insert(documents)
                .values(
                    sha256=sha256,
                    ticker=meta.ticker,
                    doc_type=meta.doc_type.value,
                    period=meta.period,
                    size_bytes=meta.size_bytes,
                    page_count=meta.page_count,
                    meta=meta.model_dump(mode="json"),
                    uploaded_by=session.user_id,
                )
                .on_conflict_do_nothing(index_elements=[documents.c.sha256])
                .returning(documents.c.sha256)
            )
        ).first()
        if inserted is None:
            await _document(conn, sha256)  # 404 if withdrawn
            return PutResult(created=False)
        await audit(
            conn,
            "document.create",
            actor=session.username,
            user_id=session.user_id,
            object_type="document",
            object_id=sha256,
            ip=client_ip(request),
            detail={"ticker": meta.ticker, "period": meta.period, "file_name": meta.file_name},
        )
    response.status_code = 201
    return PutResult(created=True)


@router.put("/documents/{sha256}/file")
async def put_file(
    sha256: DocSha,
    session: Uploader,
    engine: EngineDep,
    settings: SettingsDep,
    blobs: BlobsDep,
    request: Request,
    response: Response,
) -> PutResult:
    """The original, as the raw request body. Register the document first."""
    async with engine.connect() as conn:
        await _document(conn, sha256)
    if blobs.path(sha256) is None:
        try:
            size = await blobs.put(sha256, request.stream(), settings.max_file_mb * MB)
        except BlobTooLargeError as exc:
            raise ApiError(413, ErrorCode.VALIDATION_ERROR, str(exc)) from exc
        except BlobError as exc:
            raise _invalid(str(exc)) from exc
        created = True
    else:
        size, created = None, False
    async with engine.begin() as conn:
        marked = (
            await conn.execute(
                update(documents)
                .where(documents.c.sha256 == sha256, documents.c.file_uploaded_at.is_(None))
                .values(file_uploaded_at=func.now())
                .returning(documents.c.sha256)
            )
        ).first()
        if created:
            await audit(
                conn,
                "document.file",
                actor=session.username,
                user_id=session.user_id,
                object_type="document",
                object_id=sha256,
                ip=client_ip(request),
                detail={"size_bytes": size},
            )
    if created:
        response.status_code = 201
    return PutResult(created=created, detail=None if marked is None else "file đã có trên máy chủ")


@router.get("/documents/{sha256}/file", response_class=FileResponse)
async def get_file(
    sha256: DocSha, _session: SessionDep, engine: EngineDep, blobs: BlobsDep
) -> FileResponse:
    """Always as an attachment (never rendered); supports Range requests."""
    async with engine.connect() as conn:
        meta = await _document(conn, sha256)
    path = blobs.path(sha256)
    if path is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Máy chủ nhóm chưa có file gốc của tài liệu.")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=meta.file_name,
        content_disposition_type="attachment",
    )


# ------------------------------------------------------------------------------------ fact sets


def fact_problems(sha256: str, meta: DocumentMeta, items: Sequence[FinancialFact]) -> list[str]:
    """Facts that do not belong to this document (ids, sources, ticker) or repeat an id."""
    problems: list[str] = []
    prefix = f"{sha256[:12]}-"
    seen: set[str] = set()
    for fact in items:
        if fact.id in seen:
            problems.append(f"{fact.id}: trùng id")
        seen.add(fact.id)
        if not fact.id.startswith(prefix):
            problems.append(f"{fact.id}: id không thuộc tài liệu này")
        if meta.ticker and fact.ticker != meta.ticker:
            problems.append(f"{fact.id}: mã {fact.ticker} khác mã tài liệu {meta.ticker}")
        for source in fact.sources:
            if isinstance(source, DocumentSource) and source.document_id != sha256:
                problems.append(f"{fact.id}: nguồn trỏ tới tài liệu khác")
    return problems


def _payload_hash(body: FactSetUpload) -> bytes:
    ordered = sorted((f.model_dump(mode="json") for f in body.facts), key=lambda f: f["id"])
    payload = json.dumps(
        {"facts": ordered, "warnings": body.warnings}, sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(payload.encode()).digest()


@router.put("/documents/{sha256}/fact-sets/{extractor_version}")
async def put_fact_set(
    sha256: DocSha,
    extractor_version: Annotated[int, PathParam(ge=1, le=100_000)],
    body: FactSetUpload,
    session: Uploader,
    settings: SettingsDep,
    engine: EngineDep,
    request: Request,
    response: Response,
) -> PutResult:
    if extractor_version > settings.max_extractor_version:
        # a newer version replaces the facts on every machine: only versions an app has
        raise ApiError(
            422,
            ErrorCode.VALIDATION_ERROR,
            f"Bộ bóc tách phiên bản {extractor_version} mới hơn máy chủ nhóm biết (tối đa "
            f"{settings.max_extractor_version}). Cần cập nhật máy chủ nhóm.",
        )
    payload_hash = _payload_hash(body)
    async with engine.begin() as conn:
        meta = await _document(conn, sha256)
        problems = fact_problems(sha256, meta, body.facts)
        if problems:
            raise _invalid("Số liệu không thuộc tài liệu này.", problems)
        set_id = (
            await conn.execute(
                pg_insert(fact_sets)
                .values(
                    document_sha256=sha256,
                    extractor_version=extractor_version,
                    payload_sha256=payload_hash,
                    fact_count=len(body.facts),
                    warnings=body.warnings,
                    uploaded_by=session.user_id,
                )
                .on_conflict_do_nothing(constraint="uq_fact_sets_document_version")
                .returning(fact_sets.c.id)
            )
        ).scalar()
        if set_id is None:
            stored = (
                await conn.execute(
                    select(fact_sets.c.payload_sha256).where(
                        fact_sets.c.document_sha256 == sha256,
                        fact_sets.c.extractor_version == extractor_version,
                    )
                )
            ).scalar()
            if stored == payload_hash:
                return PutResult(created=False)
            # Same extractor, different numbers: keep the first and leave a trace for the admin.
            await audit(
                conn,
                "fact_set.conflict",
                actor=session.username,
                user_id=session.user_id,
                object_type="document",
                object_id=sha256,
                ip=client_ip(request),
                detail={"extractor_version": extractor_version, "facts": len(body.facts)},
            )
            return PutResult(
                created=False, detail="Đã có bộ số liệu khác cùng phiên bản; giữ bản đầu."
            )
        if body.facts:
            await conn.execute(
                insert(facts),
                [
                    {
                        "fact_set_id": set_id,
                        "fact_id": f.id,
                        "ticker": f.ticker,
                        "period": f.period,
                        "statement_type": f.statement_type.value,
                        "scope": f.scope.value,
                        "canonical_code": f.line_item.canonical_code,
                        "status": f.status.value,
                        "value": f.value,
                        "fact": f.model_dump(mode="json"),
                    }
                    for f in body.facts
                ],
            )
        await audit(
            conn,
            "fact_set.create",
            actor=session.username,
            user_id=session.user_id,
            object_type="document",
            object_id=sha256,
            ip=client_ip(request),
            detail={"extractor_version": extractor_version, "facts": len(body.facts)},
        )
    response.status_code = 201
    return PutResult(created=True)


@router.get("/documents/{sha256}/fact-sets/latest")
async def latest_fact_set(
    sha256: DocSha, _session: SessionDep, engine: EngineDep
) -> FactSetDownload:
    async with engine.connect() as conn:
        await _document(conn, sha256)
        row = (
            await conn.execute(
                select(fact_sets, users.c.username, users.c.display_name)
                .select_from(fact_sets.outerjoin(users, users.c.id == fact_sets.c.uploaded_by))
                .where(fact_sets.c.document_sha256 == sha256)
                .order_by(fact_sets.c.extractor_version.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, "Máy chủ nhóm chưa có số liệu của tài liệu.")
        stored = await conn.execute(
            select(facts.c.fact).where(facts.c.fact_set_id == row.id).order_by(facts.c.fact_id)
        )
        return FactSetDownload(
            extractor_version=row.extractor_version,
            facts=[FinancialFact.model_validate(r.fact) for r in stored],
            warnings=list(row.warnings),
            uploaded_by=_uploader_name(row),
            uploaded_at=row.uploaded_at,
        )


# ------------------------------------------------------------------------------------ chunks


@router.put("/documents/{sha256}/chunks")
async def put_chunks(
    sha256: DocSha,
    body: ChunkSetUpload,
    session: Uploader,
    engine: EngineDep,
    request: Request,
    response: Response,
) -> PutResult:
    seqs = [c.seq for c in body.chunks]
    if len(set(seqs)) != len(seqs):
        raise _invalid("Số thứ tự đoạn (seq) bị trùng.")
    async with engine.begin() as conn:
        meta = await _document(conn, sha256)
        if meta.page_count and (bad := [c.seq for c in body.chunks if c.page > meta.page_count]):
            raise _invalid(
                f"Đoạn văn trỏ tới trang lớn hơn số trang ({meta.page_count}).",
                [f"seq {s}" for s in bad],
            )
        digest = chunk_set_digest(body.chunks)
        existing = (
            await conn.execute(
                select(chunk_sets.c.id, chunk_sets.c.chunker_version, chunk_sets.c.content_sha256)
                .where(chunk_sets.c.document_sha256 == sha256)
                .with_for_update()
            )
        ).first()
        if existing is not None and existing.chunker_version >= body.chunker_version:
            same = existing.content_sha256 == digest
            return PutResult(
                created=False, detail=None if same else "Đã có bộ đoạn văn khác; giữ bản đầu."
            )
        if existing is not None:  # a newer chunker: replace the set and its vectors
            await conn.execute(delete(chunk_sets).where(chunk_sets.c.id == existing.id))
        set_id = (
            await conn.execute(
                pg_insert(chunk_sets)
                .values(
                    document_sha256=sha256,
                    chunker_version=body.chunker_version,
                    content_sha256=digest,
                    params=body.params,
                    chunk_count=len(body.chunks),
                    uploaded_by=session.user_id,
                )
                .on_conflict_do_nothing(index_elements=[chunk_sets.c.document_sha256])
                .returning(chunk_sets.c.id)
            )
        ).scalar()
        if set_id is None:  # another member stored one in the meantime
            return PutResult(created=False)
        await conn.execute(
            insert(chunks),
            [
                {
                    "chunk_set_id": set_id,
                    "seq": c.seq,
                    "document_sha256": sha256,
                    "ticker": meta.ticker,
                    "page": c.page,
                    "printed_page": c.printed_page,
                    "heading": c.heading,
                    "text": c.text,
                    "folded": chunk_search_text(c.heading, c.text),
                }
                for c in body.chunks
            ],
        )
        await audit(
            conn,
            "chunk_set.replace" if existing is not None else "chunk_set.create",
            actor=session.username,
            user_id=session.user_id,
            object_type="document",
            object_id=sha256,
            ip=client_ip(request),
            detail={"chunker_version": body.chunker_version, "chunks": len(body.chunks)},
        )
    response.status_code = 201
    return PutResult(created=True)


def decode_vector(data: str, dim: int) -> str:
    """base64 float32 (little-endian) → pgvector text ``[x,y,…]``. Raises ValueError."""
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("không phải base64") from exc
    if len(raw) != dim * 4:
        raise ValueError(f"cần {dim * 4} byte, nhận {len(raw)}")
    values = array("f")
    values.frombytes(raw)
    if sys.byteorder == "big":  # pragma: no cover - the wire format is little-endian
        values.byteswap()
    if not all(math.isfinite(v) for v in values):
        raise ValueError("có giá trị NaN hoặc vô hạn")
    return "[" + ",".join(format(v, ".9g") for v in values) + "]"


def encode_vector(text: str) -> str:
    """pgvector text → base64 float32 little-endian."""
    values = array("f", (float(v) for v in text.strip("[]").split(",")))
    if sys.byteorder == "big":  # pragma: no cover
        values.byteswap()
    return base64.b64encode(values.tobytes()).decode()


@router.put("/documents/{sha256}/vectors")
async def put_vectors(
    sha256: DocSha,
    body: VectorSetUpload,
    session: Uploader,
    engine: EngineDep,
    request: Request,
    response: Response,
) -> PutResult:
    problems: list[str] = []
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in body.vectors:
        if item.seq in seen:
            problems.append(f"seq {item.seq}: trùng")
        seen.add(item.seq)
        try:
            rows.append({"s": item.seq, "e": decode_vector(item.data, body.dim)})
        except ValueError as exc:
            problems.append(f"seq {item.seq}: {exc}")
    if problems:
        raise _invalid("Vector không hợp lệ.", problems)
    async with engine.begin() as conn:
        await _document(conn, sha256)
        chunk_set = (
            await conn.execute(
                select(
                    chunk_sets.c.id, chunk_sets.c.chunker_version, chunk_sets.c.content_sha256
                ).where(chunk_sets.c.document_sha256 == sha256)
            )
        ).first()
        if (
            chunk_set is None
            or chunk_set.chunker_version != body.chunker_version
            or chunk_set.content_sha256 != body.chunk_set_sha256
        ):
            raise ApiError(
                409,
                ErrorCode.VALIDATION_ERROR,
                "Bộ đoạn văn trên máy chủ khác bộ của vector này.",
                detail=f"server chunker_version {chunk_set.chunker_version if chunk_set else None}",
            )
        known = set(
            (
                await conn.execute(
                    select(chunks.c.seq).where(chunks.c.chunk_set_id == chunk_set.id)
                )
            ).scalars()
        )
        if unknown := sorted(seen - known):
            raise _invalid("Vector cho đoạn văn không có.", [f"seq {s}" for s in unknown])
        created = (
            await conn.execute(
                pg_insert(vector_sets)
                .values(
                    chunk_set_id=chunk_set.id,
                    model_id=body.model_id,
                    dim=body.dim,
                    uploaded_by=session.user_id,
                )
                .on_conflict_do_nothing()
                .returning(vector_sets.c.model_id)
            )
        ).first() is not None
        if not created:
            dim = (
                await conn.execute(
                    select(vector_sets.c.dim).where(
                        vector_sets.c.chunk_set_id == chunk_set.id,
                        vector_sets.c.model_id == body.model_id,
                    )
                )
            ).scalar()
            if dim != body.dim:
                raise _invalid(
                    f"Model {body.model_id} trên máy chủ có {dim} chiều, không phải {body.dim}."
                )
        await conn.execute(
            pg_insert(chunk_vectors)
            .values(
                chunk_set_id=chunk_set.id,
                seq=bindparam("s"),
                model_id=body.model_id,
                embedding=cast(bindparam("e", type_=Text()), Vector()),
            )
            .on_conflict_do_nothing(),
            rows,
        )
        if created:
            await audit(
                conn,
                "vector_set.create",
                actor=session.username,
                user_id=session.user_id,
                object_type="document",
                object_id=sha256,
                ip=client_ip(request),
                detail={"model_id": body.model_id, "dim": body.dim},
            )
    if created:
        response.status_code = 201
    return PutResult(created=created)


@router.get("/documents/{sha256}/chunks")
async def get_chunks(
    sha256: DocSha,
    _session: SessionDep,
    engine: EngineDep,
    model_id: Annotated[str | None, Query(pattern=MODEL_ID_PATTERN)] = None,
) -> ChunkSetDownload:
    async with engine.connect() as conn:
        await _document(conn, sha256)
        chunk_set = (
            await conn.execute(select(chunk_sets).where(chunk_sets.c.document_sha256 == sha256))
        ).first()
        if chunk_set is None:
            raise ApiError(404, ErrorCode.NOT_FOUND, "Máy chủ nhóm chưa có chỉ mục của tài liệu.")
        stored = await conn.execute(
            select(chunks).where(chunks.c.chunk_set_id == chunk_set.id).order_by(chunks.c.seq)
        )
        items = [
            TeamChunk(
                seq=r.seq,
                page=r.page,
                printed_page=r.printed_page,
                heading=r.heading,
                text=r.text,
            )
            for r in stored
        ]
        dim: int | None = None
        vectors: list[VectorItem] = []
        if model_id:
            dim = (
                await conn.execute(
                    select(vector_sets.c.dim).where(
                        vector_sets.c.chunk_set_id == chunk_set.id,
                        vector_sets.c.model_id == model_id,
                    )
                )
            ).scalar()
            if dim is not None:
                rows = await conn.execute(
                    select(chunk_vectors.c.seq, cast(chunk_vectors.c.embedding, Text).label("v"))
                    .where(
                        chunk_vectors.c.chunk_set_id == chunk_set.id,
                        chunk_vectors.c.model_id == model_id,
                    )
                    .order_by(chunk_vectors.c.seq)
                )
                vectors = [VectorItem(seq=r.seq, data=encode_vector(r.v)) for r in rows]
    return ChunkSetDownload(
        chunker_version=chunk_set.chunker_version,
        chunk_set_sha256=chunk_set.content_sha256,
        params=chunk_set.params,
        chunks=items,
        model_id=model_id if dim is not None else None,
        dim=dim,
        vectors=vectors,
    )


# ------------------------------------------------------------------------------------ OCR pages


@router.put("/documents/{sha256}/pages")
async def put_pages(
    sha256: DocSha,
    body: PageSetUpload,
    session: Uploader,
    engine: EngineDep,
    request: Request,
    response: Response,
) -> PutResult:
    keys = [(p.page, p.engine) for p in body.pages]
    if len(set(keys)) != len(keys):
        raise _invalid("Trang OCR bị trùng (page, engine).")
    if big := [p.page for p in body.pages if len(json.dumps(p.data)) > MAX_OCR_PAGE_BYTES]:
        raise _invalid("Dữ liệu OCR của trang quá lớn.", [f"trang {n}" for n in big])
    async with engine.begin() as conn:
        meta = await _document(conn, sha256)
        if meta.page_count and (bad := [p.page for p in body.pages if p.page > meta.page_count]):
            raise _invalid(
                f"Trang OCR lớn hơn số trang ({meta.page_count}).", [f"trang {n}" for n in bad]
            )
        result = await conn.execute(
            select(document_pages.c.page, document_pages.c.engine).where(
                document_pages.c.document_sha256 == sha256,
                tuple_(document_pages.c.page, document_pages.c.engine).in_(keys),
            )
        )
        stored = {(r.page, r.engine) for r in result}
        new = [p for p in body.pages if (p.page, p.engine) not in stored]
        if not new:
            return PutResult(created=False)
        await conn.execute(
            pg_insert(document_pages).on_conflict_do_nothing(),
            [
                {
                    "document_sha256": sha256,
                    "page": p.page,
                    "engine": p.engine,
                    "data": p.data,
                    "uploaded_by": session.user_id,
                }
                for p in new
            ],
        )
        await audit(
            conn,
            "pages.create",
            actor=session.username,
            user_id=session.user_id,
            object_type="document",
            object_id=sha256,
            ip=client_ip(request),
            detail={"pages": len(new)},
        )
    response.status_code = 201
    return PutResult(created=True, detail=f"{len(new)} trang mới")


@router.get("/documents/{sha256}/pages")
async def get_pages(
    sha256: DocSha,
    _session: SessionDep,
    engine: EngineDep,
    start: Annotated[int, Query(ge=1, le=10_000)] = 1,
    end: Annotated[int | None, Query(ge=1, le=10_000)] = None,
) -> PageSetDownload:
    last = min(end or start + MAX_OCR_PAGES_PER_REQUEST - 1, start + MAX_OCR_PAGES_PER_REQUEST - 1)
    async with engine.connect() as conn:
        await _document(conn, sha256)
        rows = await conn.execute(
            select(document_pages.c.page, document_pages.c.engine, document_pages.c.data)
            .where(
                document_pages.c.document_sha256 == sha256,
                document_pages.c.page.between(start, last),
            )
            .order_by(document_pages.c.page, document_pages.c.engine)
        )
        return PageSetDownload(
            pages=[OcrPage(page=r.page, engine=r.engine, data=r.data) for r in rows]
        )
