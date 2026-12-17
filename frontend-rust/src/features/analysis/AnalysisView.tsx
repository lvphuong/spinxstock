// Ask the agent for a cited fundamental analysis, follow it live, and browse saved reports.
import { useEffect, useState, type FormEvent } from "react";

import { Empty, ErrorAlert, Loading, Notice } from "../../components/common";
import { useBackendReady, useReports, useSettings, useWatchlist } from "../../ipc/api";
import { IpcError } from "../../ipc/errors";
import { formatDateTime } from "../../lib/format";
import { useNav } from "../../state/nav";
import { formatDuration } from "../runs/format";
import { isTerminal, type RunPhase, type RunView } from "../runs/runReducer";
import { TICKER_RE } from "../watchlist/WatchlistView";
import { ReportMarkdown } from "./ReportMarkdown";
import { ReportView } from "./ReportView";
import { useAnalysisRun } from "./runStore";

const PRESETS = [
  { label: "Sức khoẻ tài chính", question: "Đánh giá tổng quan sức khoẻ tài chính: tăng trưởng, biên lợi nhuận, nợ vay và dòng tiền." },
  { label: "4 quý gần nhất", question: "Phân tích kết quả kinh doanh 4 quý gần nhất so với cùng kỳ." },
  { label: "Nợ vay và dòng tiền", question: "Rủi ro nợ vay, thanh khoản và chất lượng dòng tiền hoạt động." },
  { label: "Định giá", question: "Định giá hiện tại (P/E, P/B) so với khả năng sinh lời (ROE, ROA)." },
];

const PHASE_LABEL: Record<RunPhase, string> = {
  idle: "Chưa chạy",
  starting: "Đang gửi yêu cầu…",
  running: "Đang phân tích",
  completed: "Hoàn tất",
  failed: "Thất bại",
  cancelled: "Đã huỷ",
};

const STEP_LABEL: Record<string, string> = {
  planning: "Lập kế hoạch",
  tool: "Tra cứu dữ liệu",
  validation: "Kiểm tra số liệu",
};

const EMPTY_CITATIONS = new Map();

function LiveRun({ run }: { run: RunView }) {
  const busy = !isTerminal(run.phase) && run.phase !== "idle";
  return (
    <div className="stack">
      <div className={`run-status run-status--${run.phase}`}>
        <strong>{PHASE_LABEL[run.phase]}</strong>
        {run.meta?.model && <code>{run.meta.model}</code>}
        {run.usage && (
          <span>
            token vào {run.usage.input_tokens.toLocaleString("vi-VN")} · ra {run.usage.output_tokens.toLocaleString("vi-VN")}
            {run.usage.cache_read_input_tokens > 0 && ` · cache ${run.usage.cache_read_input_tokens.toLocaleString("vi-VN")}`}
          </span>
        )}
      </div>
      {run.error && <ErrorAlert error={new IpcError(run.error)} />}
      {run.phase === "cancelled" && run.cancelReason && <p className="hint">Lý do huỷ: {run.cancelReason}</p>}
      <div className="run-grid">
        <div className="card">
          <h3>Các bước</h3>
          {run.steps.length === 0 ? (
            <Empty>{busy ? "Đang chờ model…" : "Chưa có bước nào."}</Empty>
          ) : (
            <ol className="steps">
              {run.steps.map((step) => (
                <li key={step.stepId} className={`step step--${step.outcome ?? "running"}`}>
                  <div className="step__head">
                    <span className="step__dot" aria-hidden="true" />
                    <span>{STEP_LABEL[step.kind] ?? step.kind}</span>
                    <span className="muted truncate">{step.title}</span>
                    <span className="step__time">
                      {step.outcome === null ? "…" : `${step.outcome === "ok" ? "" : "Lỗi · "}${formatDuration(step.durationMs ?? 0)}`}
                    </span>
                  </div>
                  {step.thinking.length > 0 && (
                    <details className="step__thinking">
                      <summary>Tóm tắt suy luận ({step.thinking.length})</summary>
                      {step.thinking.map((t, i) => (
                        <p key={i}>{t}</p>
                      ))}
                    </details>
                  )}
                </li>
              ))}
            </ol>
          )}
        </div>
        <div className="card">
          <h3>Công cụ đã gọi ({run.tools.length})</h3>
          {run.tools.length === 0 ? (
            <Empty>Chưa gọi công cụ nào.</Empty>
          ) : (
            <ul className="tools">
              {run.tools.map(({ call, result }) => (
                <li key={call.call_id} className="tool">
                  <div className="tool__head">
                    <code>{call.tool_name}</code>
                    {result ? (
                      <span className={`pill pill--${result.outcome}`}>
                        {result.outcome === "ok" ? "OK" : "Lỗi"} · {formatDuration(result.duration_ms)}
                      </span>
                    ) : (
                      <span className="pill">đang chạy…</span>
                    )}
                  </div>
                  <div className="tool__args" title={JSON.stringify(call.arguments, null, 2)}>
                    {Object.entries(call.arguments as Record<string, unknown>)
                      .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
                      .join(" · ") || "—"}
                  </div>
                  {result && <p className="tool__summary">{result.error?.message ?? result.summary}</p>}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      {(run.answer || busy) && (
        <div className="card">
          <h3>Bản nháp đang viết</h3>
          {run.answer ? (
            <div className={busy ? "streaming" : undefined}>
              <ReportMarkdown markdown={run.answer} citations={EMPTY_CITATIONS} context="Bản nháp" />
            </div>
          ) : (
            <Empty>Model chưa bắt đầu viết.</Empty>
          )}
          {busy && <p className="hint">Trích dẫn bấm được sau khi báo cáo được kiểm tra và lưu.</p>}
        </div>
      )}
    </div>
  );
}

function RunForm() {
  const ready = useBackendReady();
  const navTicker = useNav((s) => s.ticker);
  const watchlist = useWatchlist();
  const settings = useSettings();
  const { run, start, cancel, cancelling } = useAnalysisRun();
  const [ticker, setTicker] = useState(navTicker ?? "");
  const [question, setQuestion] = useState(PRESETS[0].question);
  const normalized = ticker.trim().toUpperCase();
  const busy = run.phase === "starting" || run.phase === "running";
  const canStart = ready && !busy && TICKER_RE.test(normalized) && question.trim().length >= 5;
  const llm = settings.data?.settings.llm;

  useEffect(() => {
    if (navTicker && !busy) setTicker(navTicker);
    // only when the selected company changes
  }, [navTicker]);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (canStart) void start({ kind: "analysis", ticker: normalized, question: question.trim() });
  }

  return (
    <form className="card analysis-form" onSubmit={submit}>
      <div className="analysis-form__row">
        <label className="field field--ticker">
          <span>Mã CK</span>
          <input value={ticker} onChange={(e) => setTicker(e.target.value)} list="watchlist-tickers" maxLength={10} disabled={busy} placeholder="HPG" />
          <datalist id="watchlist-tickers">
            {(watchlist.data ?? []).map((w) => (
              <option key={w.ticker} value={w.ticker} />
            ))}
          </datalist>
        </label>
        <label className="field field--grow">
          <span>Câu hỏi</span>
          <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={2} disabled={busy} />
        </label>
      </div>
      <div className="chips">
        {PRESETS.map((p) => (
          <button key={p.label} type="button" className="chip" onClick={() => setQuestion(p.question)} disabled={busy} title={p.question}>
            {p.label}
          </button>
        ))}
      </div>
      <div className="analysis-form__foot">
        <span className="hint">
          {llm
            ? llm.provider === "anthropic"
              ? `Claude ${llm.model} · effort ${llm.effort}. Mỗi lần phân tích gọi API Anthropic nhiều lượt và tính phí theo token.`
              : `Model cục bộ ${llm.local_model} qua Ollama (không tính phí API).`
            : " "}
        </span>
        <div className="run-form__actions">
          {busy && (
            <button type="button" className="button" onClick={() => void cancel()} disabled={!run.taskId || cancelling}>
              Huỷ
            </button>
          )}
          <button type="submit" className="button button--primary" disabled={!canStart}>
            {busy ? "Đang phân tích…" : "Phân tích"}
          </button>
        </div>
      </div>
    </form>
  );
}

function ReportList({ ticker }: { ticker: string | null }) {
  const [all, setAll] = useState(false);
  const reports = useReports(all ? undefined : (ticker ?? undefined));
  const { reportId, openReport } = useNav();
  return (
    <aside className="card report-list">
      <div className="report-list__head">
        <h3>Báo cáo đã lưu</h3>
        {ticker && (
          <button type="button" className="link" onClick={() => setAll(!all)}>
            {all ? `Chỉ ${ticker}` : "Tất cả mã"}
          </button>
        )}
      </div>
      {reports.isPending ? (
        <Loading />
      ) : reports.error ? (
        <ErrorAlert error={reports.error} />
      ) : reports.data.length === 0 ? (
        <Empty>Chưa có báo cáo.</Empty>
      ) : (
        <ul>
          {reports.data.map((r) => (
            <li key={r.id}>
              <button type="button" className={`report-item${r.id === reportId ? " report-item--active" : ""}`} onClick={() => openReport(r.id, r.ticker)}>
                <span className="report-item__title">{r.title}</span>
                <span className="report-item__meta">
                  {formatDateTime(r.created_at)} · {r.grounding_passed ? "✓ đã đối chiếu" : "⚠ có số chưa khớp"} · {r.citation_count} nguồn
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}

export function AnalysisView() {
  const { reportId, ticker } = useNav();
  const run = useAnalysisRun((s) => s.run);
  const showLive = run.phase !== "idle" && (reportId === null || reportId !== run.reportId);
  return (
    <section className="panel panel--wide">
      <div className="analysis-layout">
        <div className="stack">
          <RunForm />
          <Notice>
            Agent chỉ dùng số liệu lấy từ công cụ (BCTC đã bóc tách, chỉ số, giá cuối ngày, toàn văn tài liệu). Mỗi con số
            phải kèm trích dẫn; báo cáo được kiểm tra tự động trước khi lưu. Không phải khuyến nghị đầu tư.
          </Notice>
          {showLive && <LiveRun run={run} />}
          {reportId && <ReportView id={reportId} />}
        </div>
        <ReportList ticker={ticker} />
      </div>
    </section>
  );
}
