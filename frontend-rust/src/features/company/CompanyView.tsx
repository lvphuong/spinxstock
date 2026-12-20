// One company: header with profile, then overview / statements / metrics / documents / reports.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { Empty, ErrorAlert, Loading, Segmented, Tabs } from "../../components/common";
import { api, keys, useMarketStatus, useProfile, useReports, useWatchlist } from "../../ipc/api";
import type { ReportScope } from "../../ipc/generated/contracts";
import { formatDateTime } from "../../lib/format";
import { useNav, type CompanyTab } from "../../state/nav";
import { DocumentsTable } from "../documents/DocumentsView";
import { REGIME_LABEL } from "../documents/labels";
import { useTickerSync } from "../team/useTickerSync";
import { TICKER_RE } from "../watchlist/WatchlistView";
import { MetricsTab } from "./MetricsTab";
import { Overview } from "./Overview";
import { StatementsTab } from "./StatementsTab";

function TickerPicker() {
  const openCompany = useNav((s) => s.openCompany);
  const watchlist = useWatchlist();
  const [value, setValue] = useState("");
  const normalized = value.trim().toUpperCase();
  function submit(e: FormEvent) {
    e.preventDefault();
    if (TICKER_RE.test(normalized)) {
      openCompany(normalized);
      setValue("");
    }
  }
  return (
    <form className="inline-form" onSubmit={submit}>
      <input
        className="input input--ticker"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        list="company-tickers"
        placeholder="Mã khác…"
        maxLength={10}
        aria-label="Mở mã cổ phiếu"
      />
      <datalist id="company-tickers">
        {(watchlist.data ?? []).map((w) => (
          <option key={w.ticker} value={w.ticker}>
            {w.name_vi ?? ""}
          </option>
        ))}
      </datalist>
      <button type="submit" className="button" disabled={!TICKER_RE.test(normalized)}>
        Mở
      </button>
    </form>
  );
}

/** One line under the company name while a team sync runs or after it brought something in. */
function TeamSyncNote({ ticker }: { ticker: string }) {
  const sync = useTickerSync(ticker);
  if (sync.isFetching) return <div className="muted">Đang kiểm tra dữ liệu nhóm…</div>;
  const result = sync.data;
  if (!result) return null;
  const parts = [
    result.imported > 0 && `chép về ${result.imported} tài liệu`,
    result.updated > 0 && `cập nhật số liệu ${result.updated} tài liệu`,
  ].filter(Boolean);
  if (parts.length > 0) return <div className="muted">Dữ liệu nhóm: {parts.join(", ")}.</div>;
  if (result.message && result.state !== "online") return <div className="warn-text">{result.message}</div>;
  return null;
}

function ReportsTab({ ticker }: { ticker: string }) {
  const reports = useReports(ticker);
  const openReport = useNav((s) => s.openReport);
  if (reports.isPending) return <Loading />;
  if (reports.error) return <ErrorAlert error={reports.error} />;
  return (
    <div className="stack">
      <div className="toolbar">
        <button type="button" className="button button--primary" onClick={() => openReport(null, ticker)}>
          Phân tích mới cho {ticker}
        </button>
      </div>
      {reports.data.length === 0 ? (
        <Empty>Chưa có báo cáo phân tích nào cho {ticker}.</Empty>
      ) : (
        <ul className="report-cards">
          {reports.data.map((r) => (
            <li key={r.id}>
              <button type="button" className="report-item" onClick={() => openReport(r.id, ticker)}>
                <span className="report-item__title">{r.title}</span>
                <span className="report-item__meta">
                  {formatDateTime(r.created_at)} · {r.model} · {r.grounding_passed ? "✓ đã đối chiếu" : "⚠ có số chưa khớp"} ·{" "}
                  {r.citation_count} nguồn
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function CompanyView() {
  const { ticker, companyTab, setCompanyTab } = useNav();
  const [scope, setScope] = useState<ReportScope>("consolidated");
  const client = useQueryClient();
  const market = useMarketStatus();
  const watchlist = useWatchlist();
  const marketAvailable = market.data?.configured === true || market.data?.team === true;
  const profile = useProfile(ticker ?? "", Boolean(ticker) && marketAvailable);
  const add = useMutation({
    mutationFn: (t: string) => api.addToWatchlist(t),
    onSuccess: () => void client.invalidateQueries({ queryKey: keys.watchlist }),
  });

  if (!ticker) {
    return (
      <section className="panel">
        <div className="card empty-state">
          <h2>Chọn một mã cổ phiếu</h2>
          <p>Mở từ Watchlist hoặc nhập mã:</p>
          <TickerPicker />
        </div>
      </section>
    );
  }
  const listed = (watchlist.data ?? []).some((w) => w.ticker === ticker);
  const cached = (watchlist.data ?? []).find((w) => w.ticker === ticker);
  const name = profile.data?.name_vi ?? cached?.name_vi ?? null;
  const exchange = profile.data?.exchange ?? cached?.exchange ?? null;
  const tabs: { id: CompanyTab; label: string }[] = [
    { id: "overview", label: "Tổng quan" },
    { id: "statements", label: "Báo cáo tài chính" },
    { id: "metrics", label: "Chỉ số" },
    { id: "documents", label: "Tài liệu" },
    { id: "reports", label: "Báo cáo AI" },
  ];

  return (
    <section className="panel panel--wide">
      <header className="company-head card">
        <div className="company-head__id">
          <div className="company-head__ticker">{ticker}</div>
          <div>
            <div className="company-head__name">{name ?? <span className="muted">Chưa có hồ sơ doanh nghiệp</span>}</div>
            <div className="muted">
              {[exchange, profile.data?.industry, profile.data && REGIME_LABEL[profile.data.regime]].filter(Boolean).join(" · ") ||
                (marketAvailable ? "" : "Hồ sơ cần API key DNSE")}
            </div>
            <TeamSyncNote ticker={ticker} />
          </div>
        </div>
        <div className="company-head__actions">
          <Segmented
            label="Phạm vi BCTC"
            value={scope}
            onChange={setScope}
            options={[
              { id: "consolidated", label: "Hợp nhất" },
              { id: "separate", label: "Riêng lẻ" },
            ]}
          />
          {!listed && (
            <button type="button" className="button" onClick={() => add.mutate(ticker)} disabled={add.isPending}>
              + Watchlist
            </button>
          )}
          <TickerPicker />
        </div>
      </header>
      <ErrorAlert error={add.error} title="Không thêm được vào watchlist" />
      <Tabs tabs={tabs} value={companyTab} onChange={setCompanyTab} />
      {companyTab === "overview" && <Overview ticker={ticker} scope={scope} />}
      {companyTab === "statements" && <StatementsTab ticker={ticker} scope={scope} />}
      {companyTab === "metrics" && <MetricsTab ticker={ticker} scope={scope} />}
      {companyTab === "documents" && <DocumentsTable ticker={ticker} />}
      {companyTab === "reports" && <ReportsTab ticker={ticker} />}
    </section>
  );
}
