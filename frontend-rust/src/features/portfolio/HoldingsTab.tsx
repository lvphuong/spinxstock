// What is held now, valued at the latest stored close, and the positions already closed.
import { ChartFrame, ColumnChart, type ChartSeries } from "../../components/charts";
import { Cited, Empty } from "../../components/common";
import type { Holding, PortfolioView } from "../../ipc/generated/contracts";
import { formatDecimal } from "../../lib/decimal";
import { formatChangePct, formatDate, formatNumber, formatPrice } from "../../lib/format";
import { useNav } from "../../state/nav";
import { plClass, signedMoney } from "./portfolio";

const money = (value: string) => formatDecimal(value, 0) ?? value;
const pct = (value: number) => `${formatNumber(value, 1)}%`;

function HoldingRow({ holding }: { holding: Holding }) {
  const openCompany = useNav((s) => s.openCompany);
  const close = holding.last_close;
  const change = close?.change_pct ?? null;
  return (
    <tr className="row-link" onClick={() => openCompany(holding.ticker)}>
      <th scope="row">
        <span className="ticker">{holding.ticker}</span>
        {holding.exchange && <span className="exchange">{holding.exchange}</span>}
      </th>
      <td className="name-cell">
        <div className="truncate" title={holding.name_vi ?? undefined}>
          {holding.name_vi ?? <span className="muted">—</span>}
        </div>
        {holding.notes.length > 0 && (
          <div className="row-note" title={holding.notes.join("\n")}>
            {holding.notes[0]}
          </div>
        )}
      </td>
      <td className="num">
        {money(String(holding.quantity))}
        {holding.pending_quantity > 0 && (
          <div className="row-note">chờ về {money(String(holding.pending_quantity))}</div>
        )}
      </td>
      <td className="num">{formatPrice(holding.avg_cost)}</td>
      <td className="num" onClick={(e) => e.stopPropagation()}>
        <Cited
          text={close ? formatPrice(close.close) : null}
          sources={close?.sources ?? []}
          label={`${holding.ticker} · Giá đóng cửa ${close ? formatDate(close.date) : ""}`}
        />
        {close && (
          <div className={`row-note ${plClass(change)}`}>
            {formatDate(close.date)}
            {change !== null && ` · ${formatChangePct(change)}`}
          </div>
        )}
      </td>
      <td className="num">{money(holding.cost_value)}</td>
      <td className="num">
        <Cited text={holding.market_value === null ? null : money(holding.market_value)} sources={[]} label="" />
      </td>
      <td className={`num ${plClass(holding.unrealized_pl)}`}>
        {holding.unrealized_pl === null ? <span className="muted">—</span> : signedMoney(holding.unrealized_pl)}
      </td>
      <td className={`num ${plClass(holding.unrealized_pct)}`}>
        {formatChangePct(holding.unrealized_pct) ?? <span className="muted">—</span>}
      </td>
      <td className="num">{holding.weight_pct === null ? <span className="muted">—</span> : pct(holding.weight_pct)}</td>
    </tr>
  );
}

function WeightChart({ holdings }: { holdings: Holding[] }) {
  const tickers = holdings.map((h) => h.ticker);
  const series: ChartSeries[] = [
    { id: "weight", label: "Tỷ trọng", color: "var(--series-1)", values: holdings.map((h) => h.weight_pct) },
  ];
  return (
    <ChartFrame title="Tỷ trọng theo giá trị" subtitle="%" series={series} labels={tickers} formatValue={pct}>
      <ColumnChart
        categories={tickers}
        series={series}
        formatValue={pct}
        formatTick={(v) => formatNumber(v, 0)}
        ariaLabel="Tỷ trọng từng mã trong danh mục theo giá trị thị trường"
      />
    </ChartFrame>
  );
}

export function HoldingsTab({ view }: { view: PortfolioView }) {
  const openCompany = useNav((s) => s.openCompany);
  const { holdings, closed } = view;
  if (holdings.length === 0 && closed.length === 0) {
    return (
      <div className="card empty-state">
        <h2>Chưa có cổ phiếu trong danh mục</h2>
        <p>
          Mở tab <strong>Giao dịch</strong> để nhập: “Số dư đầu kỳ” cho cổ phiếu đang nắm (giá vốn bình quân của bạn),
          hoặc “Mua” với từng lệnh khớp.
        </p>
      </div>
    );
  }
  const weighted = holdings.length >= 2 && holdings.every((h) => h.weight_pct !== null);
  return (
    <div className="stack">
      {holdings.length > 0 && (
        <div className="table-wrap card card--flush">
          <table className="table" aria-label="Cổ phiếu đang nắm">
            <thead>
              <tr>
                <th>Mã</th>
                <th>Doanh nghiệp</th>
                <th className="num">Số lượng</th>
                <th className="num">Giá vốn BQ</th>
                <th className="num">Giá đóng cửa</th>
                <th className="num">Giá vốn</th>
                <th className="num">Giá trị</th>
                <th className="num">Lãi/lỗ</th>
                <th className="num">%</th>
                <th className="num">Tỷ trọng</th>
              </tr>
            </thead>
            <tbody>
              {holdings.map((h) => (
                <HoldingRow key={h.ticker} holding={h} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {holdings.length > 0 && (
        <Empty>
          Đơn vị: đồng. Giá vốn bình quân đã gồm phí mua. Giá trị = số lượng được hưởng (gồm phần chờ về) × giá đóng
          cửa mới nhất. Bấm vào một dòng để mở trang doanh nghiệp.
        </Empty>
      )}
      {weighted && <WeightChart holdings={holdings} />}

      {closed.length > 0 && (
        <section className="stack">
          <h2 className="section-title">Đã đóng vị thế</h2>
          <div className="table-wrap card card--flush">
            <table className="table table--compact" aria-label="Vị thế đã đóng">
              <thead>
                <tr>
                  <th>Mã</th>
                  <th>Doanh nghiệp</th>
                  <th className="num">Lãi/lỗ đã thực hiện</th>
                  <th className="num">Cổ tức</th>
                  <th>Giao dịch cuối</th>
                </tr>
              </thead>
              <tbody>
                {closed.map((c) => (
                  <tr key={c.ticker} className="row-link" onClick={() => openCompany(c.ticker)}>
                    <th scope="row">
                      <span className="ticker">{c.ticker}</span>
                    </th>
                    <td className="name-cell">{c.name_vi ?? <span className="muted">—</span>}</td>
                    <td className={`num ${plClass(c.realized_pl)}`}>{signedMoney(c.realized_pl)}</td>
                    <td className="num">{money(c.dividend_income)}</td>
                    <td>{formatDate(c.last_date)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
