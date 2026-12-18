"""Document ingestion: a BCTC file in, a :class:`DocumentMeta` and verified statements out.

Steps: hash the file (sha256 = document id) -> read pages (text layer, else OCR, cached) ->
find statement pages by title -> detect reporting period, template family (enterprise TT200 /
TT99 / bank), scope and audit status -> extract tables -> assemble facts with citations.

By default reading stops once the balance sheet, income statement and cash flow statement have
been seen and the notes begin: the numbers needed here live in the first pages, and a 170-page
bank report would otherwise spend minutes in OCR on notes (indexing the notes for retrieval is a
separate, later job).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import structlog

from spinx_backend.documents import EXTRACTOR_VERSION
from spinx_backend.documents.assemble import AssemblyResult, DocumentContext, assemble
from spinx_backend.documents.classify import (
    ReportPeriod,
    TitleMatch,
    detect_audit_status,
    detect_document_type,
    detect_regime,
    detect_report_period,
    detect_scope,
    match_title,
    period_id_for,
)
from spinx_backend.documents.layout import PageText, Row, group_rows
from spinx_backend.documents.numbers import NumberStyle, is_strong_amount
from spinx_backend.documents.ocr import OcrEngine
from spinx_backend.documents.pdf import PageCache, iter_pdf_pages, pdf_page_count
from spinx_backend.documents.statements import PageTable, extract_page_table
from spinx_backend.documents.text import fold
from spinx_contracts.common import TICKER_PATTERN
from spinx_contracts.documents import (
    DocumentMeta,
    IngestStatus,
    PageQuality,
    PageQualitySummary,
)
from spinx_contracts.financials import AccountingRegime, ReportScope, StatementType

log = structlog.get_logger(__name__)

ProgressFn = Callable[[str, int, int, str], None]  # stage, done, total, message
_CORE = {StatementType.BALANCE_SHEET, StatementType.INCOME_STATEMENT, StatementType.CASH_FLOW}
_TABLE_TYPES = _CORE | {StatementType.OFF_BALANCE_SHEET}
FRONT_PAGES = 6
MAX_PAGES_WITHOUT_STATEMENT = 3


class IngestError(Exception):
    """A document that cannot be ingested; the message is user-facing (Vietnamese)."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_FILE_TICKER = re.compile(r"^([A-Z0-9]{3})(?:[_\-\s.]|$)")


def ticker_from_file_name(name: str) -> str | None:
    match = _FILE_TICKER.match(Path(name).name.upper())
    return match.group(1) if match else None


@dataclass(slots=True)
class StatementPage:
    page: PageText
    title: TitleMatch


@dataclass(slots=True)
class IngestResult:
    meta: DocumentMeta
    assembly: AssemblyResult
    tables: list[PageTable]
    pages_read: int
    report: ReportPeriod | None
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Scan:
    statement_pages: list[StatementPage] = field(default_factory=list)
    front_lines: list[str] = field(default_factory=list)
    quality: Counter[PageQuality] = field(default_factory=Counter)
    pages_read: int = 0
    skipped: list[int] = field(default_factory=list)  # reconciliation / appendix pages


_RECONCILIATION = re.compile(r"\bphu luc\b|\bchenh l\w{0,2}ch\b|\bda cong b\w\b|\bso da bao cao\b")


def is_reconciliation(rows: list[Row], title: TitleMatch) -> bool:
    """An appendix restating prior figures ("Phụ lục: trình bày lại số liệu", columns
    "Đã công bố" / "Chênh lệch") reuses the statement titles; it is not the statement itself.
    Only the text above the title and the column headers (before the first amount) count."""
    for index, row in enumerate(rows):
        if index > title.row_index and any(
            is_strong_amount(b.text, NumberStyle.VN) and any(c.isdigit() for c in b.text)
            for b in row.boxes
        ):
            break
        if _RECONCILIATION.search(fold(row.text)):
            return True
    return False


def scan_pages(pages: Iterable[PageText], *, full: bool = False) -> _Scan:
    """Collect statement pages (and front-matter lines) until the statements are over."""
    scan = _Scan()
    seen: set[StatementType] = set()
    since_last = 0
    for page in pages:
        scan.pages_read += 1
        scan.quality[page.quality] += 1
        rows = group_rows(page.boxes)
        if page.page_number <= FRONT_PAGES or not seen:
            scan.front_lines.extend(r.text for r in rows[:60])
        title = match_title(rows, page.height)
        if title is not None and is_reconciliation(rows, title):
            scan.skipped.append(page.page_number)
            title = None
        if title is not None and title.statement_type in _TABLE_TYPES | {
            StatementType.EQUITY_CHANGES
        }:
            scan.statement_pages.append(StatementPage(page, title))
            seen.add(title.statement_type)
            since_last = 0
            continue
        since_last += 1
        if full or not seen >= _CORE:
            continue
        notes_started = title is not None and title.statement_type is StatementType.NOTES
        if notes_started or since_last >= MAX_PAGES_WITHOUT_STATEMENT:
            break
    return scan


def _quality_summary(counts: Counter[PageQuality]) -> PageQualitySummary:
    return PageQualitySummary(
        text_ok=counts[PageQuality.TEXT_OK],
        font_legacy=counts[PageQuality.FONT_LEGACY],
        scanned=counts[PageQuality.SCANNED],
        empty=counts[PageQuality.EMPTY],
    )


def ingest_pages(
    pages: Iterable[PageText],
    *,
    document_id: str,
    file_name: str,
    size_bytes: int,
    page_count: int | None,
    ticker: str,
    mime_type: str = "application/pdf",
    full_scan: bool = False,
    on_progress: ProgressFn | None = None,
) -> IngestResult:
    if not re.fullmatch(TICKER_PATTERN, ticker):
        raise IngestError(f"Mã cổ phiếu không hợp lệ: '{ticker}'.")
    scan = scan_pages(pages, full=full_scan)
    if on_progress:
        on_progress(
            "extracting", scan.pages_read, page_count or scan.pages_read, "Bóc tách bảng số liệu"
        )
    header_lines = [
        r.text
        for sp in scan.statement_pages
        for r in group_rows(sp.page.boxes)
        if r.y0 <= sp.page.height * 0.3
    ]
    report = detect_report_period(scan.front_lines[:200] + header_lines)
    regime = detect_regime(header_lines + scan.front_lines[:200], report)
    scope = detect_scope([sp.title.row.text for sp in scan.statement_pages] + scan.front_lines[:40])
    audit = detect_audit_status(scan.front_lines)
    tables: list[PageTable] = []
    for sp in scan.statement_pages:
        if sp.title.statement_type not in _TABLE_TYPES:
            continue  # statement of changes in equity: not extracted yet
        table = extract_page_table(
            sp.page, title=sp.title, expect_codes=regime is not AccountingRegime.BANK_SBV
        )
        if table is not None:
            tables.append(table)
    ctx = DocumentContext(
        document_id=document_id,
        file_name=file_name,
        ticker=ticker,
        regime=regime,
        scope=scope or ReportScope.CONSOLIDATED,
        audit_status=audit,
        report=report,
    )
    result = assemble(tables, ctx)
    warnings = list(result.warnings)
    if scan.skipped:
        pages_text = ", ".join(str(n) for n in scan.skipped)
        warnings.append(f"Bỏ qua các trang phụ lục/đối chiếu số liệu trình bày lại: {pages_text}.")
    if scope is None:
        warnings.append("Không xác định được phạm vi báo cáo; giả định hợp nhất.")
    if report is None:
        warnings.append("Không xác định được kỳ báo cáo của tài liệu.")
    found = {r.statement_type for r in result.runs}
    for kind in sorted(_CORE - found, key=lambda k: k.value):
        warnings.append(f"Không tìm thấy bảng {kind.value} trong tài liệu.")
    counts = result.status_counts()
    needs_review = bool(counts.get("conflict") or counts.get("missing") or (_CORE - found))
    meta = DocumentMeta(
        id=document_id,
        file_name=file_name,
        mime_type=mime_type,
        size_bytes=size_bytes,
        page_count=page_count,
        doc_type=detect_document_type(report),
        ticker=ticker,
        period=period_id_for(report.end, report.months) if report else None,
        scope=scope,
        audit_status=audit,
        regime=regime,
        ingest_status=IngestStatus.NEEDS_REVIEW if needs_review else IngestStatus.DONE,
        page_quality=_quality_summary(scan.quality),
        extractor_version=EXTRACTOR_VERSION,
        uploaded_at=dt.datetime.now(dt.UTC),
    )
    log.info(
        "document_ingested",
        document_id=document_id,
        file_name=file_name,
        ticker=ticker,
        regime=regime.value,
        period=meta.period,
        pages_read=scan.pages_read,
        tables=len(tables),
        facts=result.fact_count,
        statuses=counts,
        warnings=len(warnings),
    )
    return IngestResult(meta, result, tables, scan.pages_read, report, warnings)


def ingest_pdf(
    path: Path,
    *,
    ticker: str | None,
    ocr: OcrEngine | None,
    cache: PageCache | None,
    full_scan: bool = False,
    on_progress: ProgressFn | None = None,
    file_name: str | None = None,
) -> IngestResult:
    """``file_name``: the name the user knows the file by, when ``path`` is a stored copy."""
    file_name = file_name or path.name
    ticker = ticker or ticker_from_file_name(file_name)
    if ticker is None:
        raise IngestError(
            "Không xác định được mã cổ phiếu từ tên file; hãy chọn mã cổ phiếu khi tải tài liệu."
        )
    document_id = sha256_file(path)
    page_count = pdf_page_count(path)

    def pages() -> Iterable[PageText]:
        for page in iter_pdf_pages(path, doc_id=document_id, ocr=ocr, cache=cache):
            if on_progress:
                on_progress(
                    "reading", page.page_number, page_count, f"Đọc trang {page.page_number}"
                )
            yield page

    return ingest_pages(
        pages(),
        document_id=document_id,
        file_name=file_name,
        size_bytes=path.stat().st_size,
        page_count=page_count,
        ticker=ticker.upper(),
        full_scan=full_scan,
        on_progress=on_progress,
    )
