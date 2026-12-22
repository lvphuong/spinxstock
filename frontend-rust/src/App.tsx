import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { CitationDrawer } from "./components/CitationDrawer";
import { AnalysisView } from "./features/analysis/AnalysisView";
import { useAnalysisRun } from "./features/analysis/runStore";
import { CompanyView } from "./features/company/CompanyView";
import { DocumentsView } from "./features/documents/DocumentsView";
import { useJobs } from "./features/documents/jobs";
import { PortfolioScreen } from "./features/portfolio/PortfolioScreen";
import { SettingsView } from "./features/settings/SettingsView";
import { isBackendUsable, useSidecarStore } from "./features/system/sidecarStore";
import { SidecarBadge } from "./features/system/SidecarBadge";
import { TeamBadge } from "./features/team/TeamBadge";
import { WatchlistView } from "./features/watchlist/WatchlistView";
import { inTauri } from "./ipc/commands";
import { useCitation, useNav, type Screen } from "./state/nav";

const SCREENS: { id: Screen; label: string }[] = [
  { id: "watchlist", label: "Watchlist" },
  { id: "portfolio", label: "Danh mục" },
  { id: "company", label: "Doanh nghiệp" },
  { id: "documents", label: "Tài liệu" },
  { id: "analysis", label: "Phân tích AI" },
  { id: "settings", label: "Cài đặt" },
];

/** Refetch everything when a (re)started backend becomes usable: its data may have changed. */
function useRefetchOnBackendStart() {
  const client = useQueryClient();
  const status = useSidecarStore((s) => s.status);
  const lastPid = useRef<string | null>(null);
  useEffect(() => {
    if (!isBackendUsable(status)) return;
    const id = `${status?.pid ?? ""}:${status?.port ?? ""}:${status?.restarts ?? 0}`;
    if (lastPid.current !== null && lastPid.current !== id) void client.invalidateQueries();
    lastPid.current = id;
  }, [status, client]);
}

export default function App() {
  const { screen, ticker, go } = useNav();
  const runningJobs = useJobs((s) => s.jobs.filter((j) => j.phase === "running").length);
  const analysisPhase = useAnalysisRun((s) => s.run.phase);
  const drawerOpen = useCitation((s) => s.current !== null);
  useRefetchOnBackendStart();

  const title =
    screen === "company" && ticker ? `Doanh nghiệp · ${ticker}` : (SCREENS.find((s) => s.id === screen)?.label ?? "");

  return (
    <div className={`app${drawerOpen ? " app--drawer" : ""}`}>
      <aside className="sidebar">
        <div className="brand">
          spinx<span>stock</span>
        </div>
        <nav>
          {SCREENS.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`nav-item${s.id === screen ? " nav-item--active" : ""}`}
              onClick={() => go(s.id)}
              aria-current={s.id === screen ? "page" : undefined}
            >
              <span>{s.label}</span>
              {s.id === "company" && ticker && <span className="nav-item__meta">{ticker}</span>}
              {s.id === "documents" && runningJobs > 0 && (
                <span className="nav-item__badge" title="Tài liệu đang xử lý">
                  {runningJobs}
                </span>
              )}
              {s.id === "analysis" && (analysisPhase === "running" || analysisPhase === "starting") && (
                <span className="nav-item__badge nav-item__badge--pulse" title="Đang phân tích">
                  ●
                </span>
              )}
            </button>
          ))}
        </nav>
        <p className="sidebar__note">
          Phân tích cơ bản cổ phiếu HOSE · HNX · UPCOM. Giá cuối ngày.
          {!inTauri && <span className="dev-tag">Chế độ trình duyệt (dev)</span>}
        </p>
      </aside>

      <div className="main">
        <header className="topbar">
          <h1>{title}</h1>
          <div className="topbar__status">
            <TeamBadge />
            <SidecarBadge />
          </div>
        </header>
        <main className="content">
          {screen === "watchlist" && <WatchlistView />}
          {screen === "portfolio" && <PortfolioScreen />}
          {screen === "company" && <CompanyView />}
          {screen === "documents" && <DocumentsView />}
          {screen === "analysis" && <AnalysisView />}
          {screen === "settings" && <SettingsView />}
        </main>
        <footer className="footer">Thông tin chỉ phục vụ tham khảo, không phải khuyến nghị đầu tư.</footer>
      </div>
      <CitationDrawer />
    </div>
  );
}
