from __future__ import annotations

import datetime as dt

from spinx_backend.documents.classify import ReportPeriod
from spinx_backend.documents.periods import (
    PeriodBasis,
    resolve_flow_column,
    resolve_point_column,
)
from spinx_backend.documents.statements import Column

Q3_2026 = ReportPeriod(dt.date(2026, 9, 30), 9)
FY_2025 = ReportPeriod(dt.date(2025, 12, 31), 12)


def _col(index: int, own: list[str], group: str = "", spanning: list[str] | None = None) -> Column:
    return Column(index, 0, 0, own=own, spanning=spanning or [], group=group)


def test_point_columns_from_header_dates() -> None:
    current = resolve_point_column(_col(0, ["30/09/2026", "VND"]), 0, Q3_2026)
    prior = resolve_point_column(_col(1, ["31/12/2025", "VND"]), 1, Q3_2026)
    assert (current.period, current.basis) == ("2026Q3", PeriodBasis.HEADER_DATE)
    assert prior.period == "2025FY"


def test_opening_balance_dated_first_of_january_is_restated_year_end() -> None:
    cp = resolve_point_column(_col(1, ["01/01/2026", "(Số điều chỉnh lại)"]), 1, Q3_2026)
    assert cp.period == "2025FY"
    assert cp.end == dt.date(2025, 12, 31)
    assert cp.restated


def test_point_columns_from_relative_words() -> None:
    assert resolve_point_column(_col(0, ["Số cuối năm"]), 0, FY_2025).period == "2025FY"
    assert resolve_point_column(_col(1, ["Số đầu năm"]), 1, FY_2025).period == "2024FY"


def test_point_columns_fall_back_to_position() -> None:
    cp = resolve_point_column(_col(1, []), 1, FY_2025)
    assert cp.period == "2024FY"
    assert cp.basis is PeriodBasis.POSITION


def test_flow_columns_quarter_and_ytd_from_group_headers() -> None:
    cols = [
        _col(0, ["2026"], "Quý III"),
        _col(1, ["2025"], "Quý III"),
        _col(2, ["2026"], "Lũy kế từ đầu năm"),
        _col(3, ["2025"], "Lũy kế từ đầu năm"),
    ]
    periods = [resolve_flow_column(c, c.index, 4, Q3_2026).period for c in cols]
    assert periods == ["2026Q3", "2025Q3", "20269M", "20259M"]


def test_own_month_header_wins_over_group_header() -> None:
    # HPG: a "Quý III năm 2026" line above all four columns, "9 tháng năm 2026" on two of them
    col = _col(2, ["9 tháng năm 2026", "VND"], "Quý III năm 2026")
    assert resolve_flow_column(col, 2, 4, Q3_2026).period == "20269M"


def test_flow_column_from_explicit_range() -> None:
    col = _col(0, ["Giai đoạn", "từ 1/1/2026", "đến 30/9/2026"])
    cp = resolve_flow_column(col, 0, 2, Q3_2026)
    assert (cp.period, cp.months, cp.basis) == ("20269M", 9, PeriodBasis.HEADER_DATE)


def test_flow_columns_relative_words_and_years() -> None:
    assert resolve_flow_column(_col(0, ["Năm nay"]), 0, 2, FY_2025).period == "2025FY"
    assert resolve_flow_column(_col(1, ["Năm trước"]), 1, 2, FY_2025).period == "2024FY"
    assert resolve_flow_column(_col(1, ["Năm 2024"]), 1, 2, FY_2025).period == "2024FY"


def test_ngay_thang_is_not_a_month_count() -> None:
    # "ngày 31 tháng 12 năm 2025" must not read as a 12-month (or 31-month) period
    col = _col(0, ["Cho năm kết thúc ngày 31 tháng 12 năm 2025"])
    assert resolve_flow_column(col, 0, 2, FY_2025).period == "2025FY"
