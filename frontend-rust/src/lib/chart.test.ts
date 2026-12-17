import { describe, expect, it } from "vitest";

import type { FinancialFact, Metric } from "../ipc/generated/contracts";
import { columnPath, linePath, nearestIndex, niceRangeTicks, niceTicks, scaleLinear } from "./chart";
import { fillPeriods, latestMetric, lineSeries, pivotStatement, selectPeriods } from "./statements";

describe("chart helpers", () => {
  it("nice ticks include zero and cover the data", () => {
    const ticks = niceTicks(12, 137);
    expect(ticks[0]).toBe(0);
    expect(ticks.at(-1)).toBeGreaterThanOrEqual(137);
    expect(ticks).toEqual([0, 50, 100, 150]);
    const mixed = niceTicks(-30, 80);
    expect(mixed).toContain(0);
    expect(mixed[0]).toBeLessThanOrEqual(-30);
  });

  it("range ticks need not include zero", () => {
    expect(niceRangeTicks(21_300, 28_900)).toEqual([20_000, 22_000, 24_000, 26_000, 28_000, 30_000]);
  });

  it("scales linearly and survives an empty domain", () => {
    const y = scaleLinear([0, 100], [200, 0]);
    expect(y(0)).toBe(200);
    expect(y(50)).toBe(100);
    expect(scaleLinear([5, 5], [0, 10])(5)).toBe(0);
  });

  it("columns round only the data end", () => {
    const up = columnPath(10, 20, 100, 40);
    expect(up.startsWith("M10,100V44Q10,40 14,40")).toBe(true);
    const down = columnPath(10, 20, 100, 160);
    expect(down.startsWith("M10,100V156Q10,160 14,160")).toBe(true);
    expect(columnPath(10, 20, 100, 100)).toBe("");
  });

  it("lines break at missing values", () => {
    expect(linePath([{ x: 0, y: 1 }, { x: 1, y: 2 }, null, { x: 3, y: 4 }])).toBe("M0.0,1.0L1.0,2.0M3.0,4.0");
  });

  it("finds the nearest category", () => {
    expect(nearestIndex(118, 40, 50, 5)).toBe(2);
    expect(nearestIndex(-100, 40, 50, 5)).toBe(0);
    expect(nearestIndex(9999, 40, 50, 5)).toBe(4);
    expect(nearestIndex(10, 0, 50, 0)).toBe(-1);
  });
});

function fact(code: string, period: string, value: string | null, extra: Partial<FinancialFact["line_item"]> = {}): FinancialFact {
  return {
    id: `${code}-${period}`,
    ticker: "HPG",
    period,
    statement_type: "income_statement",
    scope: "consolidated",
    line_item: { canonical_code: code, label_vi: code, source_code: null, parent_code: null, ...extra },
    value,
    unit: "VND",
    original_unit: null,
    original_text: null,
    status: value === null ? "missing" : "verified",
    sources: [],
    validation_notes: [],
    period_end: null,
    regime: "TT200_2014",
  } as unknown as FinancialFact;
}

describe("statement pivots", () => {
  const facts = [
    fact("IS.REVENUE", "2025Q3", "36000000000000", { source_code: "01" }),
    fact("IS.REVENUE", "2025Q2", "35000000000000", { source_code: "01" }),
    fact("IS.REVENUE", "2024FY", "138855000000000", { source_code: "01" }),
    fact("IS.NET_REVENUE", "2025Q3", "35900000000000", { source_code: "10" }),
    fact("IS.COGS", "2025Q3", "30000000000000", { source_code: "11", parent_code: "IS.NET_REVENUE" }),
  ];

  it("selects the last N periods of a mode, oldest first", () => {
    expect(selectPeriods(facts, "quarter", 8)).toEqual(["2025Q2", "2025Q3"]);
    expect(selectPeriods(facts, "quarter", 1)).toEqual(["2025Q3"]);
    expect(selectPeriods(facts, "year", 8)).toEqual(["2024FY"]);
  });

  it("fills missing quarters and years for charts", () => {
    expect(fillPeriods("2025Q3", "2026Q2", "quarter")).toEqual(["2025Q3", "2025Q4", "2026Q1", "2026Q2"]);
    expect(fillPeriods("2022FY", "2024FY", "year")).toEqual(["2022FY", "2023FY", "2024FY"]);
    const sparse = [{ period: "2024Q3" }, { period: "2025Q3" }];
    expect(selectPeriods(sparse, "quarter", 8)).toEqual(["2024Q3", "2025Q3"]);
    expect(selectPeriods(sparse, "quarter", 8, { continuous: true })).toEqual([
      "2024Q3",
      "2024Q4",
      "2025Q1",
      "2025Q2",
      "2025Q3",
    ]);
    expect(selectPeriods(sparse, "quarter", 2, { continuous: true })).toEqual(["2025Q2", "2025Q3"]);
  });

  it("orders rows by Mã số and indents children", () => {
    const rows = pivotStatement(facts, "income_statement", ["2025Q2", "2025Q3"]);
    expect(rows.map((r) => r.code)).toEqual(["IS.REVENUE", "IS.NET_REVENUE", "IS.COGS"]);
    expect(rows.map((r) => r.depth)).toEqual([0, 0, 1]);
    expect(rows[0].cells.get("2025Q2")?.value).toBe("35000000000000");
    expect(rows[1].cells.has("2025Q2")).toBe(false);
  });

  it("builds a chart series in a display scale with gaps", () => {
    const series = lineSeries(facts, "IS.REVENUE", ["2025Q1", "2025Q2", "2025Q3"], 1e9);
    expect(series.values).toEqual([null, 35000, 36000]);
    expect(series.facts[0]).toBeNull();
  });

  it("picks the latest metric that has a value", () => {
    const m = (period: string, value: string | null) => ({ metric_id: "roe", period, value }) as Metric;
    expect(latestMetric([m("2024FY", "0.12"), m("2025Q3", null), m("2025Q2", "0.1")], "roe")?.period).toBe("2025Q2");
    expect(latestMetric([m("2025Q3", null)], "roe")?.period).toBe("2025Q3");
    expect(latestMetric([], "roe")).toBeNull();
  });
});
