// The holdings' fundamentals side by side, and the portfolio's P/E, P/B and ROE weighted by
// market value, each saying how much of the portfolio it covers and which tickers it leaves out.
import { Cited, Empty } from "../../components/common";
import type { Holding, Metric, PortfolioMetric, PortfolioView } from "../../ipc/generated/contracts";
import { formatNumber, formatValue, periodLabel } from "../../lib/format";
import { useNav } from "../../state/nav";

const COLUMNS: { id: string; label: string }[] = [
  { id: "valuation.pe_ttm", label: "P/E" },
  { id: "valuation.pb", label: "P/B" },
  { id: "profitability.roe_ttm", label: "ROE" },
  { id: "growth.net_profit_yoy", label: "LNST so cùng kỳ" },
  { id: "leverage.debt_to_equity", label: "Nợ/VCSH" },
];

function AggregateTile({ metric }: { metric: PortfolioMetric }) {
  const text = formatValue(metric.value, metric.unit);
  const notes = [
    `Công thức: ${metric.formula}`,
    ...(metric.included.length ? [`Gồm: ${metric.included.join(", ")}`] : []),
    ...metric.excluded.map((e) => `Không gồm ${e.ticker}: ${e.reason}`),
    ...metric.notes,
  ];
  return (
    <div className="tile">
      <div className="tile__label">{metric.label_vi}</div>
      <div className="tile__value">
        <Cited text={text} sources={metric.sources} label={metric.label_vi} notes={notes} />
      </div>
      <div className="tile__sub">
        {metric.coverage_pct != null
          ? `phủ ${formatNumber(metric.coverage_pct, 1)}% giá trị`
          : "chưa tính được"}
      </div>
    </div>
  );
}

function MetricCell({ holding, metricId }: { holding: Holding; metricId: string }) {
  const metric: Metric | undefined = holding.key_metrics.find((m) => m.metric_id === metricId);
  const text = metric ? formatValue(metric.value, metric.unit) : null;
  return (
    <td className="num" onClick={(e) => e.stopPropagation()}>
      {text === null ? (
        <span className="muted">—</span>
      ) : (
        <Cited
          text={text}
          sources={metric?.sources ?? []}
          label={`${holding.ticker} · ${metric?.label_vi ?? ""} · ${metric ? periodLabel(metric.period) : ""}`}
          notes={metric?.notes}
        />
      )}
    </td>
  );
}

export function FundamentalsTab({ view }: { view: PortfolioView }) {
  const openCompany = useNav((s) => s.openCompany);
  const { holdings, aggregates } = view;
  if (holdings.length === 0) {
    return <Empty>Danh mục chưa nắm mã nào.</Empty>;
  }
  const excluded = aggregates.filter((a) => a.excluded.length > 0);
  return (
    <div className="stack">
      <div className="tiles" aria-label="Chỉ số cơ bản của danh mục">
        {aggregates.map((a) => (
          <AggregateTile key={a.metric_id} metric={a} />
        ))}
      </div>
      {excluded.length > 0 && (
        <ul className="hint" aria-label="Mã không tính vào chỉ số danh mục">
          {excluded.map((a) => (
            <li key={a.metric_id}>
              {a.label_vi} không gồm: {a.excluded.map((e) => `${e.ticker} (${e.reason})`).join("; ")}.
            </li>
          ))}
        </ul>
      )}
      <div className="table-wrap card card--flush">
        <table className="table" aria-label="Chỉ số cơ bản từng mã">
          <thead>
            <tr>
              <th>Mã</th>
              <th className="num">Tỷ trọng</th>
              {COLUMNS.map((c) => (
                <th key={c.id} className="num">
                  {c.label}
                </th>
              ))}
              <th>Kỳ BCTC mới nhất</th>
              <th className="num">Tài liệu</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {holdings.map((h) => (
              <tr key={h.ticker} className="row-link" onClick={() => openCompany(h.ticker, "metrics")}>
                <th scope="row">
                  <span className="ticker">{h.ticker}</span>
                </th>
                <td className="num">
                  {h.weight_pct == null ? <span className="muted">—</span> : `${formatNumber(h.weight_pct, 1)}%`}
                </td>
                {COLUMNS.map((c) => (
                  <MetricCell key={c.id} holding={h} metricId={c.id} />
                ))}
                <td>{h.latest_period ? periodLabel(h.latest_period) : <span className="muted">Chưa nạp BCTC</span>}</td>
                <td className="num">{h.document_count}</td>
                <td className="actions">
                  {!h.latest_period && (
                    <button
                      type="button"
                      className="button button--small"
                      onClick={(e) => {
                        e.stopPropagation();
                        useNav.setState({ screen: "documents", ticker: h.ticker });
                      }}
                    >
                      Nạp BCTC
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Empty>
        Chỉ số mỗi mã tính từ BCTC đã nạp và giá đóng cửa mới nhất, như ở màn Doanh nghiệp. P/E và P/B danh mục gộp
        theo lợi suất (E/P, B/P), không lấy trung bình cộng. Bấm một dòng để xem chỉ số của mã đó.
      </Empty>
    </div>
  );
}
