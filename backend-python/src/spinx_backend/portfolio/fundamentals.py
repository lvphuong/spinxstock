"""Fundamental ratios of a whole portfolio, weighted by market value (docs/portfolio.md §5).

* P/E and P/B are combined through their yields: Σ value / Σ (value ÷ ratio), over the holdings
  with a positive ratio. A plain weighted average of P/E would let one high multiple dominate.
* ROE is the value-weighted average (a negative ROE counts).
* A holding without a value (no close), without extracted statements, or without the ratio
  (loss-making, negative equity...) is left out and named with the reason. The coverage says
  how much of the portfolio's value the figure stands for.

Each holding's ratio is the analytics engine's own metric; the aggregate's ``ComputedSource``
lists those metrics' ids, so the figure traces back to the printed cells.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from spinx_backend.analytics.engine import SHARES_NOTE
from spinx_contracts.analytics import Metric
from spinx_contracts.common import ComputedSource
from spinx_contracts.financials import Unit
from spinx_contracts.portfolio import AggregateExclusion, PortfolioMetric

ZERO = Decimal(0)
NONPOSITIVE = "mẫu số âm hoặc bằng 0"


@dataclass(frozen=True, slots=True)
class HoldingFigures:
    """What one holding brings: its market value and the engine's latest key metrics."""

    ticker: str
    value: Decimal | None
    metrics: dict[str, Metric]
    has_statements: bool
    missing_reasons: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Spec:
    metric_id: str
    source_metric: str
    label: str
    unit: Unit
    formula: str
    harmonic: bool
    nonpositive_reason: str
    notes: tuple[str, ...] = ()


SPECS = (
    _Spec(
        "portfolio.pe_weighted",
        "valuation.pe_ttm",
        "P/E danh mục",
        Unit.TIMES,
        "Σ giá trị / Σ (giá trị ÷ P/E 4 quý), các mã có P/E > 0",
        harmonic=True,
        nonpositive_reason="lỗ 4 quý gần nhất (EPS ≤ 0)",
        notes=(
            "Gộp theo lợi suất lợi nhuận (E/P), không lấy trung bình cộng P/E.",
            SHARES_NOTE,
        ),
    ),
    _Spec(
        "portfolio.pb_weighted",
        "valuation.pb",
        "P/B danh mục",
        Unit.TIMES,
        "Σ giá trị / Σ (giá trị ÷ P/B), các mã có P/B > 0",
        harmonic=True,
        nonpositive_reason="vốn chủ sở hữu ≤ 0",
        notes=("Gộp theo B/P, không lấy trung bình cộng P/B.", SHARES_NOTE),
    ),
    _Spec(
        "portfolio.roe_weighted",
        "profitability.roe_ttm",
        "ROE bình quân",
        Unit.RATIO,
        "Σ (giá trị × ROE 4 quý) / Σ giá trị",
        harmonic=False,
        nonpositive_reason="",
    ),
)


def _reason(spec: _Spec, holding: HoldingFigures) -> str | None:
    """Why ``holding`` is left out of ``spec``, or ``None`` when it counts."""
    if holding.value is None:
        return "chưa có giá"
    if not holding.has_statements:
        return "chưa có BCTC đã bóc tách"
    metric = holding.metrics.get(spec.source_metric)
    if metric is None or metric.value is None:
        why = holding.missing_reasons.get(spec.source_metric, "")
        if NONPOSITIVE in why and spec.nonpositive_reason:
            return spec.nonpositive_reason
        return why or "thiếu dữ liệu để tính"
    if spec.harmonic and metric.value <= 0:
        return spec.nonpositive_reason
    return None


def _quantize(value: Decimal, unit: Unit) -> Decimal:
    places = Decimal("0.01") if unit is Unit.TIMES else Decimal("0.0001")
    return value.quantize(places, rounding=ROUND_HALF_UP)


def aggregate(holdings: list[HoldingFigures]) -> list[PortfolioMetric]:
    valued = sum((h.value for h in holdings if h.value is not None), ZERO)
    unpriced = sorted(h.ticker for h in holdings if h.value is None)
    out: list[PortfolioMetric] = []
    for spec in SPECS:
        included: list[HoldingFigures] = []
        excluded: list[AggregateExclusion] = []
        for holding in holdings:
            reason = _reason(spec, holding)
            if reason is None:
                included.append(holding)
            else:
                excluded.append(AggregateExclusion(ticker=holding.ticker, reason=reason))

        value: Decimal | None = None
        weight = sum((h.value for h in included if h.value is not None), ZERO)
        if included and weight > 0:
            ratios = [(h.value, h.metrics[spec.source_metric].value) for h in included]
            if spec.harmonic:
                inverse = sum((v / r for v, r in ratios if v is not None and r), ZERO)
                value = _quantize(weight / inverse, spec.unit) if inverse > 0 else None
            else:
                total = sum((v * r for v, r in ratios if v is not None and r is not None), ZERO)
                value = _quantize(total / weight, spec.unit)
        if value is None:
            excluded = [
                *excluded,
                *(AggregateExclusion(ticker=h.ticker, reason="giá trị bằng 0") for h in included),
            ]
            included = []

        notes = list(spec.notes)
        if unpriced:
            notes.append(
                f"Chưa có giá của {', '.join(unpriced)}: độ phủ tính trên phần danh mục đã có giá."
            )
        out.append(
            PortfolioMetric(
                metric_id=spec.metric_id,
                label_vi=spec.label,
                value=value,
                unit=spec.unit,
                formula=spec.formula,
                coverage_pct=(
                    round(float(weight / valued * 100), 1) if included and valued > 0 else None
                ),
                included=[h.ticker for h in included],
                excluded=excluded,
                sources=[
                    ComputedSource(
                        formula_id=spec.metric_id,
                        input_fact_ids=[h.metrics[spec.source_metric].id for h in included],
                        description=spec.formula,
                    )
                ],
                notes=notes,
            )
        )
    return out
