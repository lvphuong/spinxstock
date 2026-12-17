// Computed ratios by category and period; the formula and inputs are one click away.
import { useState } from "react";

import { Cited, ErrorAlert, Loading, Notice, Segmented } from "../../components/common";
import { useMetrics } from "../../ipc/api";
import type { MetricCategory, ReportScope } from "../../ipc/generated/contracts";
import { formatValue, periodLabel } from "../../lib/format";
import { CATEGORY_LABEL, pivotMetrics, selectPeriods, type PeriodMode } from "../../lib/statements";

const ORDER: MetricCategory[] = [
  "valuation",
  "growth",
  "profitability",
  "bank",
  "efficiency",
  "leverage",
  "liquidity",
  "cash_flow",
  "per_share",
];

export function MetricsTab({ ticker, scope }: { ticker: string; scope: ReportScope }) {
  const metrics = useMetrics(ticker, scope);
  const [mode, setMode] = useState<PeriodMode>("year");

  if (metrics.isPending) return <Loading />;
  if (metrics.error) return <ErrorAlert error={metrics.error} title="Không tính được chỉ số" />;
  const list = metrics.data.metrics;
  if (list.length === 0) return <Notice>Chưa có chỉ số: cần BCTC đã bóc tách cho {ticker}.</Notice>;
  const periods = selectPeriods(list, mode, 8);
  const rows = pivotMetrics(list, periods);

  return (
    <div className="stack">
      <div className="toolbar">
        <Segmented
          label="Kỳ"
          value={mode}
          onChange={setMode}
          options={[
            { id: "year", label: "Năm" },
            { id: "quarter", label: "Quý (TTM)" },
          ]}
        />
      </div>
      {periods.length === 0 ? (
        <Notice>Không có chỉ số {mode === "year" ? "cả năm" : "theo quý"}.</Notice>
      ) : (
        <div className="table-wrap card card--flush">
          <table className="table table--statement">
            <caption className="table__caption">
              Chỉ số tính từ BCTC đã bóc tách (pandas, không dùng LLM) · bấm vào số để xem công thức và nguồn
            </caption>
            <thead>
              <tr>
                <th className="label-col">Chỉ số</th>
                {periods.map((p) => (
                  <th key={p} className="num">
                    {periodLabel(p)}
                  </th>
                ))}
              </tr>
            </thead>
            {ORDER.map((category) => {
              const group = rows.filter((r) => r.category === category);
              if (group.length === 0) return null;
              return (
                <tbody key={category}>
                  <tr className="row-group">
                    <th colSpan={periods.length + 1}>{CATEGORY_LABEL[category]}</th>
                  </tr>
                  {group.map((row) => {
                    const sample = [...row.cells.values()][0];
                    return (
                      <tr key={row.metricId}>
                        <th scope="row" className="label-col" title={sample?.formula}>
                          {row.label}
                        </th>
                        {periods.map((p) => {
                          const metric = row.cells.get(p);
                          return (
                            <td key={p} className="num">
                              {metric ? (
                                <Cited
                                  text={formatValue(metric.value, metric.unit)}
                                  sources={metric.sources}
                                  label={`${ticker} · ${metric.label_vi} · ${periodLabel(p)}`}
                                  notes={[`Công thức: ${metric.formula}`, ...metric.notes]}
                                />
                              ) : (
                                <span className="muted" title="Chưa có dữ liệu">
                                  —
                                </span>
                              )}
                            </td>
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              );
            })}
          </table>
        </div>
      )}
    </div>
  );
}
