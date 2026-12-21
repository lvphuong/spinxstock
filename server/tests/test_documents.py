"""Documents API: registration, the original file, fact sets, chunks with vectors, OCR pages."""

from __future__ import annotations

import base64
import hashlib
import struct
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from spinx_contracts.common import ErrorBody, ErrorCode
from spinx_contracts.documents import (
    EXTRACTOR_VERSION,
    DocumentMeta,
    DocumentType,
    IngestStatus,
)
from spinx_contracts.team import (
    ChunkSetDownload,
    DocumentCheckResponse,
    FactSetDownload,
    PageSetDownload,
    PutResult,
    TeamChunk,
    TeamDocument,
    TeamRole,
    chunk_set_digest,
)
from spinx_server.app import create_app
from spinx_server.db import audit_log
from tests.conftest import bearer, client_for, make_user, settings_for, token_for

PDF = b"%PDF-1.7\n" + b"x" * 5000 + b"\n%%EOF\n"
SHA = hashlib.sha256(PDF).hexdigest()


def error(response: httpx.Response) -> ErrorBody:
    return ErrorBody.model_validate(response.json())


def meta_for(content: bytes = PDF, **overrides: Any) -> dict[str, Any]:
    sha = hashlib.sha256(content).hexdigest()
    meta = DocumentMeta(
        id=sha,
        file_name="HPG_2025Q3.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        page_count=40,
        doc_type=DocumentType.BCTC_QUARTERLY,
        ticker="HPG",
        period="2025Q3",
        ingest_status=IngestStatus.DONE,
        extractor_version=3,
        uploaded_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    return {"meta": {**meta.model_dump(mode="json"), **overrides}}


def fact(
    sha: str = SHA, code: str = "BS.TOTAL_ASSETS", value: str = "1000", **kw: Any
) -> dict[str, Any]:
    data = {
        "id": f"{sha[:12]}-bs-{code}-2025Q3",
        "ticker": "HPG",
        "period": "2025Q3",
        "statement_type": "balance_sheet",
        "scope": "consolidated",
        "regime": "TT200_2014",
        "line_item": {"canonical_code": code, "label_vi": "Tổng tài sản", "source_code": "270"},
        "value": value,
        "unit": "VND",
        "status": "verified",
        "sources": [
            {"kind": "document", "document_id": sha, "file_name": "HPG_2025Q3.pdf", "page": 3}
        ],
    }
    data.update(kw)
    return data


def vector(*values: float) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}f", *values)).decode()


@pytest.fixture
async def member(client: httpx.AsyncClient, engine: AsyncEngine) -> dict[str, str]:
    await make_user(engine, "alice", role=TeamRole.MEMBER)
    return bearer(await token_for(client, "alice"))


async def register(client: httpx.AsyncClient, auth: dict[str, str], content: bytes = PDF) -> str:
    response = await client.put(
        f"/api/v1/documents/{hashlib.sha256(content).hexdigest()}",
        json=meta_for(content),
        headers=auth,
    )
    assert response.status_code in (200, 201), response.text
    return hashlib.sha256(content).hexdigest()


async def test_everything_needs_a_session(client: httpx.AsyncClient) -> None:
    for method, path in (
        ("GET", f"/api/v1/documents/{SHA}"),
        ("GET", "/api/v1/tickers/HPG/documents"),
        ("PUT", f"/api/v1/documents/{SHA}"),
        ("GET", f"/api/v1/documents/{SHA}/file"),
    ):
        response = await client.request(method, path)
        assert response.status_code == 401, (method, path)


async def test_register_is_idempotent_and_first_wins(
    client: httpx.AsyncClient, member: dict[str, str], engine: AsyncEngine
) -> None:
    first = await client.put(f"/api/v1/documents/{SHA}", json=meta_for(), headers=member)
    assert first.status_code == 201
    assert PutResult.model_validate(first.json()).created
    again = await client.put(
        f"/api/v1/documents/{SHA}",
        json=meta_for(file_name="renamed.pdf"),
        headers=member,
    )
    assert again.status_code == 200
    assert not PutResult.model_validate(again.json()).created
    listed = await client.get("/api/v1/tickers/HPG/documents", headers=member)
    (doc,) = [TeamDocument.model_validate(d) for d in listed.json()]
    assert doc.meta.file_name == "HPG_2025Q3.pdf"
    assert doc.uploaded_by == "Alice"
    assert not doc.has_file
    assert doc.fact_set_version is None
    assert doc.chunker_version is None
    async with engine.connect() as conn:
        actions = list((await conn.execute(select(audit_log.c.action))).scalars())
    assert actions.count("document.create") == 1


async def test_register_checks_the_meta(client: httpx.AsyncClient, member: dict[str, str]) -> None:
    other = "f" * 64
    response = await client.put(f"/api/v1/documents/{other}", json=meta_for(), headers=member)
    assert response.status_code == 422
    huge = await client.put(
        f"/api/v1/documents/{SHA}", json=meta_for(size_bytes=10**12), headers=member
    )
    assert huge.status_code == 422
    extra = meta_for()
    extra["meta"]["unexpected"] = 1
    assert (
        await client.put(f"/api/v1/documents/{SHA}", json=extra, headers=member)
    ).status_code == 422
    bad_path = await client.put("/api/v1/documents/NOT-A-HASH", json=meta_for(), headers=member)
    assert bad_path.status_code == 422


async def test_readers_cannot_upload(client: httpx.AsyncClient, engine: AsyncEngine) -> None:
    await make_user(engine, "eve", role=TeamRole.READER)
    reader = bearer(await token_for(client, "eve"))
    response = await client.put(f"/api/v1/documents/{SHA}", json=meta_for(), headers=reader)
    assert response.status_code == 403
    assert error(response).code is ErrorCode.FORBIDDEN
    assert (await client.get("/api/v1/tickers/HPG/documents", headers=reader)).status_code == 200


async def test_file_upload_and_download(
    client: httpx.AsyncClient, member: dict[str, str], settings: Any
) -> None:
    await register(client, member)
    upload = await client.put(f"/api/v1/documents/{SHA}/file", content=PDF, headers=member)
    assert upload.status_code == 201, upload.text
    assert (settings.blob_dir / SHA[:2] / SHA).read_bytes() == PDF
    again = await client.put(f"/api/v1/documents/{SHA}/file", content=PDF, headers=member)
    assert again.status_code == 200
    assert not PutResult.model_validate(again.json()).created

    download = await client.get(f"/api/v1/documents/{SHA}/file", headers=member)
    assert download.status_code == 200
    assert download.content == PDF
    assert download.headers["content-type"] == "application/octet-stream"
    assert download.headers["content-disposition"].startswith("attachment")
    partial = await client.get(
        f"/api/v1/documents/{SHA}/file", headers={**member, "Range": "bytes=0-4"}
    )
    assert partial.status_code == 206
    assert partial.content == b"%PDF-"
    doc = TeamDocument.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}", headers=member)).json()
    )
    assert doc.has_file


async def test_file_upload_is_checked(
    client: httpx.AsyncClient, member: dict[str, str], settings: Any
) -> None:
    unregistered = await client.put(f"/api/v1/documents/{SHA}/file", content=PDF, headers=member)
    assert unregistered.status_code == 404
    await register(client, member)
    tampered = PDF.replace(b"x", b"y", 1)
    wrong_hash = await client.put(f"/api/v1/documents/{SHA}/file", content=tampered, headers=member)
    assert wrong_hash.status_code == 422
    assert "SHA-256" in error(wrong_hash).message

    exe = b"MZ\x90\x00" + b"x" * 100
    exe_sha = await register(client, member, exe)
    not_pdf = await client.put(f"/api/v1/documents/{exe_sha}/file", content=exe, headers=member)
    assert not_pdf.status_code == 422
    assert "PDF" in error(not_pdf).message
    # nothing half-written is left behind
    blobs = settings.blob_dir
    assert not any(p.is_file() for p in blobs.rglob("*") if ".tmp" not in p.parts)
    assert not any((blobs / ".tmp").iterdir())


async def test_file_size_limit(engine: AsyncEngine, database_url: str, tmp_path: Any) -> None:
    settings = settings_for(database_url, blob_dir=tmp_path, max_file_mb=1)
    app = create_app(settings)
    big = b"%PDF-" + b"x" * (1024 * 1024 + 10)
    async with app.router.lifespan_context(app), client_for(app) as client:
        await make_user(engine, "alice")
        auth = bearer(await token_for(client, "alice"))
        sha = hashlib.sha256(big).hexdigest()
        meta = meta_for(big, size_bytes=1000)
        assert (
            await client.put(f"/api/v1/documents/{sha}", json=meta, headers=auth)
        ).status_code == 201

        async def stream() -> Any:  # no Content-Length: the limit is counted as bytes arrive
            for i in range(0, len(big), 64 * 1024):
                yield big[i : i + 64 * 1024]

        response = await client.put(f"/api/v1/documents/{sha}/file", content=stream(), headers=auth)
        assert response.status_code == 413
        declared = await client.put(f"/api/v1/documents/{sha}/file", content=big, headers=auth)
        assert declared.status_code == 413
    assert not list(tmp_path.glob("??/*"))


async def test_body_limits_per_route(engine: AsyncEngine, database_url: str, tmp_path: Any) -> None:
    settings = settings_for(database_url, blob_dir=tmp_path, max_body_mb=1, max_bulk_mb=2)
    app = create_app(settings)
    async with app.router.lifespan_context(app), client_for(app) as client:
        await make_user(engine, "alice")
        auth = bearer(await token_for(client, "alice"))
        await register(client, auth)
        padding = "x" * (1536 * 1024)  # 1.5 MB: over the plain limit, under the bulk one
        check = await client.post(
            "/api/v1/documents/check", json={"sha256": [SHA], "pad": padding}, headers=auth
        )
        assert check.status_code == 413
        facts = await client.put(
            f"/api/v1/documents/{SHA}/fact-sets/3",
            json={"facts": [], "warnings": [padding[:400]] * 1},
            headers=auth,
        )
        assert facts.status_code == 201
        too_big = await client.put(
            f"/api/v1/documents/{SHA}/chunks",
            json={
                "chunker_version": 1,
                "chunks": [{"seq": 0, "page": 1, "text": "y" * 20000}] * 120,
            },
            headers=auth,
        )
        assert too_big.status_code == 413


async def test_fact_set_round_trip_and_versions(
    client: httpx.AsyncClient, member: dict[str, str], engine: AsyncEngine
) -> None:
    await register(client, member)
    body = {"facts": [fact(), fact(code="BS.TOTAL_EQUITY", value="400")], "warnings": ["w"]}
    created = await client.put(f"/api/v1/documents/{SHA}/fact-sets/3", json=body, headers=member)
    assert created.status_code == 201, created.text
    same = await client.put(f"/api/v1/documents/{SHA}/fact-sets/3", json=body, headers=member)
    assert same.status_code == 200
    assert PutResult.model_validate(same.json()).detail is None
    clash = {"facts": [fact(value="999")], "warnings": []}
    conflict = await client.put(f"/api/v1/documents/{SHA}/fact-sets/3", json=clash, headers=member)
    assert conflict.status_code == 200
    assert "giữ bản đầu" in (PutResult.model_validate(conflict.json()).detail or "")

    latest = FactSetDownload.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}/fact-sets/latest", headers=member)).json()
    )
    assert latest.extractor_version == 3
    assert [str(f.value) for f in latest.facts] == ["1000", "400"]
    assert latest.warnings == ["w"]
    assert latest.uploaded_by == "Alice"

    newer = {"facts": [fact(value="1001")], "warnings": []}
    assert (
        await client.put(f"/api/v1/documents/{SHA}/fact-sets/4", json=newer, headers=member)
    ).status_code == 201
    latest = FactSetDownload.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}/fact-sets/latest", headers=member)).json()
    )
    assert latest.extractor_version == 4
    assert [str(f.value) for f in latest.facts] == ["1001"]
    doc = TeamDocument.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}", headers=member)).json()
    )
    assert doc.fact_set_version == 4
    async with engine.connect() as conn:
        actions = list((await conn.execute(select(audit_log.c.action))).scalars())
    assert actions.count("fact_set.create") == 2
    assert actions.count("fact_set.conflict") == 1


async def test_fact_sets_from_an_unknown_extractor_are_refused(
    engine: AsyncEngine, database_url: str, tmp_path: Any
) -> None:
    """A member cannot claim a version no app has yet: a newer version replaces the facts on
    every machine (team/sync.py), so an invented one would win everywhere, for good."""
    await make_user(engine, "alice", role=TeamRole.MEMBER)
    app = create_app(settings_for(database_url, blob_dir=tmp_path, max_extractor_version=None))
    assert app.state.settings.max_extractor_version == EXTRACTOR_VERSION
    async with app.router.lifespan_context(app), client_for(app) as client:
        auth = bearer(await token_for(client, "alice"))
        await register(client, auth)
        body = {"facts": [fact()], "warnings": []}
        url = f"/api/v1/documents/{SHA}/fact-sets"
        known = await client.put(f"{url}/{EXTRACTOR_VERSION}", json=body, headers=auth)
        assert known.status_code == 201, known.text
        invented = await client.put(f"{url}/{EXTRACTOR_VERSION + 1}", json=body, headers=auth)
        assert invented.status_code == 422
        assert "mới hơn" in error(invented).message


@pytest.mark.parametrize(
    "bad",
    [
        fact(id="0123456789ab-bs-x-2025Q3"),  # id of another document
        fact(ticker="FPT"),
        fact(
            sources=[{"kind": "document", "document_id": "e" * 64, "file_name": "x.pdf", "page": 1}]
        ),
    ],
    ids=["foreign-id", "other-ticker", "foreign-source"],
)
async def test_fact_set_must_belong_to_the_document(
    client: httpx.AsyncClient, member: dict[str, str], bad: dict[str, Any]
) -> None:
    await register(client, member)
    response = await client.put(
        f"/api/v1/documents/{SHA}/fact-sets/3", json={"facts": [bad]}, headers=member
    )
    assert response.status_code == 422
    assert error(response).detail


async def test_fact_set_rejects_duplicates_and_unknown_documents(
    client: httpx.AsyncClient, member: dict[str, str]
) -> None:
    missing = await client.put(
        f"/api/v1/documents/{SHA}/fact-sets/3", json={"facts": [fact()]}, headers=member
    )
    assert missing.status_code == 404
    await register(client, member)
    twice = await client.put(
        f"/api/v1/documents/{SHA}/fact-sets/3", json={"facts": [fact(), fact()]}, headers=member
    )
    assert twice.status_code == 422
    none_yet = await client.get(f"/api/v1/documents/{SHA}/fact-sets/latest", headers=member)
    assert none_yet.status_code == 404


def digest(chunk_body: dict[str, Any]) -> str:
    return chunk_set_digest(TeamChunk.model_validate(c) for c in chunk_body["chunks"])


async def test_chunks_and_vectors(client: httpx.AsyncClient, member: dict[str, str]) -> None:
    await register(client, member)
    chunk_body = {
        "chunker_version": 1,
        "params": {"chunk_chars": 1200},
        "chunks": [
            {"seq": 0, "page": 1, "heading": "I. Tổng quan", "text": "Doanh thu tăng"},
            {"seq": 1, "page": 2, "printed_page": "5", "text": "Lợi nhuận giảm"},
        ],
    }
    created = await client.put(f"/api/v1/documents/{SHA}/chunks", json=chunk_body, headers=member)
    assert created.status_code == 201, created.text
    url = f"/api/v1/documents/{SHA}/chunks"
    again = PutResult.model_validate(
        (await client.put(url, json=chunk_body, headers=member)).json()
    )
    assert (again.created, again.detail) == (False, None)
    # another member chunked the document differently: the first set stays, and says so
    other = {"chunker_version": 1, "chunks": [{"seq": 0, "page": 1, "text": "Khác"}]}
    kept = PutResult.model_validate((await client.put(url, json=other, headers=member)).json())
    assert not kept.created
    assert kept.detail

    vectors = {
        "chunker_version": 1,
        "chunk_set_sha256": digest(other),  # computed from the set the server does not hold
        "model_id": "ollama:bge-m3",
        "dim": 3,
        "vectors": [{"seq": 0, "data": vector(0.25, -0.5, 1.0)}],
    }
    mismatch = await client.put(f"/api/v1/documents/{SHA}/vectors", json=vectors, headers=member)
    assert mismatch.status_code == 409
    vectors["chunk_set_sha256"] = digest(chunk_body)
    first = await client.put(f"/api/v1/documents/{SHA}/vectors", json=vectors, headers=member)
    assert first.status_code == 201, first.text
    vectors["vectors"] = [
        {"seq": 0, "data": vector(9, 9, 9)},  # already stored: the first one stays
        {"seq": 1, "data": vector(0.125, 0.0, -2.0)},
    ]
    second = await client.put(f"/api/v1/documents/{SHA}/vectors", json=vectors, headers=member)
    assert second.status_code == 200, second.text

    plain = ChunkSetDownload.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}/chunks", headers=member)).json()
    )
    assert [c.text for c in plain.chunks] == ["Doanh thu tăng", "Lợi nhuận giảm"]
    assert plain.vectors == []
    assert plain.model_id is None
    assert plain.params == {"chunk_chars": 1200}
    assert plain.chunk_set_sha256 == digest(chunk_body)
    with_vectors = ChunkSetDownload.model_validate(
        (
            await client.get(
                f"/api/v1/documents/{SHA}/chunks",
                params={"model_id": "ollama:bge-m3"},
                headers=member,
            )
        ).json()
    )
    assert with_vectors.dim == 3
    assert [v.data for v in with_vectors.vectors] == [
        vector(0.25, -0.5, 1.0),
        vector(0.125, 0.0, -2.0),
    ]
    other_model = ChunkSetDownload.model_validate(
        (
            await client.get(
                f"/api/v1/documents/{SHA}/chunks", params={"model_id": "voyage-4"}, headers=member
            )
        ).json()
    )
    assert other_model.vectors == []
    assert other_model.model_id is None
    doc = TeamDocument.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}", headers=member)).json()
    )
    assert (doc.chunker_version, doc.chunk_count, doc.vector_models) == (1, 2, ["ollama:bge-m3"])
    assert doc.chunk_set_sha256 == digest(chunk_body)

    # a newer chunker replaces the set, and the vectors of the old set go with it
    newer = {"chunker_version": 2, "chunks": [{"seq": 0, "page": 1, "text": "Mới"}]}
    assert (
        await client.put(f"/api/v1/documents/{SHA}/chunks", json=newer, headers=member)
    ).status_code == 201
    doc = TeamDocument.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}", headers=member)).json()
    )
    assert (doc.chunker_version, doc.chunk_count, doc.vector_models) == (2, 1, [])
    stale = await client.put(f"/api/v1/documents/{SHA}/vectors", json=vectors, headers=member)
    assert stale.status_code == 409


async def test_chunks_and_vectors_are_checked(
    client: httpx.AsyncClient, member: dict[str, str]
) -> None:
    await register(client, member)
    beyond = {"chunker_version": 1, "chunks": [{"seq": 0, "page": 41, "text": "x"}]}
    response = await client.put(f"/api/v1/documents/{SHA}/chunks", json=beyond, headers=member)
    assert response.status_code == 422  # the document has 40 pages
    twice = {
        "chunker_version": 1,
        "chunks": [{"seq": 0, "page": 1, "text": "a"}, {"seq": 0, "page": 2, "text": "b"}],
    }
    assert (
        await client.put(f"/api/v1/documents/{SHA}/chunks", json=twice, headers=member)
    ).status_code == 422
    ok = {"chunker_version": 1, "chunks": [{"seq": 0, "page": 1, "text": "a"}]}
    assert (
        await client.put(f"/api/v1/documents/{SHA}/chunks", json=ok, headers=member)
    ).status_code == 201

    def body(**kw: Any) -> dict[str, Any]:
        return {
            "chunker_version": 1,
            "chunk_set_sha256": digest(ok),
            "model_id": "m",
            "dim": 2,
            "vectors": [{"seq": 0, "data": vector(1, 2)}],
        } | kw

    for bad in (
        body(vectors=[{"seq": 0, "data": vector(1, 2, 3)}]),  # wrong length
        body(vectors=[{"seq": 0, "data": "not base64!"}]),
        body(vectors=[{"seq": 0, "data": vector(float("nan"), 1)}]),
        body(vectors=[{"seq": 7, "data": vector(1, 2)}]),  # no such chunk
    ):
        response = await client.put(f"/api/v1/documents/{SHA}/vectors", json=bad, headers=member)
        assert response.status_code == 422, bad
    assert (
        await client.put(f"/api/v1/documents/{SHA}/vectors", json=body(), headers=member)
    ).status_code == 201
    other_dim = body(dim=3, vectors=[{"seq": 0, "data": vector(1, 2, 3)}])
    assert (
        await client.put(f"/api/v1/documents/{SHA}/vectors", json=other_dim, headers=member)
    ).status_code == 422


async def test_ocr_pages(client: httpx.AsyncClient, member: dict[str, str]) -> None:
    await register(client, member)
    page = {"page": 3, "engine": "rapidocr-3.10", "data": {"lines": [{"text": "Tổng"}]}}
    first = await client.put(
        f"/api/v1/documents/{SHA}/pages", json={"pages": [page]}, headers=member
    )
    assert first.status_code == 201
    replay = {"pages": [page | {"data": {"lines": []}}, page | {"page": 4}]}
    second = await client.put(f"/api/v1/documents/{SHA}/pages", json=replay, headers=member)
    assert second.status_code == 201
    assert PutResult.model_validate(second.json()).detail == "1 trang mới"
    downloaded = PageSetDownload.model_validate(
        (
            await client.get(
                f"/api/v1/documents/{SHA}/pages", params={"start": 1, "end": 3}, headers=member
            )
        ).json()
    )
    assert [(p.page, p.data) for p in downloaded.pages] == [(3, page["data"])]
    beyond = {"pages": [page | {"page": 99}]}
    assert (
        await client.put(f"/api/v1/documents/{SHA}/pages", json=beyond, headers=member)
    ).status_code == 422
    doc = TeamDocument.model_validate(
        (await client.get(f"/api/v1/documents/{SHA}", headers=member)).json()
    )
    assert doc.ocr_pages == 2


async def test_check_lists_only_known_documents(
    client: httpx.AsyncClient, member: dict[str, str]
) -> None:
    await register(client, member)
    response = await client.post(
        "/api/v1/documents/check", json={"sha256": [SHA, "a" * 64]}, headers=member
    )
    found = DocumentCheckResponse.model_validate(response.json())
    assert [d.meta.id for d in found.documents] == [SHA]
    empty = await client.post("/api/v1/documents/check", json={"sha256": []}, headers=member)
    assert empty.status_code == 422
