"""Map statement value columns to reporting periods.

One BCTC carries several periods: the current and comparative quarter, year-to-date figures and
the prior year-end balance sheet. Columns are resolved from their own header text first (dates,
years, "Năm nay"/"Năm trước", "Số cuối năm"/"Số đầu năm"), group headers ("Quý III", "Lũy kế")
and the document's reporting period; column position is the last resort and is reported as such.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass
from enum import StrEnum

from spinx_backend.documents.classify import (
    ReportPeriod,
    find_dates,
    period_id_for,
    point_period_id,
)
from spinx_backend.documents.statements import Column
from spinx_backend.documents.text import fold

_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_DAY_MONTH = re.compile(r"ngay\s*(\d{1,2})\s*thang\s*(\d{1,2})")
_MONTHS = re.compile(r"(?<!ngay )\b(3|6|9|12)\s*thang\b")  # "9 tháng", not "ngày 31 tháng"
_CURRENT = re.compile(r"\bcu\w?i\b|\bn\w{0,2}m nay\b|\bk\w nay\b")
_PRIOR = re.compile(r"\bd\w?u\s*(?:n\w{0,2}m|k\w)\b|\bn\w{0,2}m tr\w{0,3}c\b|\bk\w tr\w{0,3}c\b")
_RESTATED = re.compile(
    r"tr\w{0,2}nh b\w{0,2}y l\w{0,2}i|di\w{0,2}u ch\w{0,2}nh l\w{0,2}i|phan lo\w{0,2}i l\w{0,2}i"
)
_QUARTER = re.compile(r"\bq\w{0,2}y\b")
_YTD = re.compile(r"\bl\w{0,2}y k\w{0,2}\b|\btu dau n\w{0,2}m\b")


class PeriodBasis(StrEnum):
    HEADER_DATE = "header_date"  # explicit date(s) in the column header
    HEADER_YEAR = "header_year"  # a year in the header, day/month from context
    RELATIVE = "relative"  # "Năm nay", "Số đầu năm", ...
    POSITION = "position"  # nothing usable: inferred from the column position


@dataclass(frozen=True, slots=True)
class ColumnPeriod:
    period: str | None  # PeriodId, None if it cannot be expressed (e.g. odd fiscal year)
    end: dt.date | None
    months: int | None  # None for balances at a date
    restated: bool
    basis: PeriodBasis

    @property
    def label(self) -> str:
        if self.end is None:
            return "?"
        date = self.end.strftime("%d/%m/%Y")
        return f"tại {date}" if self.months is None else f"{self.months} tháng đến {date}"


def _month_end(year: int, month: int) -> dt.date:
    return dt.date(year, month, calendar.monthrange(year, month)[1])


def _months_between(start: dt.date, end: dt.date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month + 1


def resolve_point_column(col: Column, index: int, report: ReportPeriod | None) -> ColumnPeriod:
    own = fold(" ".join(col.own))
    context = fold(" ".join([*col.spanning, col.group]))
    restated = bool(_RESTATED.search(own))
    end: dt.date | None = None
    basis = PeriodBasis.POSITION
    if dates := find_dates(own):
        end, basis = dates[-1], PeriodBasis.HEADER_DATE
    elif years := _YEAR.findall(own):
        year = int(years[-1])
        dm = _DAY_MONTH.search(context) or _DAY_MONTH.search(own)
        if dm:
            day, month = int(dm.group(1)), int(dm.group(2))
        elif report is not None and year == report.end.year:
            day, month = report.end.day, report.end.month
        else:
            day, month = 31, 12
        try:
            end, basis = dt.date(year, month, day), PeriodBasis.HEADER_YEAR
        except ValueError:
            end = None
    elif report is not None and _CURRENT.search(own):
        end, basis = report.end, PeriodBasis.RELATIVE
    elif report is not None and _PRIOR.search(own):
        end, basis = dt.date(report.end.year - 1, 12, 31), PeriodBasis.RELATIVE
    elif report is not None:
        end = report.end if index == 0 else dt.date(report.end.year - 1, 12, 31)
    if end is not None and (end.month, end.day) == (1, 1):
        end = end - dt.timedelta(days=1)  # opening balance = previous year-end
    period = point_period_id(end, report, False) if end else None
    return ColumnPeriod(period, end, None, restated, basis)


def resolve_flow_column(
    col: Column, index: int, n_columns: int, report: ReportPeriod | None
) -> ColumnPeriod:
    own = fold(" ".join(col.own))
    group = fold(col.group)
    context = fold(" ".join(col.spanning))
    restated = bool(_RESTATED.search(own))
    dates = find_dates(own)
    if len(dates) >= 2 and dates[-1] > dates[0]:
        start, end = dates[0], dates[-1]
        span = _months_between(start, end)
        return ColumnPeriod(period_id_for(end, span), end, span, restated, PeriodBasis.HEADER_DATE)

    months: int | None = None
    for text in (own, group, context):  # the column's own header wins over group headers
        if m := _MONTHS.search(text):
            months = int(m.group(1))
        elif _YTD.search(text):
            months = report.months if report else None
        elif _QUARTER.search(text):
            months = 3
        else:
            continue
        break
    if months is None and report is not None:
        months = report.months
        if report.months != 12 and n_columns == 4:  # Quý này / cùng kỳ / lũy kế / lũy kế
            months = 3 if index < 2 else report.months

    year: int | None = None
    basis = PeriodBasis.POSITION
    if years := _YEAR.findall(own):
        year, basis = int(years[-1]), PeriodBasis.HEADER_YEAR
    elif report is not None and _PRIOR.search(own):
        year, basis = report.end.year - 1, PeriodBasis.RELATIVE
    elif report is not None and _CURRENT.search(own):
        year, basis = report.end.year, PeriodBasis.RELATIVE
    elif report is not None:
        year = report.end.year if index % 2 == 0 else report.end.year - 1
    if year is None or report is None or months is None:
        return ColumnPeriod(None, None, months, restated, basis)
    end = _month_end(year, report.end.month)
    return ColumnPeriod(period_id_for(end, months), end, months, restated, basis)
