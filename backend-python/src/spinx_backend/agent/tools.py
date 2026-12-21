"""Tools of the analysis agent. Each returns compact JSON in which every value already carries
the citation marker the model must copy (``"138.855,1 tỷ đồng [^c3]"``).

Inputs are pydantic models (``extra="forbid"``): the JSON schema the model sees is generated from
them and every call is validated before it runs, whatever the provider's own guarantees. Values
come only from the app's stores (facts, metrics, EOD prices, document chunks); nothing here asks
a model for a number.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from spinx_backend.agent.calc import CalcError, evaluate
from spinx_backend.agent.citations import CitationRegistry
from spinx_backend.agent.numbers import Kind, Quantity, format_quantity, to_quantity
from spinx_backend.analytics.engine import period_order
from spinx_backend.documents.text import fold
from spinx_backend.providers.llm.base import ToolSpec
from spinx_backend.providers.market.base import MarketDataError
from spinx_backend.services.analytics import metrics_for
from spinx_backend.team.client import TeamError
from spinx_backend.team.search import keep_hit_documents, search_team
from spinx_contracts.analytics import MetricCategory
from spinx_contracts.common import (
    ComputedSource,
    DocumentSource,
    PeriodId,
    SourceRef,
    Ticker,
    VerificationStatus,
)
from spinx_contracts.financials import ReportScope, StatementType

if TYPE_CHECKING:
    from spinx_backend.runtime import Runtime

log = structlog.get_logger(__name__)

MAX_CONTENT_CHARS = 40_000
MISSING = "Chưa có dữ liệu"
STATUS_NOTE = {
    VerificationStatus.UNVERIFIED: " (chưa kiểm chứng)",
    VerificationStatus.CONFLICT: " (mâu thuẫn giữa các nguồn)",
}


class ToolError(Exception):
    """A failure the model should read and work around (shown to it as an error result)."""


@dataclass(slots=True)
class ToolOutput:
    content: str
    summary: str
    sources: list[SourceRef] = field(default_factory=list)
    is_error: bool = False


@dataclass(slots=True)
class ToolContext:
    runtime: Runtime
    registry: CitationRegistry
    ticker: str | None
    document_ids: list[str] = field(default_factory=list)
    sources: list[SourceRef] = field(default_factory=list)  # of the call in progress

    def resolve_ticker(self, ticker: str | None) -> str:
        value = ticker or self.ticker
        if not value:
            raise ToolError("Cần mã cổ phiếu (tham số ticker).")
        return value.upper()

    def cite(
        self,
        label: str,
        quantity: Quantity,
        source: SourceRef,
        fact_ids: tuple[str, ...] = (),
    ) -> str:
        """``"<display> [^cN]"`` for a value, registering it."""
        display = format_quantity(quantity)
        cite_id = self.registry.cite_value(
            label=label, quantity=quantity, source=source, display=display, fact_ids=fact_ids
        )
        self.sources.append(source)
        return f"{display} [^{cite_id}]"


Handler = Callable[[ToolContext, Any], Awaitable[ToolOutput]]


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Handler

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            input_schema=self.input_model.model_json_schema(),
            strict=False,
        )


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


TICKER_FIELD = Field(default=None, description="Mã cổ phiếu; bỏ trống = mã của phiên phân tích.")


def _json(data: Mapping[str, Any]) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(text) > MAX_CONTENT_CHARS:
        return text[:MAX_CONTENT_CHARS] + ' ... [kết quả bị cắt; hãy thu hẹp tham số]"'
    return text


def _date_vn(day: dt.date) -> str:
    return day.strftime("%d/%m/%Y")


# ------------------------------------------------------------------------------ documents


class ListDocumentsInput(_Input):
    ticker: Ticker | None = TICKER_FIELD


async def list_documents(ctx: ToolContext, args: ListDocumentsInput) -> ToolOutput:
    ticker = args.ticker or ctx.ticker
    db = ctx.runtime.database()
    chunks = ctx.runtime.chunks()
    docs = db.list_documents(ticker)
    rows = [
        {
            "id": d.id[:12],
            "file": d.file_name,
            "type": d.doc_type.value,
            "period": d.period,
            "scope": d.scope.value if d.scope else None,
            "audit": d.audit_status.value,
            "status": d.ingest_status.value,
            "pages": d.page_count,
            "searchable": chunks.chunk_count(d.id) > 0,
        }
        for d in docs
    ]
    note = (
        None if rows else f"{MISSING}: chưa nạp tài liệu nào" + (f" của {ticker}" if ticker else "")
    )
    return ToolOutput(
        _json({"documents": rows, "note": note}),
        f"{len(rows)} tài liệu" + (f" của {ticker}" if ticker else ""),
    )


class SearchInput(_Input):
    query: str = Field(min_length=2, max_length=300, description="Câu hoặc từ khoá cần tìm.")
    ticker: Ticker | None = TICKER_FIELD
    document_ids: list[str] | None = Field(
        default=None,
        max_length=20,
        description="Giới hạn trong các tài liệu (id hoặc 12 ký tự đầu).",
    )
    top_k: int = Field(default=6, ge=1, le=15)


def _resolve_documents(ctx: ToolContext, ticker: str | None, ids: list[str]) -> list[str]:
    known = [d.id for d in ctx.runtime.database().list_documents(ticker)]
    resolved: list[str] = []
    for prefix in ids:
        match = [doc_id for doc_id in known if doc_id.startswith(prefix.lower())]
        if len(match) != 1:
            raise ToolError(f"Không xác định được tài liệu '{prefix}'; gọi list_documents.")
        resolved.append(match[0])
    return resolved


async def search_documents(ctx: ToolContext, args: SearchInput) -> ToolOutput:
    return await _search_local(ctx, args, [])


async def _search_local(ctx: ToolContext, args: SearchInput, notes: list[str]) -> ToolOutput:
    ticker = args.ticker or ctx.ticker
    wanted = args.document_ids or ctx.document_ids
    document_ids = _resolve_documents(ctx, ticker, wanted) if wanted else None
    retriever = ctx.runtime.retriever()
    hits = await retriever.search(
        args.query, ticker=ticker, document_ids=document_ids, top_k=args.top_k
    )
    results = []
    for hit in hits:
        source = DocumentSource(
            document_id=hit.document_id,
            file_name=hit.file_name,
            period=hit.period,
            page=hit.page,
            printed_page=hit.printed_page,
            excerpt=hit.text[:500],
        )
        cite_id = ctx.registry.cite_text(
            label=f"{hit.file_name}, trang {hit.printed_page or hit.page}",
            text=hit.text,
            source=source,
        )
        ctx.sources.append(source)
        results.append(
            {
                "cite": f"[^{cite_id}]",
                "file": hit.file_name,
                "period": hit.period,
                "page": hit.printed_page or str(hit.page),
                "heading": hit.heading,
                "text": hit.text[:1500],
            }
        )
    notes = [*notes, *retriever.warnings]
    if not results:
        notes.append(f"{MISSING}: không tìm thấy đoạn văn phù hợp trong tài liệu đã nạp.")
    return ToolOutput(
        _json({"query": args.query, "results": results, "notes": notes}),
        f"Tìm '{args.query[:60]}': {len(results)} đoạn",
    )


class TeamSearchInput(SearchInput):
    """``search_documents`` while signed in to a team server: it can also search every
    member's documents there. Not signed in, the tool keeps :class:`SearchInput`."""

    scope: Literal["local", "team"] = Field(
        default="local",
        description=(
            "local: tài liệu trên máy này. team: mọi tài liệu thành viên nhóm đã chia sẻ trên "
            "máy chủ nhóm (chỉ lọc theo mã khi ghi rõ ticker; bỏ qua document_ids)."
        ),
    )


async def search_documents_team(ctx: ToolContext, args: TeamSearchInput) -> ToolOutput:
    team = ctx.runtime.team()
    if args.scope == "local" or team is None:
        return await _search_local(ctx, args, [])
    tickers = [args.ticker] if args.ticker else []
    try:
        result = await search_team(team, args.query, tickers=tickers, k=args.top_k)
    except TeamError as exc:
        note = f"Máy chủ nhóm không trả lời ({exc.message}); đã tìm trong tài liệu trên máy này."
        return await _search_local(ctx, args, [note])
    await keep_hit_documents(team, result.hits)  # so the citations open on this machine
    results = []
    for hit in result.hits:
        source = DocumentSource(
            document_id=hit.document_id,
            file_name=hit.file_name,
            period=hit.period,
            page=hit.page,
            printed_page=hit.printed_page,
            excerpt=hit.text[:500],
        )
        cite_id = ctx.registry.cite_text(
            label=f"{hit.file_name}, trang {hit.printed_page or hit.page}",
            text=hit.text,
            source=source,
        )
        ctx.sources.append(source)
        results.append(
            {
                "cite": f"[^{cite_id}]",
                "ticker": hit.ticker,
                "file": hit.file_name,
                "period": hit.period,
                "page": hit.printed_page or str(hit.page),
                "heading": hit.heading,
                "text": hit.text[:1500],
                "shared_by": hit.uploaded_by,
            }
        )
    notes = list(result.notes)
    if not results:
        notes.append(f"{MISSING}: không tìm thấy đoạn văn phù hợp trong tài liệu của nhóm.")
    return ToolOutput(
        _json({"query": args.query, "scope": "team", "results": results, "notes": notes}),
        f"Tìm trong kho nhóm '{args.query[:60]}': {len(results)} đoạn",
    )


# ------------------------------------------------------------------------------ statements


class StatementInput(_Input):
    ticker: Ticker | None = TICKER_FIELD
    statement: Literal["balance_sheet", "income_statement", "cash_flow"]
    scope: Literal["consolidated", "separate"] = "consolidated"
    periods: list[PeriodId] | None = Field(
        default=None, max_length=12, description="Các kỳ cần lấy, VD ['2025FY','2024FY']."
    )
    items: list[str] | None = Field(
        default=None,
        max_length=40,
        description="Lọc chỉ tiêu theo mã chuẩn (VD 'IS.REVENUE'), Mã số in trên BCTC hoặc một "
        "phần tên chỉ tiêu. Bỏ trống = toàn bộ báo cáo.",
    )
    max_periods: int = Field(default=4, ge=1, le=12)


STATEMENT_VI = {
    "balance_sheet": "Bảng cân đối kế toán",
    "income_statement": "Kết quả kinh doanh",
    "cash_flow": "Lưu chuyển tiền tệ",
}


def _code_order(code: str | None) -> tuple[int, str]:
    digits = "".join(c for c in code or "" if c.isdigit())
    return (int(digits) if digits else 10**6, code or "")


async def get_financial_statement(ctx: ToolContext, args: StatementInput) -> ToolOutput:
    ticker = ctx.resolve_ticker(args.ticker)
    scope = ReportScope(args.scope)
    facts = [
        f
        for f in ctx.runtime.database().best_facts(ticker, scope).values()
        if f.statement_type is StatementType(args.statement)
    ]
    scope_vi = "hợp nhất" if args.scope == "consolidated" else "riêng lẻ"
    title = f"{STATEMENT_VI[args.statement]} {scope_vi} {ticker}"
    if not facts:
        return ToolOutput(
            _json({"note": f"{MISSING}: chưa có số liệu {title} trong tài liệu đã nạp."}),
            f"{title}: chưa có dữ liệu",
        )
    available = sorted({f.period for f in facts}, key=period_order, reverse=True)
    notes: list[str] = []
    if args.periods:
        unknown = [p for p in args.periods if p not in available]
        if unknown:
            notes.append(f"{MISSING} cho kỳ: {', '.join(unknown)}.")
        chosen = [p for p in args.periods if p in available]
    else:
        chosen = available[: args.max_periods]
    needles = [fold(i) for i in args.items or []]
    rows: dict[str, dict[str, Any]] = {}
    for fact in sorted(facts, key=lambda f: _code_order(f.line_item.source_code)):
        item = fact.line_item
        if needles and not any(
            n in fold(item.label_vi)
            or n == fold(item.canonical_code)
            or n == (item.source_code or "")
            for n in needles
        ):
            continue
        row = rows.setdefault(
            item.canonical_code,
            {
                "ma_so": item.source_code,
                "code": item.canonical_code,
                "label": item.label_vi,
                "values": {},
            },
        )
        if fact.period not in chosen:
            continue
        if fact.value is None or not fact.sources:
            row["values"][fact.period] = MISSING
            continue
        quantity = to_quantity(Decimal(fact.value), fact.unit)
        cell = ctx.cite(f"{item.label_vi} ({fact.period})", quantity, fact.sources[0], (fact.id,))
        row["values"][fact.period] = cell + STATUS_NOTE.get(fact.status, "")
    for row in rows.values():
        row["values"] = {period: row["values"].get(period, MISSING) for period in chosen}
    listed = [r for r in rows.values() if any(v != MISSING for v in r["values"].values())]
    return ToolOutput(
        _json(
            {
                "statement": title,
                "periods": chosen,
                "available_periods": available,
                "rows": listed[:200],
                "notes": notes,
            }
        ),
        f"{title}: {len(chosen)} kỳ, {len(listed)} chỉ tiêu",
    )


# ------------------------------------------------------------------------------ metrics


class MetricsInput(_Input):
    ticker: Ticker | None = TICKER_FIELD
    scope: Literal["consolidated", "separate"] = "consolidated"
    categories: list[MetricCategory] | None = Field(default=None, description="Bỏ trống = tất cả.")
    metric_ids: list[str] | None = Field(default=None, max_length=40)
    max_periods: int = Field(default=4, ge=1, le=12)


async def get_metrics(ctx: ToolContext, args: MetricsInput) -> ToolOutput:
    ticker = ctx.resolve_ticker(args.ticker)
    result = await metrics_for(
        ctx.runtime.database(), ctx.runtime.market(), ticker, ReportScope(args.scope)
    )
    grouped: dict[str, list[Any]] = {}
    for metric in result.metrics:
        if args.categories and metric.category not in args.categories:
            continue
        if args.metric_ids and metric.metric_id not in args.metric_ids:
            continue
        grouped.setdefault(metric.metric_id, []).append(metric)
    rows = []
    for metric_id, metrics in grouped.items():
        metrics.sort(key=lambda m: period_order(m.period), reverse=True)
        first = metrics[0]
        values: dict[str, str] = {}
        notes: list[str] = []
        for metric in metrics[: args.max_periods]:
            if metric.value is None:
                values[metric.period] = metric.notes[-1] if metric.notes else MISSING
                continue
            quantity = to_quantity(Decimal(metric.value), metric.unit)
            fact_ids = tuple(
                i for s in metric.sources if isinstance(s, ComputedSource) for i in s.input_fact_ids
            )
            cell = ctx.cite(
                f"{metric.label_vi} ({metric.period})", quantity, metric.sources[0], fact_ids
            )
            values[metric.period] = cell + STATUS_NOTE.get(metric.status, "")
            notes.extend(n for n in metric.notes if n not in notes)
        rows.append(
            {
                "metric_id": metric_id,
                "label": first.label_vi,
                "category": first.category.value,
                "formula": first.formula,
                "values": values,
                "notes": notes,
            }
        )
    if not rows:
        return ToolOutput(
            _json({"note": f"{MISSING}: không có chỉ số phù hợp cho {ticker}."}),
            f"Chỉ số {ticker}: chưa có dữ liệu",
        )
    return ToolOutput(
        _json({"ticker": ticker, "metrics": rows}), f"{len(rows)} chỉ số của {ticker}"
    )


# ------------------------------------------------------------------------------ market


class PriceInput(_Input):
    ticker: Ticker | None = TICKER_FIELD
    lookback_days: int = Field(default=365, ge=30, le=1500, description="Số ngày lịch nhìn lại.")


PRICE_WINDOWS = (("1 tháng", 21), ("3 tháng", 63), ("6 tháng", 126), ("12 tháng", 252))


async def get_price_summary(ctx: ToolContext, args: PriceInput) -> ToolOutput:
    ticker = ctx.resolve_ticker(args.ticker)
    today = dt.date.today()
    try:
        bars = await ctx.runtime.market().prices(
            ticker, today - dt.timedelta(days=args.lookback_days), today
        )
    except MarketDataError as exc:
        raise ToolError(f"{MISSING} giá: {exc}") from exc
    if not bars:
        return ToolOutput(_json({"note": f"{MISSING} giá cho {ticker}."}), f"Giá {ticker}: chưa có")
    bars = sorted(bars, key=lambda b: b.date)
    last = bars[-1]
    close = Decimal(last.close)
    out: dict[str, Any] = {
        "ticker": ticker,
        "last_session": _date_vn(last.date),
        "close": ctx.cite(
            f"Giá đóng cửa {ticker} {_date_vn(last.date)}",
            Quantity(close, Kind.PER_SHARE),
            last.sources[0],
        ),
        "changes": {},
    }
    for label, sessions in PRICE_WINDOWS:
        if len(bars) <= sessions:
            out["changes"][label] = MISSING
            continue
        then = bars[-1 - sessions]
        pct = (close / Decimal(then.close) - 1) * 100
        source = ComputedSource(
            formula_id="price.change",
            description=f"Giá đóng cửa {_date_vn(last.date)} / {_date_vn(then.date)} − 1",
        )
        out["changes"][label] = ctx.cite(
            f"Thay đổi giá {label} đến {_date_vn(last.date)}", Quantity(pct, Kind.PERCENT), source
        )
    window = bars[-252:]
    high = max(window, key=lambda b: Decimal(b.high))
    low = min(window, key=lambda b: Decimal(b.low))
    out["high_52w"] = (
        ctx.cite(
            f"Giá cao nhất 52 tuần ({_date_vn(high.date)})",
            Quantity(Decimal(high.high), Kind.PER_SHARE),
            high.sources[0],
        )
        + f" ngày {_date_vn(high.date)}"
    )
    out["low_52w"] = (
        ctx.cite(
            f"Giá thấp nhất 52 tuần ({_date_vn(low.date)})",
            Quantity(Decimal(low.low), Kind.PER_SHARE),
            low.sources[0],
        )
        + f" ngày {_date_vn(low.date)}"
    )
    recent = bars[-20:]
    avg_volume = Decimal(sum(b.volume for b in recent)) / len(recent)
    out["avg_volume_20"] = ctx.cite(
        f"Khối lượng bình quân {len(recent)} phiên",
        Quantity(avg_volume.quantize(Decimal(1)), Kind.SHARES),
        ComputedSource(formula_id="price.avg_volume", description=f"Bình quân {len(recent)} phiên"),
    )
    values = [Decimal(b.traded_value) for b in recent if b.traded_value is not None]
    if len(values) == len(recent):
        out["avg_value_20"] = ctx.cite(
            f"Giá trị giao dịch bình quân {len(recent)} phiên",
            Quantity((sum(values, Decimal(0)) / len(values)).quantize(Decimal(1)), Kind.MONEY),
            ComputedSource(
                formula_id="price.avg_value", description=f"Bình quân {len(recent)} phiên"
            ),
        )
    notes = ["Giá cuối ngày (EOD), đơn vị đồng/cổ phiếu."]
    if any(b.adjusted is not True for b in bars):
        notes.append(
            "Giá chưa điều chỉnh cổ tức/chia tách: thay đổi giá qua các kỳ có sự kiện quyền có "
            "thể sai lệch."
        )
    out["notes"] = notes
    return ToolOutput(_json(out), f"Giá {ticker}: {len(bars)} phiên đến {_date_vn(last.date)}")


class ForeignInput(_Input):
    ticker: Ticker | None = TICKER_FIELD
    sessions: int = Field(default=20, ge=1, le=250, description="Số phiên gần nhất.")


async def get_foreign_trading(ctx: ToolContext, args: ForeignInput) -> ToolOutput:
    ticker = ctx.resolve_ticker(args.ticker)
    today = dt.date.today()
    start = today - dt.timedelta(days=int(args.sessions * 1.6) + 10)
    try:
        days = await ctx.runtime.market().foreign(ticker, start, today)
    except MarketDataError as exc:
        raise ToolError(f"{MISSING} giao dịch khối ngoại: {exc}") from exc
    days = sorted(days, key=lambda d: d.date)[-args.sessions :]
    if not days:
        return ToolOutput(
            _json({"note": f"{MISSING} giao dịch khối ngoại cho {ticker}."}),
            f"Khối ngoại {ticker}: chưa có",
        )
    span = f"{_date_vn(days[0].date)}–{_date_vn(days[-1].date)}"
    out: dict[str, Any] = {"ticker": ticker, "sessions": len(days), "range": span}
    out["net_volume"] = ctx.cite(
        f"Khối ngoại mua ròng {span} (khối lượng)",
        Quantity(Decimal(sum(d.net_volume for d in days)), Kind.SHARES),
        ComputedSource(formula_id="foreign.net_volume", description=f"Tổng {len(days)} phiên"),
    )
    values = [Decimal(d.net_value) for d in days if d.net_value is not None]
    out["net_value"] = (
        ctx.cite(
            f"Khối ngoại mua ròng {span} (giá trị)",
            Quantity(sum(values, Decimal(0)), Kind.MONEY),
            ComputedSource(formula_id="foreign.net_value", description=f"Tổng {len(days)} phiên"),
        )
        if len(values) == len(days)
        else MISSING
    )
    out["net_buy_sessions"] = sum(1 for d in days if d.net_volume > 0)
    last = days[-1]
    out["room_remaining"] = (
        ctx.cite(
            f"Room khối ngoại còn lại {_date_vn(last.date)}",
            Quantity(Decimal(last.room_remaining), Kind.SHARES),
            last.sources[0],
        )
        if last.room_remaining is not None
        else MISSING
    )
    out["notes"] = ["Số âm là bán ròng. Chỉ tính giao dịch khớp lệnh do nguồn dữ liệu cung cấp."]
    return ToolOutput(_json(out), f"Khối ngoại {ticker}: {len(days)} phiên")


class ProfileInput(_Input):
    ticker: Ticker | None = TICKER_FIELD


async def get_company_profile(ctx: ToolContext, args: ProfileInput) -> ToolOutput:
    ticker = ctx.resolve_ticker(args.ticker)
    try:
        profile = await ctx.runtime.market().profile(ticker)
    except MarketDataError as exc:
        raise ToolError(f"{MISSING} hồ sơ doanh nghiệp: {exc}") from exc
    out: dict[str, Any] = {
        "ticker": profile.ticker,
        "name": profile.name_vi,
        "exchange": profile.exchange.value,
        "industry": profile.industry or MISSING,
        "regime": profile.regime.value,
        "shares_outstanding": (
            ctx.cite(
                f"Số cổ phiếu lưu hành {ticker}",
                Quantity(Decimal(profile.shares_outstanding), Kind.SHARES),
                profile.sources[0],
            )
            if profile.shares_outstanding is not None
            else MISSING
        ),
    }
    return ToolOutput(_json(out), f"Hồ sơ {ticker}: {profile.name_vi}")


# ------------------------------------------------------------------------------ calc

CALC_UNITS: dict[str, Kind] = {
    "đồng": Kind.MONEY,
    "đồng/cp": Kind.PER_SHARE,
    "%": Kind.PERCENT,
    "lần": Kind.TIMES,
    "cp": Kind.SHARES,
    "ngày": Kind.DAYS,
    "số": Kind.PLAIN,
}


class CalcInput(_Input):
    expression: str = Field(
        min_length=1,
        max_length=300,
        description="Biểu thức trên mã trích dẫn, VD '(c12 - c8) / c8 * 100'. Tiền tính bằng "
        "đồng; tỷ lệ % dùng số phần trăm (12,34% là 12.34). Hỗ trợ + - * / ( ) abs min max.",
    )
    label: str = Field(
        min_length=3, max_length=200, description="Tên kết quả, VD 'Tăng trưởng doanh thu 2025'."
    )
    unit: Literal["đồng", "đồng/cp", "%", "lần", "cp", "ngày", "số"]


async def calc(ctx: ToolContext, args: CalcInput) -> ToolOutput:
    try:
        value, used = evaluate(args.expression, ctx.registry)
    except CalcError as exc:
        raise ToolError(str(exc)) from exc
    fact_ids = tuple(
        dict.fromkeys(i for c in used if (e := ctx.registry.get(c)) for i in e.fact_ids)
    )
    source = ComputedSource(
        formula_id="agent.calc",
        input_fact_ids=list(fact_ids),
        description=f"{args.label} = {args.expression}",
    )
    result = ctx.cite(args.label, Quantity(value, CALC_UNITS[args.unit]), source, fact_ids)
    return ToolOutput(
        _json({"result": result, "inputs": used}), f"{args.label}: {result.split(' [^')[0]}"
    )


# ------------------------------------------------------------------------------ registry

TOOLS: tuple[Tool, ...] = (
    Tool(
        "list_documents",
        "Liệt kê tài liệu đã nạp (BCTC, báo cáo thường niên, tài liệu ĐHĐCĐ) với kỳ, loại, "
        "trạng thái kiểm toán và việc đã tạo chỉ mục tìm kiếm hay chưa.",
        ListDocumentsInput,
        list_documents,
    ),
    Tool(
        "get_financial_statement",
        "Số liệu một báo cáo tài chính (BCĐKT, KQKD, LCTT) theo kỳ, đã bóc tách và đối chiếu từ "
        "BCTC gốc. Mỗi giá trị kèm mã trích dẫn; chỉ tiêu 'chưa kiểm chứng' chưa được đẳng thức "
        "kế toán nào xác nhận. Kỳ: 2025FY (năm), 2025Q3 (quý), 2025H1, 20259M (lũy kế).",
        StatementInput,
        get_financial_statement,
    ),
    Tool(
        "get_metrics",
        "Các chỉ số tài chính đã tính sẵn từ BCTC (tăng trưởng, biên lợi nhuận, ROE/ROA, đòn "
        "bẩy, thanh khoản, dòng tiền, EPS/BVPS, P/E, P/B, nhóm chỉ số ngân hàng), kèm công thức. "
        "Chỉ số thiếu đầu vào có lý do 'Chưa có dữ liệu'.",
        MetricsInput,
        get_metrics,
    ),
    Tool(
        "get_price_summary",
        "Tóm tắt giá cuối ngày: giá đóng cửa gần nhất, thay đổi 1/3/6/12 tháng, cao/thấp 52 "
        "tuần, thanh khoản bình quân 20 phiên.",
        PriceInput,
        get_price_summary,
    ),
    Tool(
        "get_foreign_trading",
        "Giao dịch khối ngoại N phiên gần nhất: mua/bán ròng (khối lượng, giá trị), số phiên mua "
        "ròng, room còn lại.",
        ForeignInput,
        get_foreign_trading,
    ),
    Tool(
        "get_company_profile",
        "Hồ sơ doanh nghiệp: tên, sàn, ngành, chế độ kế toán, số cổ phiếu lưu hành.",
        ProfileInput,
        get_company_profile,
    ),
    Tool(
        "search_documents",
        "Tìm trong toàn văn tài liệu đã nạp (thuyết minh BCTC, báo cáo thường niên, nghị quyết "
        "ĐHĐCĐ...). Trả về các đoạn văn kèm số trang và mã trích dẫn; con số nêu trong đoạn có "
        "thể trích dẫn bằng mã của đoạn đó.",
        SearchInput,
        search_documents,
    ),
    Tool(
        "calc",
        "Tính toán trên các giá trị đã có mã trích dẫn (tăng trưởng, chênh lệch, tỷ trọng...). "
        "Dùng công cụ này cho MỌI con số tự suy ra; kết quả có mã trích dẫn riêng.",
        CalcInput,
        calc,
    ),
)


TEAM_SEARCH = Tool(
    "search_documents",
    "Tìm trong toàn văn tài liệu (thuyết minh BCTC, báo cáo thường niên, nghị quyết ĐHĐCĐ...): "
    "scope=local tìm tài liệu trên máy này, scope=team tìm cả kho tài liệu của nhóm trên máy chủ "
    "nhóm. Trả về các đoạn văn kèm số trang và mã trích dẫn; con số nêu trong đoạn có thể trích "
    "dẫn bằng mã của đoạn đó.",
    TeamSearchInput,
    search_documents_team,
)


def enabled_tools(runtime: Runtime) -> list[Tool]:
    """The tools the agent gets. Signed in to a team server, ``search_documents`` can also search
    the team's documents; otherwise every tool is exactly the standalone one."""
    settings = runtime.settings.tools
    team = runtime.team() is not None
    return [
        TEAM_SEARCH if team and t.name == TEAM_SEARCH.name else t
        for t in TOOLS
        if settings.get(t.name) is None or settings[t.name].enabled
    ]


def _error(code: str, message: str, detail: Any = None) -> str:
    return _json({"error": code, "message": message, "detail": detail})


async def run_tool(tool: Tool, ctx: ToolContext, arguments: Mapping[str, Any]) -> ToolOutput:
    """Validate, run with the configured timeout, and turn failures into error results the model
    can read (never raises, except on cancellation)."""
    ctx.sources = []
    if "INVALID_JSON" in arguments:
        return ToolOutput(
            _error("INVALID_JSON", "Tham số không phải JSON hợp lệ; gọi lại công cụ."),
            "Tham số không hợp lệ",
            is_error=True,
        )
    try:
        args = tool.input_model.model_validate(dict(arguments))
    except ValidationError as exc:
        detail = [
            {"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"]}
            for e in exc.errors(include_url=False)
        ]
        return ToolOutput(
            _error("INVALID_INPUT", "Tham số không hợp lệ.", detail),
            "Tham số không hợp lệ",
            is_error=True,
        )
    settings = ctx.runtime.settings.tools.get(tool.name)
    timeout = settings.timeout_s if settings else 60.0
    try:
        async with asyncio.timeout(timeout):
            output = await tool.handler(ctx, args)
    except ToolError as exc:
        return ToolOutput(_error("TOOL_ERROR", str(exc)), str(exc)[:200], is_error=True)
    except TimeoutError:
        return ToolOutput(
            _error("TIMEOUT", f"Công cụ chạy quá {timeout:.0f} giây."),
            "Quá thời gian",
            is_error=True,
        )
    except MarketDataError as exc:
        return ToolOutput(_error("DATA_ERROR", str(exc)), str(exc)[:200], is_error=True)
    unique: dict[str, SourceRef] = {}
    for source in ctx.sources:
        unique.setdefault(source.model_dump_json(), source)
    output.sources = list(unique.values())[:50]
    return output
