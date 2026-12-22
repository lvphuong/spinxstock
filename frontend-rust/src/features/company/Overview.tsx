// Company overview: key figures as stat tiles, then period charts and end-of-day market charts.
import { useState } from "react";

import { ChartFrame, ColumnChart, LineChart, type ChartSeries } from "../../components/charts";
import { Cited, ErrorAlert, Loading, Notice, Segmented } from "../../components/common";
import {
  daysAgo,
  useFinancials,
  useForeign,
  useMarketStatus,
  useMetrics,
  usePrices,
} from "../../ipc/api";
import type { FinancialFact, Metric, PriceBarEOD, ReportScope } from "../../ipc/generated/contracts";
import { toNumber } from "../../lib/decimal";
import {
  formatChangePct,
  formatDate,
  formatNumber,
  formatPrice,
  formatValue,
  periodLabel,
} from "../../lib/format";
import {
  latestMetric,
  lineSeries,
  metricSeries,
  selectPeriods,
  type PeriodMode,
} from "../../lib/statements";
import { useCitation } from "../../state/nav";
import { PositionCard } from "../portfolio/PositionCard";

const TILES: { id: string; label: string }[] = [
  { id: "valuation.market_cap", label: "Vốn hoá" },
  { id: "valuation.pe_ttm", label: "P/E (TTM)" },
  { id: "valuation.pb", label: "P/B" },
  { id: "per_share.eps_ttm", label: "EPS (TTM)" },
  { id: "per_share.bvps", label: "BVPS" },
  { id: "profitability.roe_ttm", label: "ROE (TTM)" },
  { id: "profitability.roa_ttm", label: "ROA (TTM)" },
  { id: "leverage.debt_to_equity", label: "Nợ vay / VCSH" },
];

const BANK_TILES: { id: string; label: string }[] = [
  { id: "valuation.market_cap", label: "Vốn hoá" },
  { id: "valuation.pe_ttm", label: "P/E (TTM)" },
  { id: "valuation.pb", label: "P/B" },
  { id: "per_share.eps_ttm", label: "EPS (TTM)" },
  { id: "profitability.roe_ttm", label: "ROE (TTM)" },
  { id: "bank.nim_ttm", label: "NIM (TTM)" },
  { id: "bank.cir", label: "CIR" },
  { id: "bank.ldr_simple", label: "LDR" },
];

function Tile({ ticker, label, metric }: { ticker: string; label: string; metric: Metric | null }) {
  return (
    <div className="tile">
      <div className="tile__label">{label}</div>
      <div className="tile__value">
        <Cited
          text={metric ? formatValue(metric.value, metric.unit) : null}
          sources={metric?.sources ?? []}
          label={`${ticker} · ${label}`}
          notes={metric ? [metric.formula, ...metric.notes] : undefined}
        />
      </div>
      <div className="tile__sub">{metric ? periodLabel(metric.period) : " "}</div>
    </div>
  );
}

function PriceTile({ ticker, bars }: { ticker: string; bars: PriceBarEOD[] }) {
  const last = bars[bars.length - 1];
  const prev = bars[bars.length - 2];
  const change =
    last && prev && toNumber(prev.close)
      ? ((toNumber(last.close) ?? 0) / (toNumber(prev.close) ?? 1) - 1) * 100
      : null;
  return (
    <div className="tile">
      <div className="tile__label">Giá đóng cửa</div>
      <div className="tile__value">
        <Cited
          text={last ? `${formatPrice(last.close)} đ` : null}
          sources={last ? [...last.sources, ...(prev?.sources ?? [])] : []}
          label={`${ticker} · Giá đóng cửa ${last ? formatDate(last.date) : ""}`}
        />
      </div>
      <div className={`tile__sub ${change === null ? "" : change > 0 ? "up" : change < 0 ? "down" : ""}`}>
        {last ? (
          <>
            {formatDate(last.date)}
            {change !== null && (
              <>
                {" · "}
                <span aria-hidden="true">{change > 0 ? "▲" : change < 0 ? "▼" : ""}</span> {formatChangePct(change)}
              </>
            )}
          </>
        ) : (
          " "
        )}
      </div>
    </div>
  );
}

const ty = (v: number) => `${formatNumber(v, v !== 0 && Math.abs(v) < 100 ? 1 : 0)} tỷ`;
const pct = (v: number) => `${formatNumber(v, 1)}%`;

function isBank(facts: FinancialFact[]): boolean {
  const codes = new Set(facts.map((f) => f.line_item.canonical_code));
  return codes.has("IS.NET_INTEREST_INCOME") && !codes.has("IS.NET_REVENUE");
}

export function Overview({ ticker, scope }: { ticker: string; scope: ReportScope }) {
  const [mode, setMode] = useState<PeriodMode>("quarter");
  const financials = useFinancials(ticker, scope);
  const metrics = useMetrics(ticker, scope);
  const market = useMarketStatus();
  const configured = market.data?.configured ?? false;
  // signed in to a team server that shares market data, prices come from it without a key
  const available = configured || (market.data?.team ?? false);
  const prices = usePrices(ticker, daysAgo(365), available);
  const foreign = useForeign(ticker, daysAgo(45), available);
  const showCitation = useCitation((s) => s.show);

  if (financials.isPending || metrics.isPending) return <Loading />;
  const facts = financials.data?.facts ?? [];
  const metricList = metrics.data?.metrics ?? [];
  const bank = isBank(facts);
  const tiles = bank ? BANK_TILES : TILES;

  const periods = selectPeriods(
    facts.filter((f) => f.statement_type === "income_statement"),
    mode,
    mode === "quarter" ? 8 : 5,
    { continuous: true },
  );
  const revenueCode = bank ? "IS.TOTAL_OPERATING_INCOME" : "IS.NET_REVENUE";
  const revenue = lineSeries(facts, revenueCode, periods, 1e9);
  const profit = lineSeries(facts, "IS.NET_PROFIT", periods, 1e9);
  const incomeSeries: ChartSeries[] = [
    { id: "revenue", label: bank ? "Tổng thu nhập hoạt động" : "Doanh thu thuần", color: "var(--series-1)", values: revenue.values },
    { id: "profit", label: "Lợi nhuận sau thuế", color: "var(--series-2)", values: profit.values },
  ];
  const marginIds = bank
    ? [
        { id: "bank.nim_ttm", label: "NIM (TTM)" },
        { id: "bank.cir", label: "CIR" },
      ]
    : [
        { id: "profitability.gross_margin", label: "Biên lợi nhuận gộp" },
        { id: "profitability.net_margin", label: "Biên lợi nhuận ròng" },
      ];
  const marginSeries: ChartSeries[] = marginIds.map((m, i) => ({
    id: m.id,
    label: m.label,
    color: `var(--series-${i + 1})`,
    values: metricSeries(metricList, m.id, periods, 100).values,
  }));
  const labels = periods.map(periodLabel);

  function openFact(seriesIndex: number, categoryIndex: number) {
    const fact = (seriesIndex === 0 ? revenue : profit).facts[categoryIndex];
    if (!fact) return;
    showCitation({
      title: `${ticker} · ${fact.line_item.label_vi} · ${periodLabel(fact.period)}`,
      value: formatValue(fact.value, fact.unit),
      sources: fact.sources,
      notes: fact.validation_notes,
    });
  }

  const bars = prices.data ?? [];
  const foreignRows = foreign.data ?? [];

  return (
    <div className="stack">
      <ErrorAlert error={financials.error} title="Không tải được BCTC" />
      <ErrorAlert error={metrics.error} title="Không tính được chỉ số" />
      <PositionCard ticker={ticker} />
      <div className="tiles">
        {available && <PriceTile ticker={ticker} bars={bars} />}
        {tiles.map((t) => (
          <Tile key={t.id} ticker={ticker} label={t.label} metric={latestMetric(metricList, t.id)} />
        ))}
      </div>

      {facts.length === 0 ? (
        <Notice>
          Chưa có BCTC {scope === "consolidated" ? "hợp nhất" : "riêng lẻ"} đã bóc tách cho {ticker}. Nạp file ở tab
          Tài liệu.
        </Notice>
      ) : (
        <>
          <div className="toolbar">
            <Segmented
              label="Kỳ"
              value={mode}
              onChange={setMode}
              options={[
                { id: "quarter", label: "Theo quý" },
                { id: "year", label: "Theo năm" },
              ]}
            />
          </div>
          {periods.length === 0 ? (
            <Notice>Không có số liệu {mode === "quarter" ? "theo quý" : "cả năm"} trong các tài liệu đã nạp.</Notice>
          ) : (
            <div className="chart-grid">
              <ChartFrame
                title={bank ? "Thu nhập hoạt động và lợi nhuận" : "Doanh thu và lợi nhuận"}
                subtitle="Tỷ đồng · bấm vào cột để xem nguồn"
                series={incomeSeries}
                labels={labels}
                formatValue={ty}
              >
                <ColumnChart
                  categories={labels}
                  series={incomeSeries}
                  formatValue={ty}
                  formatTick={(v) => formatNumber(v, 0)}
                  ariaLabel="Doanh thu và lợi nhuận sau thuế theo kỳ"
                  onSelect={openFact}
                />
              </ChartFrame>
              <ChartFrame
                title={bank ? "NIM và CIR" : "Biên lợi nhuận"}
                subtitle="%"
                series={marginSeries}
                labels={labels}
                formatValue={pct}
              >
                <LineChart
                  labels={labels}
                  series={marginSeries}
                  formatValue={pct}
                  formatTick={(v) => `${formatNumber(v, 0)}%`}
                  ariaLabel="Biên lợi nhuận theo kỳ"
                />
              </ChartFrame>
            </div>
          )}
        </>
      )}

      {market.data && !available ? (
        <Notice tone="warn">Giá và giao dịch khối ngoại cần API key DNSE (mục Cài đặt).</Notice>
      ) : (
        <div className="chart-grid">
          {prices.isPending ? (
            <Loading label="Đang tải giá…" />
          ) : prices.error ? (
            <ErrorAlert error={prices.error} title="Không tải được giá" />
          ) : bars.length === 0 ? (
            <Notice>Chưa có dữ liệu giá.</Notice>
          ) : (
            <ChartFrame
              title="Giá đóng cửa 12 tháng"
              subtitle="Đồng/cổ phiếu · cuối ngày"
              series={[{ id: "close", label: "Giá đóng cửa", color: "var(--series-1)", values: bars.map((b) => toNumber(b.close)) }]}
              labels={bars.map((b) => formatDate(b.date))}
              formatValue={(v) => formatNumber(v, 0)}
            >
              <LineChart
                labels={bars.map((b) => formatDate(b.date))}
                series={[{ id: "close", label: "Giá đóng cửa", color: "var(--series-1)", values: bars.map((b) => toNumber(b.close)) }]}
                formatValue={(v) => formatNumber(v, 0)}
                ariaLabel="Giá đóng cửa 12 tháng"
                area
                includeZero={false}
              />
            </ChartFrame>
          )}
          {foreign.isPending ? (
            <Loading label="Đang tải khối ngoại…" />
          ) : foreign.error ? (
            <ErrorAlert error={foreign.error} title="Không tải được giao dịch khối ngoại" />
          ) : foreignRows.length === 0 ? (
            <Notice>Chưa có dữ liệu khối ngoại.</Notice>
          ) : (
            <ForeignChart rows={foreignRows} />
          )}
        </div>
      )}
    </div>
  );
}

function ForeignChart({ rows }: { rows: { date: string; net_value: string | null; net_volume: number }[] }) {
  const hasValue = rows.some((r) => r.net_value !== null);
  const labels = rows.map((r) => formatDate(r.date));
  const values = rows.map((r) => (hasValue ? (toNumber(r.net_value) ?? null) : r.net_volume));
  const scaled = values.map((v) => (v === null ? null : hasValue ? v / 1e9 : v));
  const fmt = hasValue ? (v: number) => `${formatNumber(v, 1)} tỷ` : (v: number) => `${formatNumber(v, 0)} cp`;
  const series: ChartSeries[] = [
    {
      id: "net",
      label: hasValue ? "Giá trị mua ròng" : "Khối lượng mua ròng",
      color: "var(--pos)",
      negativeColor: "var(--neg)",
      values: scaled,
    },
  ];
  return (
    <ChartFrame
      title="Khối ngoại mua/bán ròng"
      subtitle={hasValue ? "Tỷ đồng · dương: mua ròng, âm: bán ròng" : "Cổ phiếu · dương: mua ròng, âm: bán ròng"}
      series={series}
      labels={labels}
      formatValue={fmt}
    >
      <ColumnChart
        categories={labels}
        series={series}
        formatValue={fmt}
        formatTick={(v) => formatNumber(v, hasValue ? 0 : 0)}
        ariaLabel="Giao dịch ròng của nhà đầu tư nước ngoài theo phiên"
      />
    </ChartFrame>
  );
}
