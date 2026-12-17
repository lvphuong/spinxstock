// Pivot stored facts / metrics into "line × period" tables and chart series.
import type {
  FinancialFact,
  Metric,
  MetricCategory,
  StatementType,
} from "../ipc/generated/contracts";
import { isAnnual, isQuarter, periodOrder } from "./format";
import { toNumber } from "./decimal";

export type PeriodMode = "quarter" | "year";

export const STATEMENT_LABEL: Record<StatementType, string> = {
  balance_sheet: "Cân đối kế toán",
  income_statement: "Kết quả kinh doanh",
  cash_flow: "Lưu chuyển tiền tệ",
  equity_changes: "Biến động vốn chủ",
  off_balance_sheet: "Ngoại bảng",
  notes: "Thuyết minh",
};

export const CATEGORY_LABEL: Record<MetricCategory, string> = {
  growth: "Tăng trưởng",
  profitability: "Khả năng sinh lời",
  efficiency: "Hiệu quả hoạt động",
  leverage: "Đòn bẩy",
  liquidity: "Thanh khoản",
  cash_flow: "Dòng tiền",
  per_share: "Trên mỗi cổ phiếu",
  valuation: "Định giá",
  bank: "Chỉ số ngân hàng",
};

export function matchesMode(period: string, mode: PeriodMode): boolean {
  return mode === "year" ? isAnnual(period) : isQuarter(period);
}

/** Chronological (oldest first) periods present in `items`, for one mode, the last `limit`.
 * With `continuous`, missing quarters/years in between are included (as gaps), so a chart never
 * draws Q3/2025 next to Q3/2026 as if they were consecutive. */
export function selectPeriods(
  items: { period: string }[],
  mode: PeriodMode,
  limit: number,
  { continuous = false }: { continuous?: boolean } = {},
): string[] {
  const periods = [...new Set(items.map((i) => i.period))]
    .filter((p) => matchesMode(p, mode))
    .sort((a, b) => periodOrder(a) - periodOrder(b));
  if (!continuous || periods.length < 2) return periods.slice(-limit);
  return fillPeriods(periods[0], periods[periods.length - 1], mode).slice(-limit);
}

/** Every quarter (or year) from `first` to `last`, inclusive. */
export function fillPeriods(first: string, last: string, mode: PeriodMode): string[] {
  const parse = (p: string) => ({ year: Number(p.slice(0, 4)), q: mode === "quarter" ? Number(p.slice(5)) : 0 });
  const start = parse(first);
  const end = parse(last);
  const out: string[] = [];
  let { year, q } = start;
  while (year < end.year || (year === end.year && q <= end.q)) {
    out.push(mode === "quarter" ? `${year}Q${q}` : `${year}FY`);
    if (mode === "quarter") {
      q += 1;
      if (q > 4) {
        q = 1;
        year += 1;
      }
    } else {
      year += 1;
    }
    if (out.length > 400) break;
  }
  return out;
}

export interface StatementRow {
  code: string;
  label: string;
  sourceCode: string | null;
  depth: number;
  cells: Map<string, FinancialFact>;
}

function sourceCodeKey(code: string | null): number {
  if (!code) return Number.MAX_SAFE_INTEGER;
  const n = Number.parseFloat(code.replace(/[^\d.]/g, ""));
  return Number.isFinite(n) ? n : Number.MAX_SAFE_INTEGER - 1;
}

/** Rows of one statement ordered by the "Mã số" printed on the BCTC (then by code). */
export function pivotStatement(
  facts: FinancialFact[],
  type: StatementType,
  periods: string[],
): StatementRow[] {
  const wanted = new Set(periods);
  const rows = new Map<string, StatementRow>();
  const parents = new Map<string, string | null>();
  // newest period first, so the label/Mã số of the latest report wins
  const ordered = facts
    .filter((f) => f.statement_type === type)
    .sort((a, b) => periodOrder(b.period) - periodOrder(a.period));
  for (const fact of ordered) {
    const code = fact.line_item.canonical_code;
    let row = rows.get(code);
    if (!row) {
      row = {
        code,
        label: fact.line_item.label_vi,
        sourceCode: fact.line_item.source_code,
        depth: 0,
        cells: new Map(),
      };
      rows.set(code, row);
      parents.set(code, fact.line_item.parent_code);
    }
    if (wanted.has(fact.period) && !row.cells.has(fact.period)) row.cells.set(fact.period, fact);
  }
  for (const row of rows.values()) {
    let depth = 0;
    let parent = parents.get(row.code) ?? null;
    const seen = new Set<string>();
    while (parent && rows.has(parent) && !seen.has(parent) && depth < 6) {
      seen.add(parent);
      depth += 1;
      parent = parents.get(parent) ?? null;
    }
    row.depth = depth;
  }
  return [...rows.values()]
    .filter((row) => row.cells.size > 0)
    .sort(
      (a, b) =>
        sourceCodeKey(a.sourceCode) - sourceCodeKey(b.sourceCode) || a.code.localeCompare(b.code),
    );
}

export interface MetricRow {
  metricId: string;
  label: string;
  category: MetricCategory;
  cells: Map<string, Metric>;
}

export function pivotMetrics(metrics: Metric[], periods: string[]): MetricRow[] {
  const wanted = new Set(periods);
  const rows = new Map<string, MetricRow>();
  for (const metric of metrics) {
    let row = rows.get(metric.metric_id);
    if (!row) {
      row = { metricId: metric.metric_id, label: metric.label_vi, category: metric.category, cells: new Map() };
      rows.set(metric.metric_id, row);
    }
    if (wanted.has(metric.period)) row.cells.set(metric.period, metric);
  }
  return [...rows.values()].filter((row) => row.cells.size > 0);
}

/** Values of one line across periods (null where missing), in a display scale. */
export function lineSeries(
  facts: FinancialFact[],
  code: string,
  periods: string[],
  divisor = 1,
): { values: (number | null)[]; facts: (FinancialFact | null)[] } {
  const byPeriod = new Map<string, FinancialFact>();
  for (const fact of facts) {
    if (fact.line_item.canonical_code === code && !byPeriod.has(fact.period)) {
      byPeriod.set(fact.period, fact);
    }
  }
  const picked = periods.map((p) => byPeriod.get(p) ?? null);
  return {
    facts: picked,
    values: picked.map((f) => {
      const n = toNumber(f?.value);
      return n === null ? null : n / divisor;
    }),
  };
}

export function metricSeries(
  metrics: Metric[],
  metricId: string,
  periods: string[],
  multiplier = 1,
): { values: (number | null)[]; metrics: (Metric | null)[] } {
  const byPeriod = new Map<string, Metric>();
  for (const metric of metrics) {
    if (metric.metric_id === metricId) byPeriod.set(metric.period, metric);
  }
  const picked = periods.map((p) => byPeriod.get(p) ?? null);
  return {
    metrics: picked,
    values: picked.map((m) => {
      const n = toNumber(m?.value);
      return n === null ? null : n * multiplier;
    }),
  };
}

/** Latest metric with a value for an id (any period), or the latest missing one. */
export function latestMetric(metrics: Metric[], metricId: string): Metric | null {
  const candidates = metrics
    .filter((m) => m.metric_id === metricId)
    .sort((a, b) => periodOrder(b.period) - periodOrder(a.period));
  return candidates.find((m) => m.value !== null) ?? candidates[0] ?? null;
}
