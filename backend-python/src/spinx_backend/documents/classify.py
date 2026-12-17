"""Recognise statement pages and document-level attributes from (possibly OCR'd) text.

Titles are matched fuzzily on folded text because OCR drops diacritics and letters
("BÁO CÁO KẾT QUẢ HOẠT ĐỘNG" -> "bao cao ket qua hoat dng").
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from spinx_backend.contracts.documents import DocumentType
from spinx_backend.contracts.financials import (
    AccountingRegime,
    AuditStatus,
    ReportScope,
    StatementType,
)
from spinx_backend.documents.layout import PageText, Row, group_rows
from spinx_backend.documents.text import fold, similarity

TITLE_PHRASES: dict[StatementType, tuple[str, ...]] = {
    StatementType.BALANCE_SHEET: ("bang can doi ke toan", "bao cao tinh hinh tai chinh"),
    StatementType.INCOME_STATEMENT: (
        "bao cao ket qua hoat dong kinh doanh",
        "bao cao ket qua kinh doanh",
        "bao cao ket qua hoat dong",  # banks: "Báo cáo kết quả hoạt động hợp nhất"
    ),
    StatementType.CASH_FLOW: ("bao cao luu chuyen tien te",),
    StatementType.EQUITY_CHANGES: (
        "bao cao tinh hinh bien dong von chu so huu",
        "bao cao bien dong von chu so huu",
    ),
    StatementType.NOTES: ("thuyet minh bao cao tai chinh",),
}
TITLE_MIN_SIMILARITY = 0.84
TITLE_ZONE = 0.4  # titles sit in the top 40 % of the page
_CONTINUED = ("tiep theo", "tiep")
# "hợp nhất", OCR'd as "hqp nhat", "hcp nhat", "hq p nhat" (apostrophe split)
_SCOPE_CONSOLIDATED = re.compile(r"\bh\w{0,2}\s?\w?p nh\w{0,2}t\b")
_SCOPE_SEPARATE = re.compile(r"\b(rieng|rieng le|cong ty me)\b")


@dataclass(frozen=True, slots=True)
class TitleMatch:
    statement_type: StatementType
    row_index: int
    row: Row
    score: float
    continued: bool
    scope: ReportScope | None


def _best_window(text: str, phrase: str) -> float:
    """Similarity of ``phrase`` to the window at the start of ``text`` (or after one short
    leading token such as an OCR'd logo fragment)."""
    words = text.split()
    best = 0.0
    for skip in range(min(2, len(words))):
        candidate = " ".join(words[skip:])[: len(phrase)]
        best = max(best, similarity(candidate, phrase))
    return best


def match_title(rows: list[Row], page_height: float) -> TitleMatch | None:
    best: TitleMatch | None = None
    for index, row in enumerate(rows):
        if row.y0 > page_height * TITLE_ZONE:
            break
        # The title often shares a line with the form reference on the right ("Mẫu B03a",
        # "ngày 31 tháng 12 năm 2014 của..."): try the whole line and each box on its own.
        candidates = {fold(row.text)} | {fold(b.text) for b in row.boxes}
        for statement, phrases in TITLE_PHRASES.items():
            for phrase, folded in ((p, f) for p in phrases for f in candidates):
                if len(folded) > len(phrase) + 40:  # prose that mentions a statement
                    continue
                score = _best_window(folded, phrase)
                if score >= TITLE_MIN_SIMILARITY and (best is None or score > best.score):
                    tail = folded[len(phrase) - 4 :]
                    scope = None
                    if _SCOPE_CONSOLIDATED.search(tail):
                        scope = ReportScope.CONSOLIDATED
                    elif _SCOPE_SEPARATE.search(tail):
                        scope = ReportScope.SEPARATE
                    best = TitleMatch(
                        statement,
                        index,
                        row,
                        score,
                        continued=any(c in tail for c in _CONTINUED),
                        scope=scope,
                    )
    return best


# ------------------------------------------------------------------------------ dates & period

_DATE_WORDS = re.compile(r"ngay\s*(\d{1,2})\s*thang\s*(\d{1,2})\s*n\w{0,2}m?\s*(\d{4})")
_DATE_SLASH = re.compile(r"\b(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4})\b")
_DATE_FOLDED = re.compile(r"\b(\d{1,2}) (\d{1,2}) (\d{4})\b")  # "30/09/2026" after fold()
_RANGE = re.compile(
    r"tu\s*ngay\s*(\d{1,2})\s*thang\s*(\d{1,2})\s*n\w{0,2}m?\s*(\d{4}).{0,12}?"
    r"(?:den|d[e]?n)\s*ngay\s*(\d{1,2})\s*thang\s*(\d{1,2})\s*n\w{0,2}m?\s*(\d{4})"
)


def _safe_date(year: str, month: str, day: str) -> dt.date | None:
    try:
        return dt.date(int(year), int(month), int(day))
    except ValueError:
        return None


def find_dates(folded: str) -> list[dt.date]:
    out: list[dt.date] = []
    for d, m, y in _DATE_WORDS.findall(folded):
        if (date := _safe_date(y, m, d)) is not None:
            out.append(date)
    for d, m, y in _DATE_SLASH.findall(folded) or _DATE_FOLDED.findall(folded):
        if (date := _safe_date(y, m, d)) is not None:
            out.append(date)
    return out


@dataclass(frozen=True, slots=True)
class ReportPeriod:
    """The reporting period of a document: its end date and the length of the YTD period."""

    end: dt.date
    months: int  # 3, 6, 9 or 12

    @property
    def fiscal_year(self) -> int:
        return self.end.year

    @property
    def quarter(self) -> int:
        return (self.end.month - 1) // 3 + 1


def _months_between(start: dt.date, end: dt.date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month + 1


def detect_report_period(texts: list[str]) -> ReportPeriod | None:
    """From cover/statement header lines: '... từ ngày 01 tháng 01 năm 2026 đến ngày 30 tháng
    09 năm 2026' (9 months), '... năm tài chính kết thúc ngày 31 tháng 12 năm 2025' (12)."""
    ranges: list[ReportPeriod] = []
    ends: list[dt.date] = []
    annual_hint = False
    # Joined as well: "từ ngày ..." and "đến ngày ..." are often on two lines.
    for text in [*texts, " ".join(texts)]:
        folded = fold(text)
        for match in _RANGE.finditer(folded):
            start = _safe_date(match.group(3), match.group(2), match.group(1))
            end = _safe_date(match.group(6), match.group(5), match.group(4))
            if start and end and end > start:
                ranges.append(ReportPeriod(end, _months_between(start, end)))
        if "nam tai chinh" in folded or "cho nam" in folded:
            annual_hint = True
        ends.extend(find_dates(folded))
    if ranges:
        return max(ranges, key=lambda r: (r.end, r.months))
    quarter_ends = [d for d in ends if (d.month, d.day) in {(3, 31), (6, 30), (9, 30), (12, 31)}]
    if not quarter_ends:
        return None
    end = max(quarter_ends)
    if annual_hint or end.month == 12:
        return ReportPeriod(end, 12)
    return ReportPeriod(end, end.month)


def period_id_for(end: dt.date, months: int, semiannual_doc: bool = False) -> str | None:
    """PeriodId for a flow period of ``months`` ending at ``end`` (calendar fiscal years)."""
    if (end.month, end.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}:
        return None
    year = end.year
    if months == 12 and end.month == 12:
        return f"{year}FY"
    if months == 3:
        return f"{year}Q{(end.month - 1) // 3 + 1}"
    if months == 6 and end.month == 6:
        return f"{year}H1"
    if months == 9 and end.month == 9:
        return f"{year}9M"
    if months == 6 and end.month == 12 and semiannual_doc:
        return f"{year}H2"
    return None


def point_period_id(date: dt.date, report: ReportPeriod | None, semiannual_doc: bool) -> str | None:
    """PeriodId for a balance at ``date``: the period that ends on it. An opening balance at
    01/01 is the closing balance of the previous year (TT99 comparatives are dated 01/01/2026)."""
    if (date.month, date.day) == (1, 1):
        date = date - dt.timedelta(days=1)
    if (date.month, date.day) == (12, 31):
        return f"{date.year}FY"
    if (date.month, date.day) == (6, 30) and semiannual_doc:
        return f"{date.year}H1"
    if (date.month, date.day) in {(3, 31), (6, 30), (9, 30)}:
        return f"{date.year}Q{(date.month - 1) // 3 + 1}"
    _ = report
    return None


# ------------------------------------------------------------------------------ document attributes


def detect_regime(texts: list[str], report: ReportPeriod | None) -> AccountingRegime:
    """Template family. Banks and securities firms by their form codes / vocabulary; enterprises
    by circular reference, else by fiscal year (TT99 is mandatory from FY2026)."""
    joined = " ".join(fold(t) for t in texts)
    if (
        re.search(r"\btctd\b", joined)
        or "to chuc tin dung" in joined
        or ("cho vay khach hang" in joined and "tien gui cua khach hang" in joined)
    ):
        return AccountingRegime.BANK_SBV
    if re.search(r"\bctck\b", joined) or "cong ty chung khoan" in joined:
        return AccountingRegime.SECURITIES_TT334
    if "du phong nghiep vu" in joined and "bao hiem" in joined:
        return AccountingRegime.INSURANCE
    if re.search(r"\b99\s*2025\s*tt\s*btc\b", joined):
        return AccountingRegime.TT99_2025
    if re.search(r"\b200\s*2014\s*tt\s*btc\b", joined) and (
        report is None or report.end.year < 2026
    ):
        return AccountingRegime.TT200_2014
    if report is not None:
        return (
            AccountingRegime.TT99_2025 if report.end.year >= 2026 else AccountingRegime.TT200_2014
        )
    if "bao cao tinh hinh tai chinh" in joined:
        return AccountingRegime.TT99_2025
    return AccountingRegime.TT200_2014


_AUDITED = re.compile(
    r"bao cao kiem toan d\w{0,2}c? l\w{0,2}p|y kien cua kiem toan vien|da (?:duoc )?kiem toan"
    r"|chung toi da kiem toan"
)
_REVIEWED = re.compile(r"cong tac soat xet|bao cao soat xet|da (?:duoc )?soat xet")


def detect_audit_status(texts: list[str]) -> AuditStatus:
    joined = " ".join(fold(t) for t in texts)
    if _REVIEWED.search(joined):
        return AuditStatus.REVIEWED
    if _AUDITED.search(joined):
        return AuditStatus.AUDITED
    return AuditStatus.UNAUDITED if joined else AuditStatus.UNKNOWN


def detect_document_type(report: ReportPeriod | None) -> DocumentType:
    if report is None:
        return DocumentType.OTHER
    if report.months == 12:
        return DocumentType.BCTC_ANNUAL
    if report.months == 6:
        return DocumentType.BCTC_SEMIANNUAL
    return DocumentType.BCTC_QUARTERLY


def detect_scope(texts: list[str]) -> ReportScope | None:
    consolidated = sum(1 for t in texts if _SCOPE_CONSOLIDATED.search(fold(t)))
    separate = sum(1 for t in texts if _SCOPE_SEPARATE.search(fold(t)))
    if consolidated == separate == 0:
        return None
    return ReportScope.CONSOLIDATED if consolidated >= separate else ReportScope.SEPARATE


def top_lines(page: PageText, fraction: float = 0.3) -> list[str]:
    return [row.text for row in group_rows(page.boxes) if row.y0 <= page.height * fraction]
