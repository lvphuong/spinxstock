"""A portfolio over time: daily NAV, time-weighted and money-weighted returns (ADR 0012).

Pure functions of the ledger and stored closes, no I/O. Conventions (docs/portfolio.md §4):

* The calendar is the set of sessions with a close for any ticker in the ledger, so no holiday
  list is needed.
* NAV at the end of a session = Σ quantity × close + cash dividends receivable (+ cash when the
  portfolio tracks cash). A ticker with no session that day (suspended) keeps its last close,
  flagged, for up to :data:`CARRY_INSIDE` days when a later close exists and :data:`CARRY_TAIL`
  days at the end of the stored closes. Past that its value is unknown, and so is the NAV:
  never zero.
* Money in and out (the investor's flows): deposits and withdrawals when cash is tracked;
  otherwise purchases, other fees, sales, cash dividends and interest received. Shares moved in
  (opening balance) or out count at that session's close either way.
* Daily return = (NAV + out) / (previous NAV + in) − 1: money put in works from the start of the
  session, money taken out leaves at its end. Sessions are chained into a time-weighted return;
  a session with an unknown NAV is bridged by the next known one.
* XIRR: the investor's flows and the NAV at the end, by Newton's method with a bisection
  fallback; ``None`` with a reason when there is no answer.
"""

from __future__ import annotations

import datetime as dt
import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

from spinx_backend.portfolio.ledger import (
    ZERO,
    first_date,
    format_date,
    format_quantity,
    money,
    replay_days,
)
from spinx_contracts.market import PriceBarEOD
from spinx_contracts.portfolio import (
    MonthReturn,
    NavPoint,
    PerformanceView,
    Transaction,
    TransactionKind,
)

CARRY_INSIDE = 30  # calendar days a ticker keeps its last close when a later one exists
CARRY_TAIL = 7  # ... and at the end of the stored closes
ACTION_DROP = Decimal("-0.15")  # one-session fall beyond every exchange's daily limit
MAX_HINTS = 10
MIN_XIRR_DAYS = 30
DAYS_PER_YEAR = 365.0

NO_VNINDEX = "Chưa so sánh với VNINDEX: app chưa có dữ liệu chỉ số."
UNADJUSTED = (
    "Giá đóng cửa chưa điều chỉnh. Số lượng do sổ điều chỉnh theo sự kiện quyền, nên NAV đúng "
    "khi sổ ghi đủ cổ tức cổ phiếu, thưởng và quyền mua."
)


@dataclass(slots=True)
class _Closes:
    dates: list[dt.date] = field(default_factory=list)
    closes: list[Decimal] = field(default_factory=list)

    @classmethod
    def of(cls, bars: list[PriceBarEOD]) -> _Closes:
        ordered = sorted(bars, key=lambda b: b.date)
        return cls([b.date for b in ordered], [b.close for b in ordered])

    def at(self, day: dt.date) -> tuple[Decimal, bool] | None:
        """(close, carried) for ``day``; ``None`` when unknown."""
        i = bisect_right(self.dates, day)
        if i == 0:
            return None
        last = self.dates[i - 1]
        if last == day:
            return self.closes[i - 1], False
        limit = CARRY_INSIDE if i < len(self.dates) else CARRY_TAIL
        if (day - last).days > limit:
            return None
        return self.closes[i - 1], True


def _d(value: Decimal | None) -> Decimal:
    return value if value is not None else ZERO


def _flows(
    tx: Transaction, track_cash: bool, close: Callable[[str], Decimal | None]
) -> tuple[Decimal, Decimal] | None:
    """(in, out) of one transaction from the investor's side; ``None`` when it cannot be
    valued (shares moved without a close that session)."""
    kind = tx.kind
    quantity = Decimal(tx.quantity or 0)
    if kind in (TransactionKind.OPENING, TransactionKind.TRANSFER_OUT):
        assert tx.ticker is not None
        price = close(tx.ticker)
        if price is None:
            return None
        value = quantity * price
        return (value, ZERO) if kind is TransactionKind.OPENING else (ZERO, value)
    amount, fee, tax = _d(tx.amount), _d(tx.fee), _d(tx.tax)
    if track_cash:
        if kind is TransactionKind.DEPOSIT:
            return amount, ZERO
        if kind is TransactionKind.WITHDRAW:
            return ZERO, amount
        return ZERO, ZERO
    match kind:
        case TransactionKind.BUY | TransactionKind.RIGHTS:
            return quantity * _d(tx.price) + fee, ZERO
        case TransactionKind.FEE:
            return amount, ZERO
        case TransactionKind.SELL:
            return ZERO, quantity * _d(tx.price) - fee - tax
        case TransactionKind.DIVIDEND_CASH | TransactionKind.INTEREST:
            return ZERO, amount - tax
        case _:  # deposits/withdrawals (cash not tracked), stock dividends
            return ZERO, ZERO


def xirr(flows: list[tuple[dt.date, float]]) -> float | None:
    """Annual rate r with Σ amount / (1 + r)^(days / 365) = 0, or ``None``.

    Amounts are from the investor's side: money paid in is negative, money received (and the
    value held at the end) positive.
    """
    if not flows:
        return None
    t0 = min(d for d, _ in flows)
    terms = [((d - t0).days / DAYS_PER_YEAR, a) for d, a in flows if a]
    if not (any(a < 0 for _, a in terms) and any(a > 0 for _, a in terms)):
        return None

    def npv(rate: float) -> float:
        return math.fsum(a / math.pow(1 + rate, t) for t, a in terms)

    def slope(rate: float) -> float:
        return math.fsum(-t * a / math.pow(1 + rate, t + 1) for t, a in terms)

    rate = 0.1
    try:
        for _ in range(100):
            d = slope(rate)
            if d == 0:
                break
            step = npv(rate) / d
            nxt = rate - step
            if nxt <= -0.9999 or not math.isfinite(nxt):
                break
            if abs(step) < 1e-12:
                return nxt
            rate = nxt
    except (OverflowError, ZeroDivisionError, ValueError):
        pass

    lo, hi = -0.9999, 1.0
    try:
        f_lo = npv(lo)
        while npv(hi) * f_lo > 0:
            hi *= 2
            if hi > 1e4:
                return None
        for _ in range(300):
            mid = (lo + hi) / 2
            f_mid = npv(mid)
            if f_mid * f_lo > 0:
                lo, f_lo = mid, f_mid
            else:
                hi = mid
            if hi - lo < 1e-12:
                break
    except (OverflowError, ZeroDivisionError, ValueError):
        return None
    return (lo + hi) / 2


def _pct(value: float) -> float:
    return round(value * 100, 2)


def _vn_pct(value: Decimal | float) -> str:
    return f"{abs(float(value)) * 100:.1f}".replace(".", ",")


def _method_notes(track_cash: bool) -> list[str]:
    flows = (
        "Vốn vào/ra là nộp/rút tiền; cổ phiếu chuyển vào/ra tính theo giá đóng cửa phiên đó."
        if track_cash
        else (
            "Danh mục không theo dõi tiền mặt: vốn vào là tiền mua (gồm phí) và phí khác; vốn ra "
            "là tiền bán, cổ tức tiền và lãi nhận về. Cổ phiếu chuyển vào/ra tính theo giá đóng "
            "cửa phiên đó."
        )
    )
    return [flows, UNADJUSTED, NO_VNINDEX]


def _hints(
    tickers: list[str],
    closes: dict[str, _Closes],
    transactions: list[Transaction],
    calendar: list[dt.date],
    held: Callable[[int, str], bool],
    since: dt.date,
) -> list[str]:
    """Falls beyond any daily limit on a held ticker with no stock event in the ledger."""
    events = [
        (tx.ticker, tx.ex_date or tx.trade_date)
        for tx in transactions
        if tx.kind in (TransactionKind.DIVIDEND_STOCK, TransactionKind.RIGHTS)
    ]
    index = {d: i for i, d in enumerate(calendar)}
    found: list[tuple[dt.date, str]] = []
    for ticker in tickers:
        series = closes[ticker]
        for j in range(1, len(series.dates)):
            before, day = series.dates[j - 1], series.dates[j]
            if day < since or day > calendar[-1] or series.closes[j - 1] <= 0:
                continue
            change = series.closes[j] / series.closes[j - 1] - 1
            i = index.get(before)
            if change >= ACTION_DROP or i is None or not held(i, ticker):
                continue
            if any(t == ticker and before < d <= day for t, d in events):
                continue
            found.append(
                (
                    day,
                    f"{ticker}: giá đóng cửa ngày {format_date(day)} thấp hơn phiên trước "
                    f"{_vn_pct(change)}%, vượt biên độ dao động. Có thể là ngày GDKHQ cổ tức cổ "
                    "phiếu, thưởng hoặc chia tách mà sổ chưa ghi; nếu đúng, hãy thêm giao dịch "
                    "“Cổ tức cổ phiếu” để số lượng và NAV đúng.",
                )
            )
    found.sort()
    out = [text for _, text in found[:MAX_HINTS]]
    if len(found) > MAX_HINTS:
        out.append(f"… và {len(found) - MAX_HINTS} lần giảm mạnh khác.")
    return out


def performance(
    portfolio_id: str,
    transactions: list[Transaction],
    bars: dict[str, list[PriceBarEOD]],
    *,
    track_cash: bool,
    start: dt.date | None,
    end: dt.date,
    today: dt.date,
) -> PerformanceView:
    """NAV per session from the first transaction to ``end``, reported from ``start``."""
    notes = _method_notes(track_cash)
    first = first_date(transactions)

    def empty(notes: list[str], missing: list[str] | None = None) -> PerformanceView:
        return PerformanceView(
            portfolio_id=portfolio_id,
            flow_in=ZERO,
            flow_out=ZERO,
            missing_prices=missing or [],
            notes=notes,
        )

    if first is None:
        return empty(["Sổ chưa có giao dịch.", *notes])
    tickers = sorted({tx.ticker for tx in transactions if tx.ticker})
    closes = {t: _Closes.of(bars.get(t, [])) for t in tickers}
    calendar = sorted({d for t in tickers for d in closes[t].dates if first <= d <= end})
    if not calendar:
        reason = (
            "Chưa có giá đóng cửa lịch sử của các mã trong sổ, nên chưa tính được NAV."
            if tickers
            else "Sổ chưa có cổ phiếu nào: chưa có phiên giao dịch để tính NAV."
        )
        return empty([reason, *notes], tickers)

    n = len(calendar)
    states = replay_days(transactions, calendar)
    flow_in = [ZERO] * n
    flow_out = [ZERO] * n
    unvalued = [False] * n
    late = 0
    for tx in transactions:
        i = bisect_left(calendar, tx.trade_date)
        if i == n:
            late += 1
            continue
        day = calendar[i]

        def close_at(ticker: str, day: dt.date = day) -> Decimal | None:
            got = closes[ticker].at(day)
            return got[0] if got is not None else None

        flows = _flows(tx, track_cash, close_at)
        if flows is None:
            unvalued[i] = True
            continue
        flow_in[i] += flows[0]
        flow_out[i] += flows[1]

    navs: list[Decimal | None] = []
    carried: list[list[str]] = []
    missing_on: list[list[str]] = []
    for day, state in zip(calendar, states, strict=True):
        value = ZERO
        flagged: list[str] = []
        absent: list[str] = []
        for position in state.open_positions:
            got = closes[position.ticker].at(day)
            if got is None:
                absent.append(position.ticker)
                continue
            value += position.quantity * got[0]
            if got[1]:
                flagged.append(position.ticker)
        cash = state.cash if track_cash else ZERO
        navs.append(None if absent else value + state.dividend_receivable + cash)
        carried.append(sorted(flagged))
        missing_on.append(sorted(absent))

    # chain the sessions; a run of unknown NAVs is bridged by the next known one
    levels: list[float] = []
    returns: list[float | None] = []
    level = 1.0
    base: Decimal | None = ZERO  # nothing held before the first session
    acc_in = acc_out = ZERO
    broken = negative = False
    for i in range(n):
        acc_in += flow_in[i]
        acc_out += flow_out[i]
        broken = broken or unvalued[i]
        nav = navs[i]
        if nav is None:
            returns.append(None)
            levels.append(level)
            continue
        rate: float | None = None
        if base is not None and not broken:
            denominator, numerator = base + acc_in, nav + acc_out
            if denominator > 0 and numerator >= 0:
                rate = float(numerator / denominator) - 1
                level *= 1 + rate
            elif denominator < 0 or numerator < 0:
                negative = True
        returns.append(rate)
        levels.append(level)
        base, acc_in, acc_out, broken = nav, ZERO, ZERO, False

    lo = bisect_left(calendar, start) if start is not None else 0
    if lo == n:
        return empty(
            [
                f"Không có phiên nào có giá từ ngày {format_date(start or first)}; phiên cuối có "
                f"giá là {format_date(calendar[-1])}.",
                *notes,
            ]
        )
    base_i = lo - 1 if lo > 0 else None
    nav_start = navs[base_i] if base_i is not None else ZERO
    level_base = levels[base_i] if base_i is not None else 1.0
    last = n - 1
    nav_end = navs[last]

    invested = ZERO
    points: list[NavPoint] = []
    for i in range(n):
        invested += flow_in[i] - flow_out[i]
        if i < lo:
            continue
        nav = navs[i]
        points.append(
            NavPoint(
                date=calendar[i],
                nav=money(nav) if nav is not None else None,
                flow_in=money(flow_in[i]),
                flow_out=money(flow_out[i]),
                net_invested=money(invested),
                twr_pct=_pct(levels[i] / level_base - 1) if nav is not None else None,
                carried=carried[i],
            )
        )

    total_in = sum(flow_in[lo:], ZERO)
    total_out = sum(flow_out[lo:], ZERO)
    profit = (
        nav_end - nav_start - total_in + total_out
        if nav_end is not None and nav_start is not None
        else None
    )
    twr = levels[last] / level_base - 1 if nav_end is not None else None
    since = calendar[base_i] if base_i is not None else calendar[lo]
    span = (calendar[last] - since).days
    annualized = None
    if twr is not None and span >= DAYS_PER_YEAR:
        annualized = _pct((1 + twr) ** (DAYS_PER_YEAR / span) - 1) if twr > -1 else None
    elif twr is not None:
        notes.insert(0, "TWR chưa năm hoá vì khoảng ngắn hơn một năm.")

    xirr_rate: float | None = None
    if nav_end is None or nav_start is None:
        notes.insert(0, "Chưa tính được XIRR: thiếu NAV đầu hoặc cuối khoảng.")
    else:
        cash_flows: list[tuple[dt.date, float]] = []
        if base_i is not None and nav_start > 0:
            cash_flows.append((calendar[base_i], -float(nav_start)))
        for i in range(lo, n):
            net = flow_out[i] - flow_in[i]
            if net:
                cash_flows.append((calendar[i], float(net)))
        cash_flows.append((calendar[last], float(nav_end)))
        flow_days = (calendar[last] - min(d for d, _ in cash_flows)).days
        if flow_days < MIN_XIRR_DAYS:
            notes.insert(0, f"Chưa tính XIRR: khoảng dòng tiền ngắn hơn {MIN_XIRR_DAYS} ngày.")
        else:
            xirr_rate = xirr(cash_flows)
            if xirr_rate is None:
                notes.insert(0, "Không giải được XIRR cho chuỗi dòng tiền này.")

    months: dict[str, list[float]] = {}
    gaps: set[str] = set()
    for i in range(lo, n):
        key = calendar[i].strftime("%Y-%m")
        months.setdefault(key, [])
        rate = returns[i]
        if rate is not None:
            months[key].append(rate)
        if navs[i] is None:
            gaps.add(key)
    first_month = calendar[lo].strftime("%Y-%m")
    month_rows: list[MonthReturn] = []
    for key, rates in months.items():
        partial = key in gaps or key == today.strftime("%Y-%m")
        if key == first_month and (base_i is None or calendar[base_i].strftime("%Y-%m") == key):
            partial = True
        chained: float | None = None
        if rates:
            product = 1.0
            for r in rates:
                product *= 1 + r
            chained = _pct(product - 1)
        month_rows.append(MonthReturn(month=key, return_pct=chained, partial=partial))

    warnings = _hints(
        tickers,
        closes,
        transactions,
        calendar,
        lambda i, t: t in states[i].positions and states[i].positions[t].quantity > 0,
        calendar[lo],
    )
    if negative:
        warnings.append(
            "NAV âm ở một số phiên (tiền mặt âm?): các phiên đó không tính vào TWR. Có thể sổ còn "
            "thiếu giao dịch nộp tiền."
        )
    if any(unvalued[lo:]):
        warnings.append(
            "Không định giá được cổ phiếu chuyển vào/ra ở một số phiên vì thiếu giá: TWR bỏ qua "
            "các phiên đó."
        )

    absent_days: dict[str, int] = {}
    for i in range(lo, n):
        for ticker in missing_on[i]:
            absent_days[ticker] = absent_days.get(ticker, 0) + 1
    if absent_days:
        listed = ", ".join(
            f"{t} ({format_quantity(c)} phiên)" for t, c in sorted(absent_days.items())
        )
        notes.insert(0, f"Thiếu giá đóng cửa khi đang nắm: {listed}. NAV các phiên đó để trống.")
    carried_tickers = sorted({t for i in range(lo, n) for t in carried[i]})
    if carried_tickers:
        notes.append(
            "Có phiên tính theo giá đóng cửa gần nhất trước đó vì mã không giao dịch (ví dụ tạm "
            f"ngừng): {', '.join(carried_tickers)}."
        )
    if late:
        notes.append(
            f"{format_quantity(late)} giao dịch sau phiên cuối có giá "
            f"({format_date(calendar[-1])}) chưa được tính."
        )

    return PerformanceView(
        portfolio_id=portfolio_id,
        start=calendar[lo],
        end=calendar[last],
        points=points,
        nav_start=money(nav_start) if nav_start is not None else None,
        nav_end=money(nav_end) if nav_end is not None else None,
        flow_in=money(total_in),
        flow_out=money(total_out),
        profit=money(profit) if profit is not None else None,
        twr_pct=_pct(twr) if twr is not None else None,
        twr_annualized_pct=annualized,
        xirr_pct=_pct(xirr_rate) if xirr_rate is not None else None,
        months=month_rows,
        missing_prices=sorted(absent_days),
        warnings=warnings,
        notes=notes,
    )
