import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Cited, Empty, ErrorAlert, Loading, Notice } from "../../components/common";
import { api, keys, useBackendReady, useMarketStatus, useWatchlist } from "../../ipc/api";
import type { Metric, WatchlistItem } from "../../ipc/generated/contracts";
import { formatChangePct, formatDate, formatPrice, formatValue, periodLabel } from "../../lib/format";
import { useNav } from "../../state/nav";

export const TICKER_RE = /^[A-Z0-9]{3,10}$/;

const COLUMNS: { id: string; label: string }[] = [
  { id: "valuation.pe_ttm", label: "P/E" },
  { id: "valuation.pb", label: "P/B" },
  { id: "profitability.roe_ttm", label: "ROE" },
  { id: "growth.net_profit_yoy", label: "LNST YoY" },
];

function MetricCell({ item, metricId, label }: { item: WatchlistItem; metricId: string; label: string }) {
  const metric: Metric | undefined = item.key_metrics.find((m) => m.metric_id === metricId);
  return (
    <Cited
      text={metric ? formatValue(metric.value, metric.unit) : null}
      sources={metric?.sources ?? []}
      label={`${item.ticker} · ${label}${metric ? ` (${periodLabel(metric.period)})` : ""}`}
      notes={metric ? [metric.formula, ...metric.notes] : undefined}
    />
  );
}

function Row({ item, onRemove, removing }: { item: WatchlistItem; onRemove: () => void; removing: boolean }) {
  const { openCompany, openReport } = useNav();
  const close = item.last_close;
  const change = close?.change_pct ?? null;
  return (
    <tr className="row-link" onClick={() => openCompany(item.ticker)}>
      <th scope="row">
        <span className="ticker">{item.ticker}</span>
        {item.exchange && <span className="exchange">{item.exchange}</span>}
      </th>
      <td className="name-cell">
        <div className="truncate" title={item.name_vi ?? undefined}>
          {item.name_vi ?? <span className="muted">—</span>}
        </div>
        {item.notes.length > 0 && (
          <div className="row-note" title={item.notes.join("\n")}>
            {item.notes[0]}
          </div>
        )}
      </td>
      <td className="num" onClick={(e) => e.stopPropagation()}>
        <Cited
          text={close ? formatPrice(close.close) : null}
          sources={close?.sources ?? []}
          label={`${item.ticker} · Giá đóng cửa ${close ? formatDate(close.date) : ""}`}
        />
        {close && <div className="row-note">{formatDate(close.date)}</div>}
      </td>
      <td className={`num ${change === null ? "" : change > 0 ? "up" : change < 0 ? "down" : ""}`}>
        {change === null ? <span className="muted">—</span> : (
          <>
            <span aria-hidden="true">{change > 0 ? "▲ " : change < 0 ? "▼ " : ""}</span>
            {formatChangePct(change)}
          </>
        )}
      </td>
      {COLUMNS.map((c) => (
        <td key={c.id} className="num" onClick={(e) => e.stopPropagation()}>
          <MetricCell item={item} metricId={c.id} label={c.label} />
        </td>
      ))}
      <td>{item.latest_period ? periodLabel(item.latest_period) : <span className="muted">—</span>}</td>
      <td className="num">{item.document_count}</td>
      <td onClick={(e) => e.stopPropagation()}>
        {item.latest_report ? (
          <button
            type="button"
            className="link"
            onClick={() => openReport(item.latest_report?.id ?? null, item.ticker)}
            title={item.latest_report.title}
          >
            {formatDate(item.latest_report.created_at.slice(0, 10))}
            {item.latest_report.grounding_passed ? " ✓" : " ⚠"}
          </button>
        ) : (
          <span className="muted">—</span>
        )}
      </td>
      <td className="actions" onClick={(e) => e.stopPropagation()}>
        <button
          type="button"
          className="button button--small button--ghost"
          onClick={onRemove}
          disabled={removing}
          title={`Bỏ ${item.ticker} khỏi watchlist`}
        >
          Bỏ
        </button>
      </td>
    </tr>
  );
}

export function WatchlistView() {
  const ready = useBackendReady();
  const client = useQueryClient();
  const watchlist = useWatchlist();
  const market = useMarketStatus();
  // no DNSE key and no team server sharing market data: nothing to refresh from
  const marketOff = market.data !== undefined && !market.data.configured && !market.data.team;
  const [ticker, setTicker] = useState("");

  const add = useMutation({
    mutationFn: (t: string) => api.addToWatchlist(t),
    onSuccess: () => {
      setTicker("");
      void client.invalidateQueries({ queryKey: keys.watchlist });
    },
  });
  const remove = useMutation({
    mutationFn: (t: string) => api.removeFromWatchlist(t),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.watchlist }),
  });
  const refresh = useMutation({
    mutationFn: () => api.watchlist(true),
    onSuccess: (data) => client.setQueryData(keys.watchlist, data),
  });

  const normalized = ticker.trim().toUpperCase();
  const valid = TICKER_RE.test(normalized);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (valid && !add.isPending) add.mutate(normalized);
  }

  const items = watchlist.data ?? [];
  return (
    <section className="panel">
      <header className="panel__header panel__header--spread">
        <form className="inline-form" onSubmit={submit}>
          <label className="field field--ticker">
            <span>Thêm mã</span>
            <input
              value={ticker}
              onChange={(e) => setTicker(e.target.value)}
              placeholder="VD: HPG"
              maxLength={10}
              disabled={!ready}
              aria-invalid={ticker !== "" && !valid}
            />
          </label>
          <button type="submit" className="button button--primary" disabled={!ready || !valid || add.isPending}>
            {add.isPending ? "Đang thêm…" : "Thêm"}
          </button>
        </form>
        <button
          type="button"
          className="button"
          onClick={() => refresh.mutate()}
          disabled={!ready || refresh.isPending || items.length === 0 || marketOff}
          title={marketOff ? "Cần API key DNSE" : "Lấy hồ sơ và giá đóng cửa mới nhất"}
        >
          {refresh.isPending ? "Đang cập nhật…" : "Cập nhật giá"}
        </button>
      </header>

      {market.data && !market.data.configured && market.data.team && (
        <Notice>{market.data.message}</Notice>
      )}
      {marketOff && (
        <Notice tone="warn">
          Chưa có API key DNSE nên chưa lấy được giá và hồ sơ doanh nghiệp. Chỉ số định giá (P/E, P/B) sẽ là
          “Chưa có dữ liệu”. Nhập key ở mục <strong>Cài đặt</strong>.
        </Notice>
      )}
      <ErrorAlert error={add.error} title="Không thêm được mã" />
      <ErrorAlert error={remove.error} title="Không bỏ được mã" />
      <ErrorAlert error={refresh.error} title="Không cập nhật được dữ liệu thị trường" />
      <ErrorAlert error={watchlist.error} title="Không tải được watchlist" />

      {!ready || watchlist.isPending ? (
        <Loading />
      ) : items.length === 0 ? (
        <div className="card empty-state">
          <h2>Watchlist trống</h2>
          <p>Thêm mã cổ phiếu bạn theo dõi (VD: HPG, FPT, VCB). Sau đó nạp BCTC ở mục Tài liệu để có chỉ số.</p>
        </div>
      ) : (
        <div className="table-wrap card card--flush">
          <table className="table">
            <thead>
              <tr>
                <th>Mã</th>
                <th>Doanh nghiệp</th>
                <th className="num">Giá đóng cửa</th>
                <th className="num">+/-</th>
                {COLUMNS.map((c) => (
                  <th key={c.id} className="num">
                    {c.label}
                  </th>
                ))}
                <th>Kỳ BCTC mới nhất</th>
                <th className="num">Tài liệu</th>
                <th>Báo cáo AI</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <Row
                  key={item.ticker}
                  item={item}
                  onRemove={() => remove.mutate(item.ticker)}
                  removing={remove.isPending && remove.variables === item.ticker}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {items.length > 0 && (
        <Empty>
          Bấm vào một dòng để mở trang doanh nghiệp. Bấm vào con số để xem nguồn. Giá là giá đóng cửa cuối ngày.
        </Empty>
      )}
    </section>
  );
}
