"""``EXTRACTOR_VERSION`` must change whenever the extraction output changes.

Clients sharing facts through the team server keep the fact set with the higher version
(ADR 0011), so an output change without a version bump would leave stale facts in place. This
test fingerprints what the pipeline extracts from the synthetic reports; when it fails:

1. check that the change in output is intended (the other document tests say what changed);
2. bump ``EXTRACTOR_VERSION`` in ``spinx_backend/documents/__init__.py``;
3. add the new version with the printed fingerprint to ``FINGERPRINTS``.
"""

from __future__ import annotations

import hashlib
import json

from spinx_backend.documents import EXTRACTOR_VERSION
from spinx_backend.documents.ingest import ingest_pages
from tests.pagebuilder import Row
from tests.synthetic_report import BALANCE_SHEET, enterprise_report

#: version -> fingerprint of the synthetic reports' extraction output under that version
FINGERPRINTS = {
    1: "6751a0a1da0bfc6007ffa32c24d364fbc624ecd9e5615016d8ba4ecbb1c46ed9",
}


def _misread(rows: list[Row], code: str, value: str) -> list[Row]:
    """The same statement with one amount misread (exercises conflict detection and notes)."""
    return [(r[0], r[1], r[2], value, r[4]) if r[0] == code else r for r in rows]


def _fingerprint() -> str:
    outputs = []
    variants = [
        enterprise_report(),
        enterprise_report(_misread(BALANCE_SHEET, "131", "460.000.000")),
    ]
    for pages in variants:
        result = ingest_pages(
            pages,
            document_id="ab" * 32,
            file_name="ABC_BCTC.pdf",
            size_bytes=1234,
            page_count=len(pages),
            ticker="ABC",
        )
        meta = result.meta.model_dump(mode="json", exclude={"uploaded_at", "extractor_version"})
        statements = [s.model_dump(mode="json") for s in result.assembly.statements]
        outputs.append({"meta": meta, "statements": statements, "warnings": result.warnings})
    canonical = json.dumps(outputs, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_extraction_output_matches_the_extractor_version() -> None:
    actual = _fingerprint()
    expected = FINGERPRINTS.get(EXTRACTOR_VERSION)
    assert actual == expected, (
        f"Kết quả bóc tách đã đổi (fingerprint {actual}). Nếu thay đổi là chủ ý: tăng "
        f"EXTRACTOR_VERSION (đang là {EXTRACTOR_VERSION}) và thêm phiên bản mới cùng fingerprint "
        "này vào FINGERPRINTS."
    )


def test_ingested_documents_record_the_extractor_version() -> None:
    pages = enterprise_report()
    result = ingest_pages(
        pages,
        document_id="cd" * 32,
        file_name="X.pdf",
        size_bytes=1,
        page_count=len(pages),
        ticker="ABC",
    )
    assert result.meta.extractor_version == EXTRACTOR_VERSION


def test_versions_only_grow() -> None:
    assert max(FINGERPRINTS) == EXTRACTOR_VERSION
