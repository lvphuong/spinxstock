// Financial statements as "line × period" tables; every cell opens its source page.
import { useState } from "react";

import { Cited, ErrorAlert, Loading, Notice, Segmented, Tabs } from "../../components/common";
import { useFinancials } from "../../ipc/api";
import type { ReportScope, StatementType } from "../../ipc/generated/contracts";
import { formatDecimal } from "../../lib/decimal";
import { formatCell, formatInScale, formatValue, MONEY_SCALE_LABEL, periodLabel, type MoneyScale } from "../../lib/format";
import { pivotStatement, selectPeriods, STATEMENT_LABEL, type PeriodMode } from "../../lib/statements";

const TYPES: StatementType[] = ["income_statement", "balance_sheet", "cash_flow"];

export function StatementsTab({ ticker, scope }: { ticker: string; scope: ReportScope }) {
  const financials = useFinancials(ticker, scope);
  const [type, setType] = useState<StatementType>("income_statement");
  const [mode, setMode] = useState<PeriodMode>("year");
  const [scale, setScale] = useState<MoneyScale>("ty");

  if (financials.isPending) return <Loading />;
  if (financials.error) return <ErrorAlert error={financials.error} title="Không tải được BCTC" />;
  const facts = financials.data.facts;
  const available = TYPES.filter((t) => facts.some((f) => f.statement_type === t));
  if (available.length === 0) {
    return <Notice>Chưa có BCTC đã bóc tách cho {ticker} ({scope === "consolidated" ? "hợp nhất" : "riêng lẻ"}).</Notice>;
  }
  const current = available.includes(type) ? type : available[0];
  const ofType = facts.filter((f) => f.statement_type === current);
  const periods = selectPeriods(ofType, mode, 8);
  const rows = pivotStatement(facts, current, periods);
  const hierarchical = rows.some((row) => row.depth > 0);

  return (
    <div className="stack">
      <div className="toolbar">
        <Tabs
          tabs={available.map((t) => ({ id: t, label: STATEMENT_LABEL[t] }))}
          value={current}
          onChange={setType}
        />
        <div className="toolbar__right">
          <Segmented
            label="Kỳ"
            value={mode}
            onChange={setMode}
            options={[
              { id: "year", label: "Năm" },
              { id: "quarter", label: "Quý" },
            ]}
          />
          <Segmented
            label="Đơn vị"
            value={scale}
            onChange={setScale}
            options={[
              { id: "ty", label: "Tỷ đồng" },
              { id: "trieu", label: "Triệu đồng" },
            ]}
          />
        </div>
      </div>
      {periods.length === 0 ? (
        <Notice>Không có số liệu {mode === "year" ? "cả năm" : "theo quý"} cho báo cáo này.</Notice>
      ) : (
        <div className="table-wrap card card--flush">
          <table className="table table--statement">
            <caption className="table__caption">
              {STATEMENT_LABEL[current]} · đơn vị tiền: {MONEY_SCALE_LABEL[scale]} · bấm vào số để xem trang gốc
            </caption>
            <thead>
              <tr>
                <th className="code-col">Mã số</th>
                <th className="label-col">Chỉ tiêu</th>
                {periods.map((p) => (
                  <th key={p} className="num">
                    {periodLabel(p)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.code} className={hierarchical && row.depth === 0 ? "row-total" : undefined}>
                  <td className="code-col muted">{row.sourceCode ?? ""}</td>
                  <th scope="row" className="label-col" style={{ paddingLeft: 10 + row.depth * 14 }} title={row.code}>
                    {row.label}
                  </th>
                  {periods.map((p) => {
                    const fact = row.cells.get(p);
                    const flagged = fact && fact.status !== "verified";
                    return (
                      <td key={p} className={`num${flagged ? ` cell--${fact.status}` : ""}`}>
                        {fact ? (
                          <>
                            <Cited
                              text={formatCell(fact.value, fact.unit, scale)}
                              drawerValue={
                                fact.unit === "VND" && fact.value !== null
                                  ? `${formatInScale(fact.value, scale)} ${MONEY_SCALE_LABEL[scale]}`
                                  : undefined
                              }
                              sources={fact.sources}
                              label={`${ticker} · ${fact.line_item.label_vi} · ${periodLabel(p)}`}
                              notes={[
                                fact.unit === "VND" && fact.value !== null
                                  ? `Giá trị chính xác: ${formatDecimal(fact.value, 0)} đồng`
                                  : `Giá trị: ${formatValue(fact.value, fact.unit) ?? "—"}`,
                                ...(fact.original_text ? [`Chuỗi gốc: ${fact.original_text} ${fact.original_unit ?? ""}`] : []),
                                ...fact.validation_notes,
                              ]}
                            />
                            {flagged && (
                              <span className="cell-flag" title={fact.validation_notes.join("\n") || fact.status}>
                                {fact.status === "conflict" ? " ≠" : " ?"}
                              </span>
                            )}
                          </>
                        ) : (
                          <span className="muted" title="Chưa có dữ liệu">—</span>
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="hint">
        “?” chưa đối chiếu được đẳng thức kế toán · “≠” lệch giữa các tài liệu · “—” chưa có dữ liệu cho kỳ đó.
      </p>
    </div>
  );
}
