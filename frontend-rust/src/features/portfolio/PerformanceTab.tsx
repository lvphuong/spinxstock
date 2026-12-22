// Performance over time: NAV against the money put in, time-weighted (TWR) and money-weighted
// (XIRR) returns, and returns by month. Computed by the sidecar from the ledger and the stored
// daily closes; "Tải giá lịch sử" fills the closes still missing (ticker and quarter only).
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { ChartFrame, LineChart, type ChartSeries } from "../../components/charts";
import { Empty, ErrorAlert, Loading, Notice, Segmented } from "../../components/common";
import { api, keys, usePerformance } from "../../ipc/api";
import type { PerformanceView, Portfolio } from "../../ipc/generated/contracts";
import { formatChangePct, formatDate, formatMoney, formatNumber, MISSING } from "../../lib/format";
import {
  monthGrid,
  PERF_RANGES,
  plClass,
  rangeStart,
  signedMoney,
  toMillions,
  type MonthCell,
  type PerfRange,
} from "./portfolio";

const MONTHS = ["T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9", "T10", "T11", "T12"];
const millions = (v: number) => `${formatNumber(v, 1)} triệu đồng`;
const pct = (v: number) => formatChangePct(v) ?? MISSING;

function Tile({ label, children, sub, className }: { label: string; children: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className="tile">
      <div className="tile__label">{label}</div>
      <div className={`tile__value ${className ?? ""}`}>{children}</div>
      <div className="tile__sub">{sub ?? " "}</div>
    </div>
  );
}

const missing = <span className="missing">{MISSING}</span>;

function Summary({ view }: { view: PerformanceView }) {
  return (
    <div className="tiles" aria-label="Tổng quan hiệu suất">
      <Tile
        label="Lợi suất theo thời gian (TWR)"
        className={plClass(view.twr_pct)}
        sub={
          view.twr_annualized_pct != null
            ? `năm hoá ${formatChangePct(view.twr_annualized_pct)}`
            : "chưa năm hoá (dưới 1 năm)"
        }
      >
        {view.twr_pct == null ? missing : pct(view.twr_pct)}
      </Tile>
      <Tile label="Lợi suất theo dòng tiền (XIRR)" className={plClass(view.xirr_pct)} sub="năm hoá">
        {view.xirr_pct == null ? missing : pct(view.xirr_pct)}
      </Tile>
      <Tile label="Lãi/lỗ trong khoảng" className={plClass(view.profit)} sub="NAV cuối − NAV đầu − vốn vào + vốn ra">
        {view.profit == null ? missing : signedMoney(view.profit)}
      </Tile>
      <Tile label="NAV cuối" sub={view.end ? `phiên ${formatDate(view.end)}` : undefined}>
        {view.nav_end == null ? missing : formatMoney(view.nav_end)}
      </Tile>
      <Tile label="Vốn vào / ra" sub={`ra ${formatMoney(view.flow_out)}`}>
        {formatMoney(view.flow_in)}
      </Tile>
    </div>
  );
}

function Charts({ view }: { view: PerformanceView }) {
  const labels = view.points.map((p) => formatDate(p.date));
  const money: ChartSeries[] = [
    { id: "nav", label: "NAV", color: "var(--series-1)", values: view.points.map((p) => toMillions(p.nav)) },
    {
      id: "invested",
      label: "Vốn góp ròng",
      color: "var(--series-2)",
      values: view.points.map((p) => toMillions(p.net_invested)),
    },
  ];
  const twr: ChartSeries[] = [
    { id: "twr", label: "TWR luỹ kế", color: "var(--series-1)", values: view.points.map((p) => p.twr_pct ?? null) },
  ];
  return (
    <>
      <ChartFrame
        title="NAV và vốn góp ròng"
        subtitle="triệu đồng, cuối mỗi phiên"
        series={money}
        labels={labels}
        formatValue={millions}
      >
        <LineChart
          labels={labels}
          series={money}
          formatValue={millions}
          formatTick={(v) => formatNumber(v, 0)}
          includeZero={false}
          ariaLabel="NAV và vốn góp ròng theo phiên"
        />
      </ChartFrame>
      <ChartFrame title="TWR luỹ kế" subtitle="%" series={twr} labels={labels} formatValue={pct}>
        <LineChart
          labels={labels}
          series={twr}
          formatValue={pct}
          formatTick={(v) => formatNumber(v, 0)}
          area
          ariaLabel="Lợi suất theo thời gian luỹ kế từ đầu khoảng"
        />
      </ChartFrame>
    </>
  );
}

function Cell({ cell }: { cell: MonthCell | null }) {
  if (!cell) return <td className="num muted">·</td>;
  if (cell.pct === null) return <td className="num muted">—</td>;
  return (
    <td className={`num ${plClass(cell.pct)}`} title={cell.partial ? "Chưa trọn tháng/năm" : undefined}>
      {formatChangePct(cell.pct)}
      {cell.partial && "*"}
    </td>
  );
}

function Months({ view }: { view: PerformanceView }) {
  const rows = monthGrid(view.months);
  if (rows.length === 0) return null;
  return (
    <section className="stack">
      <h2 className="section-title">Lợi suất theo tháng (TWR)</h2>
      <div className="table-wrap card card--flush">
        <table className="table table--compact" aria-label="Lợi suất theo tháng">
          <thead>
            <tr>
              <th>Năm</th>
              {MONTHS.map((m) => (
                <th key={m} className="num">
                  {m}
                </th>
              ))}
              <th className="num">Cả năm</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.year}>
                <th scope="row">{row.year}</th>
                {row.months.map((cell, i) => (
                  <Cell key={i} cell={cell} />
                ))}
                <Cell cell={row.total} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Empty>* Chưa trọn tháng hoặc năm (đầu/cuối khoảng, thiếu giá).</Empty>
    </section>
  );
}

export function PerformanceTab({ portfolio, marketOff }: { portfolio: Portfolio; marketOff: boolean }) {
  const client = useQueryClient();
  const [range, setRange] = useState<PerfRange>("all");
  const from = rangeStart(range);
  const performance = usePerformance(portfolio.id, from);
  const load = useMutation({
    mutationFn: () => api.performance(portfolio.id, from, true),
    onSuccess: (data) => {
      client.setQueryData(keys.performance(portfolio.id, from ?? ""), data);
      void client.invalidateQueries({
        queryKey: keys.allPerformance(portfolio.id),
        predicate: (q) => q.queryKey[2] !== (from ?? ""),
      });
      // the latest closes may be newer now
      void client.invalidateQueries({ queryKey: keys.portfolio(portfolio.id) });
      void client.invalidateQueries({ queryKey: keys.allPositions });
    },
  });

  const view = performance.data;
  return (
    <div className="stack">
      <div className="toolbar">
        <Segmented<PerfRange> label="Khoảng thời gian" value={range} onChange={setRange} options={PERF_RANGES} />
        <div className="toolbar__right">
          {view?.start && view.end && (
            <span className="hint">
              {formatDate(view.start)} – {formatDate(view.end)} · {view.points.length} phiên
            </span>
          )}
          <button
            type="button"
            className="button"
            onClick={() => load.mutate()}
            disabled={load.isPending || marketOff}
            title={
              marketOff
                ? "Cần API key DNSE"
                : "Lấy giá đóng cửa còn thiếu cho những ngày từng nắm mỗi mã (chỉ gửi mã và quý)"
            }
          >
            {load.isPending ? "Đang tải giá…" : "Tải giá lịch sử"}
          </button>
        </div>
      </div>
      <ErrorAlert error={performance.error} title="Không tính được hiệu suất" />
      <ErrorAlert error={load.error} title="Không tải được giá lịch sử" />
      {!view ? (
        performance.isPending && <Loading />
      ) : (
        <>
          {view.missing_prices.length > 0 && (
            <Notice tone="warn">
              Thiếu giá đóng cửa lịch sử của {view.missing_prices.join(", ")}: NAV những phiên đó để trống, không tính
              bằng 0.{" "}
              {marketOff ? (
                <>
                  Nhập API key DNSE ở mục <strong>Cài đặt</strong> để tải giá.
                </>
              ) : (
                "Bấm “Tải giá lịch sử”."
              )}
            </Notice>
          )}
          {view.warnings.length > 0 && (
            <Notice tone="warn">
              <ul>
                {view.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </Notice>
          )}
          {view.points.length > 0 && (
            <>
              <Summary view={view} />
              <Charts view={view} />
              <Months view={view} />
            </>
          )}
          <Notice>
            <ul>
              {view.notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          </Notice>
        </>
      )}
    </div>
  );
}
