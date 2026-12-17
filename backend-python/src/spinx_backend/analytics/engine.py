"""Financial metrics from extracted facts (and EOD prices), computed with pandas/NumPy.

The language model never does arithmetic: it reads :class:`Metric` objects produced here, each
of which names its formula and the facts it used.

Rules
-----
* Inputs are facts with status ``verified`` or ``unverified``. ``conflict`` and ``missing``
  facts are never used; a metric that needs one is ``missing`` with a note saying why.
* A metric with any unverified input is ``unverified``.
* Quarterly figures are taken as reported, or derived from year-to-date figures
  (Q4 = FY − 9M, Q3 = 9M − H1 ...). TTM = YTD(this year) + FY(last year) − YTD(last year).
* Averages use the opening and closing balance of the window; when the opening balance is not
  available the closing balance is used and the metric says so.
* Shares outstanding are estimated as charter capital / 10,000 VND par value (treasury shares
  not deducted); per-share and valuation metrics say so.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

import numpy as np
import pandas as pd

from spinx_backend.contracts.analytics import Metric, MetricCategory
from spinx_backend.contracts.common import ComputedSource, SourceRef, VerificationStatus
from spinx_backend.contracts.financials import FinancialFact, Unit
from spinx_backend.contracts.market import PriceBarEOD

PAR_VALUE = 10_000.0
DAYS_PER_YEAR = 365.0
_USABLE = {VerificationStatus.VERIFIED.value, VerificationStatus.UNVERIFIED.value}
_PERIOD = re.compile(r"^(?P<year>\d{4})(?P<kind>Q[1-4]|H[12]|9M|FY)$")
SHARES_NOTE = "Số cổ phiếu ước tính = vốn điều lệ / 10.000 đồng mệnh giá (chưa trừ cổ phiếu quỹ)."


# ------------------------------------------------------------------------------ values


@dataclass(frozen=True, slots=True)
class Value:
    """A number with its provenance: the fact ids it came from and whether any is unverified."""

    amount: float
    fact_ids: tuple[str, ...] = ()
    unverified: bool = False
    notes: tuple[str, ...] = ()

    def _join(self, other: Value, amount: float) -> Value:
        return Value(
            amount,
            tuple(dict.fromkeys(self.fact_ids + other.fact_ids)),
            self.unverified or other.unverified,
            tuple(dict.fromkeys(self.notes + other.notes)),
        )

    def __add__(self, other: Value) -> Value:
        return self._join(other, self.amount + other.amount)

    def __sub__(self, other: Value) -> Value:
        return self._join(other, self.amount - other.amount)

    def __mul__(self, other: Value) -> Value:
        return self._join(other, self.amount * other.amount)

    def scale(self, factor: float) -> Value:
        return Value(self.amount * factor, self.fact_ids, self.unverified, self.notes)

    def note(self, text: str) -> Value:
        return Value(self.amount, self.fact_ids, self.unverified, (*self.notes, text))


ZERO = Value(0.0)


class Missing(Exception):  # noqa: N818 - control flow, not an error condition
    """An input is unavailable; carries the reason shown to the user."""


def _sum(values: Iterable[Value]) -> Value:
    total = ZERO
    for v in values:
        total = total + v
    return total


def _ratio(num: Value, den: Value, what: str = "mẫu số") -> Value:
    if den.amount == 0:
        raise Missing(f"{what} bằng 0")
    return num._join(den, num.amount / den.amount)


# ------------------------------------------------------------------------------ fact table


@dataclass(frozen=True, slots=True)
class PeriodKey:
    year: int
    months: int  # month of the fiscal year at period end: 3, 6, 9, 12

    @property
    def point_ids(self) -> tuple[str, ...]:
        if self.months == 12:
            return (f"{self.year}FY",)
        if self.months == 6:
            return (f"{self.year}Q2", f"{self.year}H1")
        return (f"{self.year}Q{self.months // 3}",)

    @property
    def ytd_id(self) -> str:
        return {
            3: f"{self.year}Q1",
            6: f"{self.year}H1",
            9: f"{self.year}9M",
            12: f"{self.year}FY",
        }[self.months]

    def prior_year(self) -> PeriodKey:
        return PeriodKey(self.year - 1, self.months)


def parse_period(period: str) -> tuple[int, str] | None:
    m = _PERIOD.match(period)
    return (int(m["year"]), m["kind"]) if m else None


def period_order(period: str) -> tuple[int, int, int]:
    """Later period end first when sorted descending; at the same end the longer span wins."""
    parsed = parse_period(period)
    if parsed is None:
        return (0, 0, 0)
    year, kind = parsed
    end = {"FY": 12, "9M": 9, "H1": 6, "H2": 12}.get(kind) or 3 * int(kind[1])
    span = {"FY": 12, "9M": 9, "H1": 6, "H2": 6}.get(kind, 3)
    return (year, end, span)


class FactTable:
    """Usable facts indexed by (canonical code, period), backed by a pandas DataFrame."""

    def __init__(self, facts: Iterable[FinancialFact]) -> None:
        records = [
            {
                "code": f.line_item.canonical_code,
                "period": f.period,
                "value": float(f.value) if f.value is not None else np.nan,
                "fact_id": f.id,
                "status": f.status.value,
                "statement": f.statement_type.value,
            }
            for f in facts
        ]
        columns = ["code", "period", "value", "fact_id", "status", "statement"]
        self.df = pd.DataFrame.from_records(records, columns=columns)
        self._cells: dict[tuple[str, str], tuple[float, str, str]] = {}
        for code, period, value, fact_id, status in zip(
            self.df["code"],
            self.df["period"],
            self.df["value"],
            self.df["fact_id"],
            self.df["status"],
            strict=True,
        ):
            self._cells.setdefault(
                (str(code), str(period)), (float(value), str(fact_id), str(status))
            )

    def has(self, code: str) -> bool:
        return bool((self.df["code"] == code).any())

    def periods(self, statement: str) -> list[str]:
        return sorted(set(self.df.loc[self.df["statement"] == statement, "period"]))

    def direct(self, code: str, period: str) -> Value | None:
        cell = self._cells.get((code, period))
        if cell is None:
            return None
        value, fact_id, status = cell
        if status not in _USABLE or np.isnan(value):
            raise Missing(f"{code} kỳ {period} đang {status}")
        return Value(value, (fact_id,), status == VerificationStatus.UNVERIFIED.value)

    def require(self, code: str, period: str) -> Value:
        value = self.direct(code, period)
        if value is None:
            raise Missing(f"thiếu {code} kỳ {period}")
        return value

    # flows -------------------------------------------------------------------------------

    def ytd(self, code: str, key: PeriodKey) -> Value:
        if key.months == 0:
            return ZERO
        direct = self.direct(code, key.ytd_id)
        if direct is not None:
            return direct
        # the latest reported year-to-date figure plus the quarters after it (9M = H1 + Q3)
        for months in range(key.months - 3, -1, -3):
            base = self._reported_ytd(code, key.year, months)
            if base is None:
                continue
            quarters = range(months // 3 + 1, key.months // 3 + 1)
            try:
                return base + _sum(self.quarter(code, key.year, q) for q in quarters)
            except Missing:
                continue
        raise Missing(f"thiếu {code} lũy kế {key.ytd_id}")

    def _reported_ytd(self, code: str, year: int, months: int) -> Value | None:
        return ZERO if months == 0 else self.direct(code, PeriodKey(year, months).ytd_id)

    def quarter(self, code: str, year: int, q: int) -> Value:
        """A quarter as reported, or a reported year-to-date figure minus the reported quarters
        (or year-to-date) around it: Q3 = 9M − H1, Q1 = H1 − Q2, Q4 = FY − 9M."""
        direct = self.direct(code, f"{year}Q{q}")
        if direct is not None:
            return direct
        for end_q in range(q, 5):
            total = self._reported_ytd(code, year, 3 * end_q)
            if total is None:
                continue
            before = self._reported_ytd(code, year, 3 * (q - 1))
            if before is None:
                earlier = [self.direct(code, f"{year}Q{i}") for i in range(1, q)]
                if any(v is None for v in earlier):
                    continue
                before = _sum(v for v in earlier if v is not None)
            later = [self.direct(code, f"{year}Q{i}") for i in range(q + 1, end_q + 1)]
            if any(v is None for v in later):
                continue
            rest = _sum(v for v in later if v is not None)
            return (total - before - rest).note(f"Quý {q}/{year} suy ra từ số lũy kế.")
        raise Missing(f"thiếu {code} quý {q}/{year}")

    def ttm(self, code: str, key: PeriodKey) -> Value:
        if key.months == 12:
            return self.ytd(code, key)
        last_fy = PeriodKey(key.year - 1, 12)
        return self.ytd(code, key) + self.ytd(code, last_fy) - self.ytd(code, key.prior_year())

    def flow(self, code: str, period: str) -> Value:
        """A flow as reported for ``period``, or derived (quarter from YTD differences)."""
        direct = self.direct(code, period)
        if direct is not None:
            return direct
        parsed = parse_period(period)
        if parsed and parsed[1].startswith("Q"):
            return self.quarter(code, parsed[0], int(parsed[1][1]))
        raise Missing(f"thiếu {code} kỳ {period}")

    # balances -----------------------------------------------------------------------------

    def point(self, code: str, key: PeriodKey) -> Value:
        for pid in key.point_ids:
            value = self.direct(code, pid)
            if value is not None:
                return value
        raise Missing(f"thiếu {code} tại {key.point_ids[0]}")

    def average(self, code: str, key: PeriodKey) -> Value:
        end = self.point(code, key)
        try:
            start = self.point(code, key.prior_year())
        except Missing:
            return end.note(f"{code}: dùng số cuối kỳ do thiếu số đầu kỳ.")
        return (start + end).scale(0.5)

    def first(self, codes: Iterable[str], getter: Callable[[str], Value]) -> Value:
        reasons = []
        for code in codes:
            try:
                return getter(code)
            except Missing as exc:
                reasons.append(str(exc))
        raise Missing("; ".join(reasons))


# ------------------------------------------------------------------------------ metric specs

Calc = Callable[[FactTable, str], Value]


@dataclass(frozen=True, slots=True)
class MetricSpec:
    metric_id: str
    label_vi: str
    category: MetricCategory
    unit: Unit
    formula: str
    kind: str  # "flow" (every flow period), "point" (every balance-sheet date), "ttm"
    calc: Calc
    bank: bool | None = None  # True: banks only; False: non-banks only; None: both


def _key(period: str) -> PeriodKey:
    parsed = parse_period(period)
    if parsed is None:
        raise Missing(f"kỳ {period} không hợp lệ")
    year, kind = parsed
    months = {"FY": 12, "9M": 9, "H1": 6, "H2": 12}.get(kind) or 3 * int(kind[1])
    return PeriodKey(year, months)


def _prior_period(period: str) -> str:
    return f"{int(period[:4]) - 1}{period[4:]}"


def _equity_parent(t: FactTable, getter: Callable[[str], Value]) -> Value:
    equity = t.first(("BS.EQUITY", "BS.TOTAL_EQUITY"), getter)
    try:
        nci = getter("BS.NON_CONTROLLING_INTERESTS")
    except Missing:
        nci = ZERO
    return equity - nci


def _shares(t: FactTable, key: PeriodKey) -> Value:
    return t.point("BS.CHARTER_CAPITAL", key).scale(1 / PAR_VALUE).note(SHARES_NOTE)


def _net_profit_parent_flow(t: FactTable, getter: Callable[[str], Value]) -> Value:
    return t.first(("IS.NET_PROFIT_PARENT", "IS.NET_PROFIT"), getter)


def _growth(code: str) -> Calc:
    def calc(t: FactTable, period: str) -> Value:
        now, before = t.flow(code, period), t.flow(code, _prior_period(period))
        if before.amount <= 0:
            raise Missing("kỳ so sánh âm hoặc bằng 0, tăng trưởng không có ý nghĩa")
        return _ratio(now - before, before)

    return calc


def _qoq(code: str) -> Calc:
    def calc(t: FactTable, period: str) -> Value:
        parsed = parse_period(period)
        if not parsed or not parsed[1].startswith("Q"):
            raise Missing("chỉ áp dụng cho kỳ quý")
        year, q = parsed[0], int(parsed[1][1])
        prev = t.quarter(code, year - 1, 4) if q == 1 else t.quarter(code, year, q - 1)
        now = t.quarter(code, year, q)
        if prev.amount <= 0:
            raise Missing("quý trước âm hoặc bằng 0, tăng trưởng không có ý nghĩa")
        return _ratio(now - prev, prev)

    return calc


def _margin(code: str) -> Calc:
    return lambda t, p: _ratio(t.flow(code, p), t.flow("IS.NET_REVENUE", p), "doanh thu thuần")


def _point_ratio(
    num: Callable[[FactTable, PeriodKey], Value], den: Callable[[FactTable, PeriodKey], Value]
) -> Calc:
    return lambda t, p: _ratio(num(t, _key(p)), den(t, _key(p)))


def _pt(code: str) -> Callable[[FactTable, PeriodKey], Value]:
    return lambda t, k: t.point(code, k)


def _borrowings(t: FactTable, k: PeriodKey) -> Value:
    parts = []
    for code in ("BS.BORROWINGS_ST", "BS.BORROWINGS_LT"):
        try:
            parts.append(t.point(code, k))
        except Missing:
            continue
    if not parts:
        raise Missing("thiếu vay và nợ thuê tài chính")
    return _sum(parts)


def _roe(t: FactTable, p: str) -> Value:
    k = _key(p)
    profit = _net_profit_parent_flow(t, lambda c: t.ttm(c, k))
    end = _equity_parent(t, lambda c: t.point(c, k))
    try:
        start = _equity_parent(t, lambda c: t.point(c, k.prior_year()))
        avg = (start + end).scale(0.5)
    except Missing:
        avg = end.note("VCSH: dùng số cuối kỳ do thiếu số đầu kỳ.")
    if avg.amount <= 0:
        raise Missing("vốn chủ sở hữu bình quân âm, ROE không có ý nghĩa")
    return _ratio(profit, avg)


def _roa(t: FactTable, p: str) -> Value:
    k = _key(p)
    return _ratio(t.ttm("IS.NET_PROFIT", k), t.average("BS.TOTAL_ASSETS", k))


def _fcf(t: FactTable, p: str) -> Value:
    ocf = t.flow("CF.NET_CASH_OPERATING", p)
    capex = t.flow("CF.CAPEX", p)
    return ocf - Value(abs(capex.amount), capex.fact_ids, capex.unverified, capex.notes)


def _interest_coverage(t: FactTable, p: str) -> Value:
    interest = t.flow("IS.INTEREST_EXPENSE", p)
    interest = Value(abs(interest.amount), interest.fact_ids, interest.unverified)
    return _ratio(t.flow("IS.PROFIT_BEFORE_TAX", p) + interest, interest, "chi phí lãi vay")


def _days(balance: str, flow: str) -> Calc:
    def calc(t: FactTable, p: str) -> Value:
        k = _key(p)
        f = t.ttm(flow, k)
        f = Value(abs(f.amount), f.fact_ids, f.unverified, f.notes)
        return _ratio(t.average(balance, k), f).scale(DAYS_PER_YEAR)

    return calc


def _eps_ttm(t: FactTable, p: str) -> Value:
    k = _key(p)
    profit = _net_profit_parent_flow(t, lambda c: t.ttm(c, k))
    return _ratio(profit, _shares(t, k), "số cổ phiếu")


def _bvps(t: FactTable, p: str) -> Value:
    k = _key(p)
    return _ratio(_equity_parent(t, lambda c: t.point(c, k)), _shares(t, k), "số cổ phiếu")


_EARNING_ASSETS = (
    "BS.INTERBANK_ASSETS",
    "BS.TRADING_SECURITIES",
    "BS.CUSTOMER_LOANS",
    "BS.DEBT_PURCHASE",
    "BS.INVESTMENT_SECURITIES_NET",
)


def _earning_assets(t: FactTable, k: PeriodKey) -> Value:
    parts = []
    for code in _EARNING_ASSETS:
        try:
            parts.append(t.point(code, k))
        except Missing:
            continue
    if not any(v.fact_ids for v in parts):
        raise Missing("thiếu tài sản sinh lãi")
    return _sum(parts)


def _nim(t: FactTable, p: str) -> Value:
    k = _key(p)
    end = _earning_assets(t, k)
    try:
        avg = (_earning_assets(t, k.prior_year()) + end).scale(0.5)
    except Missing:
        avg = end.note("Tài sản sinh lãi: dùng số cuối kỳ do thiếu số đầu kỳ.")
    return _ratio(t.ttm("IS.NET_INTEREST_INCOME", k), avg, "tài sản sinh lãi")


def _cir(t: FactTable, p: str) -> Value:
    opex = t.flow("IS.OPERATING_EXPENSES", p)
    opex = Value(abs(opex.amount), opex.fact_ids, opex.unverified)
    try:
        income = t.flow("IS.TOTAL_OPERATING_INCOME", p)
    except Missing:
        parts = []
        for code in (
            "IS.NET_INTEREST_INCOME",
            "IS.NET_FEE_INCOME",
            "IS.NET_FX_INCOME",
            "IS.NET_TRADING_SECURITIES_INCOME",
            "IS.NET_INVESTMENT_SECURITIES_INCOME",
            "IS.NET_OTHER_INCOME",
            "IS.EQUITY_INVESTMENT_INCOME",
        ):
            try:
                parts.append(t.flow(code, p))
            except Missing:
                continue
        income = _sum(parts).note("Tổng thu nhập hoạt động cộng từ các dòng thành phần.")
    return _ratio(opex, income, "tổng thu nhập hoạt động")


def _credit_cost(t: FactTable, p: str) -> Value:
    k = _key(p)
    cost = t.ttm("IS.CREDIT_PROVISION_EXPENSE", k)
    cost = Value(abs(cost.amount), cost.fact_ids, cost.unverified, cost.notes)
    return _ratio(cost, t.average("BS.CUSTOMER_LOANS", k), "dư nợ cho vay")


def _ytd_growth(code: str) -> Calc:
    def calc(t: FactTable, p: str) -> Value:
        k = _key(p)
        start = (
            t.point(code, PeriodKey(k.year - 1, 12))
            if k.months != 12
            else t.point(code, k.prior_year())
        )
        return _ratio(t.point(code, k) - start, start)

    return calc


R = Unit.RATIO
SPECS: tuple[MetricSpec, ...] = (
    MetricSpec(
        "growth.revenue_yoy",
        "Tăng trưởng doanh thu thuần (cùng kỳ)",
        MetricCategory.GROWTH,
        R,
        "Doanh thu thuần kỳ này / cùng kỳ năm trước − 1",
        "flow",
        _growth("IS.NET_REVENUE"),
        False,
    ),
    MetricSpec(
        "growth.revenue_qoq",
        "Tăng trưởng doanh thu thuần (so quý trước)",
        MetricCategory.GROWTH,
        R,
        "Doanh thu thuần quý này / quý trước − 1",
        "flow",
        _qoq("IS.NET_REVENUE"),
        False,
    ),
    MetricSpec(
        "growth.net_profit_yoy",
        "Tăng trưởng LNST (cùng kỳ)",
        MetricCategory.GROWTH,
        R,
        "LNST kỳ này / cùng kỳ năm trước − 1",
        "flow",
        _growth("IS.NET_PROFIT"),
    ),
    MetricSpec(
        "growth.net_profit_qoq",
        "Tăng trưởng LNST (so quý trước)",
        MetricCategory.GROWTH,
        R,
        "LNST quý này / quý trước − 1",
        "flow",
        _qoq("IS.NET_PROFIT"),
    ),
    MetricSpec(
        "growth.nii_yoy",
        "Tăng trưởng thu nhập lãi thuần (cùng kỳ)",
        MetricCategory.GROWTH,
        R,
        "Thu nhập lãi thuần kỳ này / cùng kỳ − 1",
        "flow",
        _growth("IS.NET_INTEREST_INCOME"),
        True,
    ),
    MetricSpec(
        "growth.customer_loans_ytd",
        "Tăng trưởng cho vay khách hàng (từ đầu năm)",
        MetricCategory.GROWTH,
        R,
        "Cho vay khách hàng cuối kỳ / cuối năm trước − 1",
        "point",
        _ytd_growth("BS.CUSTOMER_LOANS"),
        True,
    ),
    MetricSpec(
        "growth.customer_deposits_ytd",
        "Tăng trưởng tiền gửi khách hàng (từ đầu năm)",
        MetricCategory.GROWTH,
        R,
        "Tiền gửi khách hàng cuối kỳ / cuối năm trước − 1",
        "point",
        _ytd_growth("BS.CUSTOMER_DEPOSITS"),
        True,
    ),
    MetricSpec(
        "profitability.gross_margin",
        "Biên lợi nhuận gộp",
        MetricCategory.PROFITABILITY,
        R,
        "Lợi nhuận gộp / Doanh thu thuần",
        "flow",
        _margin("IS.GROSS_PROFIT"),
        False,
    ),
    MetricSpec(
        "profitability.operating_margin",
        "Biên lợi nhuận hoạt động",
        MetricCategory.PROFITABILITY,
        R,
        "Lợi nhuận thuần từ HĐKD / Doanh thu thuần",
        "flow",
        _margin("IS.OPERATING_PROFIT"),
        False,
    ),
    MetricSpec(
        "profitability.net_margin",
        "Biên lợi nhuận ròng",
        MetricCategory.PROFITABILITY,
        R,
        "LNST / Doanh thu thuần",
        "flow",
        _margin("IS.NET_PROFIT"),
        False,
    ),
    MetricSpec(
        "profitability.roe_ttm",
        "ROE (4 quý gần nhất)",
        MetricCategory.PROFITABILITY,
        R,
        "LNST cổ đông công ty mẹ 4 quý / VCSH cổ đông mẹ bình quân",
        "ttm",
        _roe,
    ),
    MetricSpec(
        "profitability.roa_ttm",
        "ROA (4 quý gần nhất)",
        MetricCategory.PROFITABILITY,
        R,
        "LNST 4 quý / Tổng tài sản bình quân",
        "ttm",
        _roa,
    ),
    MetricSpec(
        "efficiency.asset_turnover_ttm",
        "Vòng quay tổng tài sản",
        MetricCategory.EFFICIENCY,
        Unit.TIMES,
        "Doanh thu thuần 4 quý / Tổng tài sản bình quân",
        "ttm",
        lambda t, p: _ratio(
            t.ttm("IS.NET_REVENUE", _key(p)), t.average("BS.TOTAL_ASSETS", _key(p))
        ),
        False,
    ),
    MetricSpec(
        "efficiency.inventory_days",
        "Số ngày tồn kho",
        MetricCategory.EFFICIENCY,
        Unit.DAYS,
        "Hàng tồn kho bình quân / Giá vốn 4 quý × 365",
        "ttm",
        _days("BS.INVENTORIES", "IS.COST_OF_GOODS_SOLD"),
        False,
    ),
    MetricSpec(
        "efficiency.receivable_days",
        "Số ngày phải thu",
        MetricCategory.EFFICIENCY,
        Unit.DAYS,
        "Phải thu ngắn hạn bình quân / Doanh thu thuần 4 quý × 365",
        "ttm",
        _days("BS.ST_RECEIVABLES", "IS.NET_REVENUE"),
        False,
    ),
    MetricSpec(
        "leverage.liabilities_to_assets",
        "Nợ phải trả / Tổng tài sản",
        MetricCategory.LEVERAGE,
        R,
        "Nợ phải trả / Tổng tài sản",
        "point",
        _point_ratio(
            lambda t, k: t.first(
                ("BS.LIABILITIES", "BS.TOTAL_LIABILITIES"), lambda c: t.point(c, k)
            ),
            _pt("BS.TOTAL_ASSETS"),
        ),
    ),
    MetricSpec(
        "leverage.debt_to_equity",
        "Vay nợ / VCSH",
        MetricCategory.LEVERAGE,
        R,
        "(Vay ngắn hạn + vay dài hạn) / Vốn chủ sở hữu",
        "point",
        _point_ratio(_borrowings, _pt("BS.EQUITY")),
        False,
    ),
    MetricSpec(
        "leverage.net_debt",
        "Nợ vay ròng",
        MetricCategory.LEVERAGE,
        Unit.VND,
        "Vay ngắn + dài hạn − Tiền và tương đương tiền − Đầu tư tài chính ngắn hạn",
        "point",
        lambda t, p: (
            _borrowings(t, _key(p))
            - t.point("BS.CASH_AND_EQUIVALENTS", _key(p))
            - t.first(("BS.ST_FINANCIAL_INVESTMENTS",), lambda c: t.point(c, _key(p)))
        ),
        False,
    ),
    MetricSpec(
        "leverage.interest_coverage",
        "Khả năng trả lãi vay",
        MetricCategory.LEVERAGE,
        Unit.TIMES,
        "(Lợi nhuận trước thuế + Chi phí lãi vay) / Chi phí lãi vay",
        "flow",
        _interest_coverage,
        False,
    ),
    MetricSpec(
        "liquidity.current_ratio",
        "Hệ số thanh toán hiện hành",
        MetricCategory.LIQUIDITY,
        Unit.TIMES,
        "Tài sản ngắn hạn / Nợ ngắn hạn",
        "point",
        _point_ratio(_pt("BS.CURRENT_ASSETS"), _pt("BS.CURRENT_LIABILITIES")),
        False,
    ),
    MetricSpec(
        "liquidity.quick_ratio",
        "Hệ số thanh toán nhanh",
        MetricCategory.LIQUIDITY,
        Unit.TIMES,
        "(Tài sản ngắn hạn − Hàng tồn kho) / Nợ ngắn hạn",
        "point",
        _point_ratio(
            lambda t, k: t.point("BS.CURRENT_ASSETS", k) - t.point("BS.INVENTORIES", k),
            _pt("BS.CURRENT_LIABILITIES"),
        ),
        False,
    ),
    MetricSpec(
        "liquidity.cash_ratio",
        "Hệ số thanh toán tiền mặt",
        MetricCategory.LIQUIDITY,
        Unit.TIMES,
        "Tiền và tương đương tiền / Nợ ngắn hạn",
        "point",
        _point_ratio(_pt("BS.CASH_AND_EQUIVALENTS"), _pt("BS.CURRENT_LIABILITIES")),
        False,
    ),
    MetricSpec(
        "cash_flow.free_cash_flow",
        "Dòng tiền tự do",
        MetricCategory.CASH_FLOW,
        Unit.VND,
        "Lưu chuyển tiền thuần từ HĐKD − Tiền chi mua sắm TSCĐ",
        "flow",
        _fcf,
        False,
    ),
    MetricSpec(
        "cash_flow.ocf_to_net_profit",
        "Dòng tiền HĐKD / LNST",
        MetricCategory.CASH_FLOW,
        Unit.TIMES,
        "Lưu chuyển tiền thuần từ HĐKD / LNST",
        "flow",
        lambda t, p: _ratio(t.flow("CF.NET_CASH_OPERATING", p), t.flow("IS.NET_PROFIT", p), "LNST"),
        False,
    ),
    MetricSpec(
        "per_share.eps_ttm",
        "EPS 4 quý (ước tính)",
        MetricCategory.PER_SHARE,
        Unit.VND_PER_SHARE,
        "LNST cổ đông mẹ 4 quý / (Vốn điều lệ / 10.000)",
        "ttm",
        _eps_ttm,
    ),
    MetricSpec(
        "per_share.bvps",
        "Giá trị sổ sách mỗi cổ phiếu (ước tính)",
        MetricCategory.PER_SHARE,
        Unit.VND_PER_SHARE,
        "VCSH cổ đông mẹ / (Vốn điều lệ / 10.000)",
        "point",
        _bvps,
    ),
    MetricSpec(
        "bank.nim_ttm",
        "NIM (xấp xỉ, 4 quý)",
        MetricCategory.BANK,
        R,
        "Thu nhập lãi thuần 4 quý / Tài sản sinh lãi bình quân (tiền gửi & cho vay TCTD, "
        "chứng khoán, cho vay khách hàng, mua nợ)",
        "ttm",
        _nim,
        True,
    ),
    MetricSpec(
        "bank.cir",
        "Chi phí / Thu nhập (CIR)",
        MetricCategory.BANK,
        R,
        "Chi phí hoạt động / Tổng thu nhập hoạt động",
        "flow",
        _cir,
        True,
    ),
    MetricSpec(
        "bank.ldr_simple",
        "Cho vay / Tiền gửi khách hàng (giản đơn)",
        MetricCategory.BANK,
        R,
        "Cho vay khách hàng / Tiền gửi của khách hàng (không phải LDR theo quy định NHNN)",
        "point",
        _point_ratio(_pt("BS.CUSTOMER_LOANS"), _pt("BS.CUSTOMER_DEPOSITS")),
        True,
    ),
    MetricSpec(
        "bank.credit_cost_ttm",
        "Chi phí tín dụng (4 quý)",
        MetricCategory.BANK,
        R,
        "Chi phí dự phòng rủi ro tín dụng 4 quý / Cho vay khách hàng bình quân",
        "ttm",
        _credit_cost,
        True,
    ),
)


# ------------------------------------------------------------------------------ engine


@dataclass(slots=True)
class AnalyticsResult:
    metrics: list[Metric] = field(default_factory=list)

    def get(self, metric_id: str, period: str) -> Metric | None:
        return next(
            (m for m in self.metrics if m.metric_id == metric_id and m.period == period), None
        )


def _quantize(amount: float, unit: Unit) -> Decimal:
    if unit in (Unit.VND, Unit.VND_PER_SHARE):
        return Decimal(round(amount))
    digits = 1 if unit is Unit.DAYS else 6
    text = f"{round(amount, digits):.{digits}f}".rstrip("0").rstrip(".")
    return Decimal(text if text not in ("", "-", "-0") else "0")


def _period_end(period: str) -> dt.date | None:
    parsed = parse_period(period)
    if parsed is None:
        return None
    month = _key(period).months
    return dt.date(parsed[0], month, 30 if month in (6, 9) else 31)


def _make(
    spec: MetricSpec,
    ticker: str,
    period: str,
    value: Value | None,
    reason: str | None,
    extra_sources: list[SourceRef] | None = None,
    metric_id: str | None = None,
) -> Metric:
    mid = metric_id or spec.metric_id
    notes = list(value.notes) if value else []
    if value is None:
        status = VerificationStatus.MISSING
        notes.append(f"Chưa có dữ liệu: {reason}.")
        amount = None
    else:
        status = VerificationStatus.UNVERIFIED if value.unverified else VerificationStatus.VERIFIED
        amount = _quantize(value.amount, spec.unit)
        if value.unverified:
            notes.append("Có đầu vào chưa được đẳng thức kế toán nào xác nhận.")
    sources: list[SourceRef] = [
        ComputedSource(
            formula_id=mid,
            input_fact_ids=list(value.fact_ids) if value else [],
            description=spec.formula,
        )
    ]
    sources.extend(extra_sources or [])
    return Metric(
        id=f"{ticker}-{mid}-{period}",
        ticker=ticker,
        metric_id=mid,
        label_vi=spec.label_vi,
        category=spec.category,
        period=period,
        period_end=_period_end(period),
        value=amount,
        unit=spec.unit,
        status=status,
        formula=spec.formula,
        sources=sources,
        notes=notes,
    )


def is_bank(table: FactTable) -> bool:
    return table.has("IS.NET_INTEREST_INCOME") or table.has("BS.CUSTOMER_DEPOSITS")


def compute_metrics(
    ticker: str,
    facts: Mapping[tuple[str, str], FinancialFact] | Iterable[FinancialFact],
    *,
    prices: list[PriceBarEOD] | None = None,
    price_error: str | None = None,
) -> AnalyticsResult:
    """``prices``: EOD bars for valuation (latest close). Without prices, ``price_error`` (why
    there are none) turns the valuation metrics into ``missing`` entries instead of omitting
    them."""
    fact_list = list(facts.values()) if isinstance(facts, Mapping) else list(facts)
    table = FactTable(fact_list)
    bank = is_bank(table)
    flow_periods = sorted(set(table.periods("income_statement")) | set(table.periods("cash_flow")))
    point_periods = table.periods("balance_sheet")
    result = AnalyticsResult()
    for spec in SPECS:
        if spec.bank is not None and spec.bank != bank:
            continue
        periods = flow_periods if spec.kind == "flow" else point_periods
        for period in periods:
            if spec.metric_id.endswith("_qoq") and "Q" not in period:
                continue
            try:
                value, reason = spec.calc(table, period), None
            except Missing as exc:
                value, reason = None, str(exc)
            if value is not None and not np.isfinite(value.amount):
                value, reason = None, "kết quả không xác định"
            result.metrics.append(_make(spec, ticker, period, value, reason))
    if prices:
        result.metrics.extend(_valuation(ticker, table, point_periods, prices))
    elif price_error and point_periods:
        latest = _latest(point_periods)
        for spec in (_PE, _PB, _MCAP):
            result.metrics.append(_make(spec, ticker, latest, None, price_error))
    return result


def _latest(periods: list[str]) -> str:
    return max(periods, key=lambda p: (_key(p).year, _key(p).months))


_PE = MetricSpec(
    "valuation.pe_ttm",
    "P/E (4 quý)",
    MetricCategory.VALUATION,
    Unit.TIMES,
    "Giá đóng cửa / EPS 4 quý (LNST cổ đông mẹ / số cổ phiếu ước tính)",
    "ttm",
    _eps_ttm,
)
_PB = MetricSpec(
    "valuation.pb",
    "P/B",
    MetricCategory.VALUATION,
    Unit.TIMES,
    "Giá đóng cửa / Giá trị sổ sách mỗi cổ phiếu",
    "point",
    _bvps,
)
_MCAP = MetricSpec(
    "valuation.market_cap",
    "Vốn hoá (ước tính)",
    MetricCategory.VALUATION,
    Unit.VND,
    "Giá đóng cửa × (Vốn điều lệ / 10.000)",
    "point",
    _bvps,
)


def _valuation(
    ticker: str, table: FactTable, point_periods: list[str], prices: list[PriceBarEOD]
) -> list[Metric]:
    """Valuation at the latest close, against the latest balance-sheet date."""
    if not point_periods:
        return []
    period = _latest(point_periods)
    bar = max(prices, key=lambda b: b.date)
    price = Value(float(bar.close)).note(f"Giá đóng cửa ngày {bar.date:%d/%m/%Y}.")
    out = []
    bases: tuple[tuple[MetricSpec, Callable[[], Value]], ...] = (
        (_PE, lambda: _eps_ttm(table, period)),
        (_PB, lambda: _bvps(table, period)),
        (_MCAP, lambda: _shares(table, _key(period))),
    )
    for spec, per_share in bases:
        try:
            base = per_share()
            if spec is _MCAP:
                value = price * base
            elif base.amount <= 0:
                raise Missing("mẫu số âm hoặc bằng 0, chỉ số không có ý nghĩa")
            else:
                value = _ratio(price, base)
            reason = None
        except Missing as exc:
            value, reason = None, str(exc)
        out.append(_make(spec, ticker, period, value, reason, extra_sources=list(bar.sources)))
    return out
