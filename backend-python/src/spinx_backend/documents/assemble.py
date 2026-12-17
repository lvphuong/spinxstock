"""Turn extracted page tables into financial statements whose every number carries a citation.

Pipeline per document: group page tables into statement runs (a statement and its continuation
pages) -> map rows to canonical line items -> resolve each value column to a period -> scale
to VND -> check accounting identities within each statement and across statements -> emit
:class:`FinancialFact` objects with a :class:`DocumentSource` (file, page, table, cell).
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from spinx_backend.contracts.common import DocumentSource, VerificationStatus
from spinx_backend.contracts.financials import (
    AccountingRegime,
    AuditStatus,
    CashFlowMethod,
    FinancialFact,
    FinancialStatement,
    LineItem,
    ReportScope,
    StatementType,
    Unit,
)
from spinx_backend.documents.bank_taxonomy import BANK_RULES
from spinx_backend.documents.classify import ReportPeriod, point_period_id
from spinx_backend.documents.mapping import MappedRow, map_rows
from spinx_backend.documents.numbers import UnitScale
from spinx_backend.documents.periods import (
    ColumnPeriod,
    PeriodBasis,
    resolve_flow_column,
    resolve_point_column,
)
from spinx_backend.documents.statements import Cell, Column, PageTable
from spinx_backend.documents.taxonomy import STATEMENT_PREFIX, Rule, rules_for
from spinx_backend.documents.text import fold
from spinx_backend.documents.validate import (
    KeyVerdict,
    RuleCheck,
    check_rules,
    derive_unreadable,
    resolve,
)

_POINT_STATEMENTS = (StatementType.BALANCE_SHEET, StatementType.OFF_BALANCE_SHEET)
RESTATED_NOTE = "Cột số liệu được ghi là trình bày lại."
_EPS_CANONICAL = {"IS.EPS_BASIC", "IS.EPS_DILUTED"}  # VND per share: never scaled by the unit
_VND = UnitScale(Decimal(1), "VND")


@dataclass(frozen=True, slots=True)
class DocumentContext:
    document_id: str
    file_name: str
    ticker: str
    regime: AccountingRegime
    scope: ReportScope
    audit_status: AuditStatus
    report: ReportPeriod | None


@dataclass(slots=True)
class StatementRun:
    statement_type: StatementType
    tables: list[PageTable]

    @property
    def pages(self) -> list[int]:
        return [t.page_number for t in self.tables]


@dataclass(slots=True)
class _Draft:
    mapped: MappedRow
    table: PageTable
    column: Column
    period: ColumnPeriod
    cell: Cell
    value: Decimal | None  # scaled to VND (EPS: VND per share); None = unreadable
    unit: Unit
    unit_label: str


@dataclass(slots=True)
class CheckReport:
    statement_type: StatementType
    period: str
    passed: int
    failed: int
    failures: list[str]


@dataclass(slots=True)
class AssemblyResult:
    statements: list[FinancialStatement]
    runs: list[StatementRun]
    checks: list[CheckReport]
    warnings: list[str] = field(default_factory=list)

    @property
    def fact_count(self) -> int:
        return sum(len(s.facts) for s in self.statements)

    def status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for statement in self.statements:
            for fact in statement.facts:
                counts[fact.status.value] += 1
        return dict(counts)


# ------------------------------------------------------------------------------ runs


def group_runs(tables: list[PageTable], max_gap: int = 2) -> tuple[list[StatementRun], list[str]]:
    """First run of each statement type; a table joins the open run of its type when it is on
    one of the next pages. Later repeats (e.g. an English copy) are skipped with a warning."""
    runs: dict[StatementType, StatementRun] = {}
    closed: set[StatementType] = set()
    warnings: list[str] = []
    for table in sorted(tables, key=lambda t: t.page_number):
        kind = table.statement_type
        run = runs.get(kind)
        if run is None and kind not in closed:
            runs[kind] = StatementRun(kind, [table])
        elif (
            run is not None and kind not in closed and table.page_number - run.pages[-1] <= max_gap
        ):
            run.tables.append(table)
        else:
            closed.add(kind)
            warnings.append(
                f"Bỏ qua bảng {kind.value} ở trang {table.page_number}: đã có bảng cùng loại ở "
                f"trang {runs[kind].pages[0] if kind in runs else '?'}."
            )
        for other, other_run in runs.items():
            if other is not kind and other_run.pages[-1] < table.page_number:
                closed.add(other)
    order = [
        StatementType.BALANCE_SHEET,
        StatementType.OFF_BALANCE_SHEET,
        StatementType.INCOME_STATEMENT,
        StatementType.CASH_FLOW,
    ]
    return sorted(
        runs.values(),
        key=lambda r: order.index(r.statement_type) if r.statement_type in order else 9,
    ), warnings


def _cash_flow_method(run: StatementRun, mapped: list[MappedRow]) -> CashFlowMethod:
    text = fold(" ".join(line for t in run.tables for line in t.header_lines))
    if "truc tiep" in text:
        return CashFlowMethod.DIRECT
    if "gian tiep" in text or any(m.key == "08" for m in mapped):
        return CashFlowMethod.INDIRECT
    return CashFlowMethod.INDIRECT


def _rules(ctx: DocumentContext, statement: StatementType, method: CashFlowMethod) -> list[Rule]:
    if ctx.regime is AccountingRegime.BANK_SBV:
        return BANK_RULES.get(statement, [])
    return rules_for(ctx.regime, statement, method.value)


def _column_periods(table: PageTable, report: ReportPeriod | None) -> list[ColumnPeriod]:
    n = len(table.columns)
    if table.statement_type in _POINT_STATEMENTS:
        return [resolve_point_column(c, c.index, report) for c in table.columns]
    return [resolve_flow_column(c, c.index, n, report) for c in table.columns]


def _column_label(column: Column) -> str:
    text = " ".join([column.group, *column.own]).strip()
    return text or f"cột {column.index + 1}"


# ------------------------------------------------------------------------------ assembly


def assemble(tables: list[PageTable], ctx: DocumentContext) -> AssemblyResult:
    runs, warnings = group_runs(tables)
    drafts: dict[tuple[StatementType, str], dict[str, _Draft]] = defaultdict(dict)
    methods: dict[StatementType, CashFlowMethod] = {}
    units: dict[StatementType, Decimal] = {}

    for run in runs:
        kind = run.statement_type
        has_codes = ctx.regime is not AccountingRegime.BANK_SBV and any(
            t.has_code_column for t in run.tables
        )
        rows = [row for t in run.tables for row in t.rows]
        table_of = {id(row): t for t in run.tables for row in t.rows}
        method = CashFlowMethod.INDIRECT
        mapped = map_rows(
            rows, ctx.regime, kind, has_codes=has_codes, cash_flow_method=method.value
        )
        if kind is StatementType.CASH_FLOW:
            method = _cash_flow_method(run, mapped)
            if method is CashFlowMethod.DIRECT:
                mapped = map_rows(
                    rows, ctx.regime, kind, has_codes=has_codes, cash_flow_method=method.value
                )
            methods[kind] = method
        unit = next((t.unit for t in run.tables if t.unit is not None), None)
        if unit is None:
            unit = _VND
            warnings.append(
                f"Không thấy đơn vị tính của {kind.value} (trang {run.pages[0]}); giả định VND."
            )
        units[kind] = unit.multiplier
        periods = {t.page_number: _column_periods(t, ctx.report) for t in run.tables}
        for t in run.tables:
            seen_periods: set[str] = set()
            resolved = periods[t.page_number]
            for i, (cp, col) in enumerate(zip(resolved, t.columns, strict=True)):
                if cp.period is None:
                    warnings.append(
                        f"Trang {t.page_number}: không xác định được kỳ của cột "
                        f"'{_column_label(col)}'; bỏ qua cột này."
                    )
                elif cp.period in seen_periods:
                    warnings.append(
                        f"Trang {t.page_number}: cột '{_column_label(col)}' trùng kỳ {cp.period} "
                        "với một cột khác; bỏ qua cột này."
                    )
                    resolved[i] = ColumnPeriod(None, cp.end, cp.months, cp.restated, cp.basis)
                else:
                    seen_periods.add(cp.period)
        for m in mapped:
            table = table_of[id(m.row)]
            for col, cell in zip(table.columns, m.row.cells, strict=True):
                if cell is None:
                    continue
                cp = periods[table.page_number][col.index]
                if cp.period is None:
                    continue
                eps = m.canonical in _EPS_CANONICAL
                value = None
                if cell.amount is not None:
                    value = cell.amount.value if eps else cell.amount.value * unit.multiplier
                bucket = drafts[(kind, cp.period)]
                if m.key in bucket:
                    warnings.append(
                        f"Trang {table.page_number}: chỉ tiêu {m.key} ({m.label}) lặp lại ở kỳ "
                        f"{cp.period}; giữ giá trị đầu tiên."
                    )
                    continue
                bucket[m.key] = _Draft(
                    m,
                    table,
                    col,
                    cp,
                    cell,
                    value,
                    Unit.VND_PER_SHARE if eps else Unit.VND,
                    "VND/cổ phiếu" if eps else unit.label,
                )

    # identities within each statement and period
    checks: dict[tuple[StatementType, str], list[RuleCheck]] = {}
    for (kind, period), bucket in drafts.items():
        values = {
            k: d.value
            for k, d in bucket.items()
            if d.value is not None and d.mapped.canonical not in _EPS_CANONICAL
        }
        method = methods.get(kind, CashFlowMethod.INDIRECT)
        checks[(kind, period)] = check_rules(
            values, _rules(ctx, kind, method), units.get(kind, Decimal(1))
        )

    extra = _cross_checks(drafts, ctx, units)

    statements: list[FinancialStatement] = []
    reports: list[CheckReport] = []
    for (kind, period), bucket in sorted(drafts.items(), key=lambda kv: (kv[0][0].value, kv[0][1])):
        rule_checks = checks[(kind, period)]
        verdicts = resolve(
            rule_checks,
            {k for k, d in bucket.items() if d.value is not None},
            describe={k: d.mapped.label for k, d in bucket.items()},
            extra_verified=extra.get((kind, period), {}),
        )
        unreadable = {k for k, d in bucket.items() if d.value is None}
        trusted = {
            k
            for k, d in bucket.items()
            if d.value is not None
            and (k not in verdicts or verdicts[k].status is not VerificationStatus.CONFLICT)
        }
        if unreadable:
            values = {k: d.value for k, d in bucket.items() if d.value is not None}
            method = methods.get(kind, CashFlowMethod.INDIRECT)
            derived = derive_unreadable(values, _rules(ctx, kind, method), unreadable, trusted)
            for key, note in derived.items():
                verdicts[key] = KeyVerdict(VerificationStatus.MISSING, [note])
        facts = [_to_fact(d, kind, period, ctx, verdicts.get(key)) for key, d in bucket.items()]
        statements.append(
            FinancialStatement(
                ticker=ctx.ticker,
                period=period,
                statement_type=kind,
                scope=ctx.scope,
                regime=ctx.regime,
                audit_status=ctx.audit_status,
                cash_flow_method=methods.get(kind) if kind is StatementType.CASH_FLOW else None,
                facts=facts,
            )
        )
        passed = [c for c in rule_checks if c.ok]
        passed_targets = {c.rule.target for c in passed}
        failed = [c for c in rule_checks if not c.ok and c.rule.target not in passed_targets]
        reports.append(
            CheckReport(kind, period, len(passed), len(failed), [c.rule.text for c in failed])
        )
    return AssemblyResult(statements, runs, reports, warnings)


def _period_end(drafts: dict[str, _Draft]) -> tuple[dt.date | None, int | None]:
    for d in drafts.values():
        return d.period.end, d.period.months
    return None, None


def _cross_checks(
    drafts: dict[tuple[StatementType, str], dict[str, _Draft]],
    ctx: DocumentContext,
    units: dict[StatementType, Decimal],
) -> dict[tuple[StatementType, str], dict[str, list[str]]]:
    """Enterprise templates: cash at period end (CF 70) = cash on the balance sheet (BS 110) at
    that date; cash at period start (CF 60) = BS 110 at the previous year-end / period start;
    profit before tax (IS 50) = CF 01 (indirect method)."""
    out: dict[tuple[StatementType, str], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    if ctx.regime not in (AccountingRegime.TT200_2014, AccountingRegime.TT99_2025):
        return out
    tolerance = max(units.values(), default=Decimal(1))
    for (kind, period), bucket in drafts.items():
        if kind is not StatementType.CASH_FLOW:
            continue
        end, months = _period_end(bucket)
        if end is None or months is None:
            continue
        start = _start_of(end, months)
        for cf_key, date, label in (("70", end, "cuối kỳ"), ("60", start, "đầu kỳ")):
            bs_period = point_period_id(date, ctx.report, False) if date else None
            cf = bucket.get(cf_key)
            bs = drafts.get((StatementType.BALANCE_SHEET, bs_period or ""), {}).get("110")
            if (
                cf
                and bs
                and cf.value is not None
                and bs.value is not None
                and abs(cf.value - bs.value) <= tolerance
            ):
                note = f"Khớp chéo: tiền {label} trên LCTT ({period}) = mã 110 BCĐKT ({bs_period})"
                out[(kind, period)][cf_key].append(note)
                out[(StatementType.BALANCE_SHEET, bs_period or "")]["110"].append(note)
        income = drafts.get((StatementType.INCOME_STATEMENT, period), {}).get("50")
        cf01 = bucket.get("01")
        if (
            income
            and cf01
            and income.value is not None
            and cf01.value is not None
            and abs(income.value - cf01.value) <= tolerance
        ):
            note = f"Khớp chéo: lợi nhuận trước thuế KQKD mã 50 = LCTT mã 01 ({period})"
            out[(kind, period)]["01"].append(note)
            out[(StatementType.INCOME_STATEMENT, period)]["50"].append(note)
    return out


def _start_of(end: dt.date, months: int) -> dt.date | None:
    """Balance date just before a flow period: e.g. 9 months to 30/09/2026 -> 31/12/2025."""
    month = end.month - months
    year = end.year
    while month <= 0:
        month += 12
        year -= 1
    if month == 12:
        return dt.date(year, 12, 31)
    return dt.date(year, month + 1, 1) - dt.timedelta(days=1)


def _to_fact(
    d: _Draft,
    kind: StatementType,
    period: str,
    ctx: DocumentContext,
    verdict: object,
) -> FinancialFact:
    prefix = STATEMENT_PREFIX[kind]
    code = d.mapped.row.code
    cell_ref = f"Mã số {code}" if code else d.mapped.label
    printed_page = d.table.page_label
    if printed_page and d.table.row_ref is not None:
        printed_page += f", dòng {d.table.row_ref.row_at(d.mapped.row.y)}"
    source = DocumentSource(
        document_id=ctx.document_id,
        file_name=ctx.file_name,
        period=period,
        page=d.table.page_number,
        printed_page=printed_page,
        table_id=f"{prefix}-p{d.table.page_number}",
        cell=f"{cell_ref} / {_column_label(d.column)}"[:200],
        excerpt=f"{d.mapped.row.label} | {d.cell.text}"[:500],
    )
    notes: list[str] = []
    if d.period.basis is PeriodBasis.POSITION:
        notes.append("Kỳ của cột được suy ra theo vị trí cột (tiêu đề cột không đọc được).")
    if d.period.restated:
        notes.append(RESTATED_NOTE)
    if not d.mapped.mapped:
        notes.append("Chỉ tiêu chưa có trong danh mục chuẩn; giữ nguyên như in trên báo cáo.")
    if d.value is None:
        status = VerificationStatus.MISSING
        notes.append(f"Ô số liệu trên trang {d.table.page_number} không đọc được: '{d.cell.text}'.")
        if isinstance(verdict, KeyVerdict):
            notes.extend(verdict.notes)
    else:
        assert isinstance(verdict, KeyVerdict | None)
        status = verdict.status if verdict else VerificationStatus.UNVERIFIED
        notes.extend(verdict.notes if verdict else [])
        if d.cell.amount is not None and d.cell.amount.repaired:
            notes.append(f"Đã sửa lỗi đọc dấu phân cách từ '{d.cell.text}'.")
    fact_id = f"{ctx.document_id[:12]}-{prefix}-{d.mapped.key}-{period}"
    return FinancialFact(
        id=fact_id,
        ticker=ctx.ticker,
        period=period,
        period_end=d.period.end,
        statement_type=kind,
        scope=ctx.scope,
        regime=ctx.regime,
        line_item=LineItem(
            canonical_code=d.mapped.canonical,
            label_vi=d.mapped.label,
            source_code=code,
        ),
        value=d.value,
        unit=d.unit,
        original_unit=d.unit_label,
        original_text=d.cell.text,
        status=status,
        sources=[source],
        validation_notes=notes,
    )
