import { useState } from "react";

import { AgentDemoPanel } from "./features/agent-demo/AgentDemoPanel";
import { SidecarBadge } from "./features/system/SidecarBadge";

type Section = "watchlist" | "documents" | "agent" | "dashboard";

const SECTIONS: { id: Section; label: string; phase?: string; note?: string }[] = [
  {
    id: "watchlist",
    label: "Watchlist",
    phase: "Giai đoạn 2–4",
    note: "Danh sách mã theo dõi, giá đóng cửa và định giá từ nguồn dữ liệu thị trường.",
  },
  {
    id: "documents",
    label: "Tài liệu",
    phase: "Giai đoạn 2",
    note: "Nạp và bóc tách BCTC (PDF/Excel), kiểm tra chất lượng trang, chỉ mục tìm kiếm.",
  },
  { id: "agent", label: "Agent" },
  {
    id: "dashboard",
    label: "Dashboard",
    phase: "Giai đoạn 4",
    note: "Chỉ số tài chính theo kỳ, biểu đồ và báo cáo phân tích có trích dẫn nguồn.",
  },
];

export default function App() {
  const [section, setSection] = useState<Section>("agent");
  const current = SECTIONS.find((s) => s.id === section) ?? SECTIONS[2];

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          spinx<span>stock</span>
        </div>
        <nav>
          {SECTIONS.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`nav-item${s.id === section ? " nav-item--active" : ""}`}
              onClick={() => setSection(s.id)}
              aria-current={s.id === section ? "page" : undefined}
            >
              {s.label}
            </button>
          ))}
        </nav>
        <p className="sidebar__note">Phân tích cơ bản cổ phiếu HOSE · HNX · UPCOM</p>
      </aside>

      <div className="main">
        <header className="topbar">
          <h1>{current.label}</h1>
          <SidecarBadge />
        </header>
        <main className="content">
          {section === "agent" ? (
            <AgentDemoPanel />
          ) : (
            <section className="panel placeholder">
              <h2>{current.label}</h2>
              <p>{current.note}</p>
              <p className="hint">Sẽ làm ở {current.phase}.</p>
            </section>
          )}
        </main>
        <footer className="footer">
          Thông tin chỉ phục vụ tham khảo, không phải khuyến nghị đầu tư.
        </footer>
      </div>
    </div>
  );
}
