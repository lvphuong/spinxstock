import { useReducer, useRef, useState, type FormEvent } from "react";

import { cancelRun, startRun, type UiStreamMessage } from "../../ipc/commands";
import { toErrorBody } from "../../ipc/errors";
import { isBackendUsable, useSidecarStore } from "../system/sidecarStore";
import { EVENT_LABEL, describeEvent, formatDuration, formatSource, formatTime } from "./format";
import { initialRunView, isTerminal, runReducer, type RunPhase } from "./runReducer";

const PHASE_LABEL: Record<RunPhase, string> = {
  idle: "Chưa chạy",
  starting: "Đang gửi yêu cầu…",
  running: "Đang chạy",
  completed: "Hoàn tất",
  failed: "Thất bại",
  cancelled: "Đã huỷ",
};

export function AgentDemoPanel() {
  const status = useSidecarStore((s) => s.status);
  const [run, dispatch] = useReducer(runReducer, initialRunView);
  const [ticker, setTicker] = useState("FPT");
  const [question, setQuestion] = useState("Chạy thử đường ống IPC giữa giao diện, Rust và Python.");
  const [cancelling, setCancelling] = useState(false);
  // Messages from an older run's channel must not leak into the current view.
  const generation = useRef(0);

  const busy = run.phase === "starting" || run.phase === "running";
  const canStart = isBackendUsable(status) && !busy && question.trim().length > 0;

  async function handleStart(event: FormEvent) {
    event.preventDefault();
    if (!canStart) return;
    const current = ++generation.current;
    dispatch({ type: "start" });
    const onMessage = (message: UiStreamMessage) => {
      if (generation.current === current) dispatch({ type: "message", message });
    };
    try {
      const taskId = await startRun(
        {
          kind: "demo",
          question: question.trim(),
          ticker: ticker.trim().toUpperCase() || null,
        },
        onMessage,
      );
      if (generation.current === current) dispatch({ type: "accepted", taskId });
    } catch (error) {
      if (generation.current === current) dispatch({ type: "rejected", error: toErrorBody(error) });
    }
  }

  async function handleCancel() {
    if (!run.taskId) return;
    setCancelling(true);
    try {
      await cancelRun(run.taskId); // the stream delivers run.cancelled
    } catch (error) {
      const body = toErrorBody(error);
      if (body.code !== "TASK_FINISHED") dispatch({ type: "rejected", error: body });
    } finally {
      setCancelling(false);
    }
  }

  return (
    <section className="panel">
      <header className="panel__header">
        <h2>Agent · chạy thử IPC</h2>
        <span className="demo-tag">DEMO — dữ liệu giả, không phải dữ liệu thật</span>
      </header>

      <form className="run-form" onSubmit={(e) => void handleStart(e)}>
        <label className="field field--ticker">
          <span>Mã CK</span>
          <input
            value={ticker}
            onChange={(e) => setTicker(e.target.value)}
            maxLength={10}
            placeholder="FPT"
            disabled={busy}
          />
        </label>
        <label className="field field--grow">
          <span>Câu hỏi</span>
          <input value={question} onChange={(e) => setQuestion(e.target.value)} disabled={busy} />
        </label>
        <div className="run-form__actions">
          <button type="submit" className="button button--primary" disabled={!canStart}>
            Chạy demo
          </button>
          <button
            type="button"
            className="button"
            onClick={() => void handleCancel()}
            disabled={!busy || !run.taskId || cancelling}
          >
            Huỷ
          </button>
        </div>
      </form>
      {!isBackendUsable(status) && (
        <p className="hint">Backend chưa sẵn sàng — chờ badge chuyển sang “Sẵn sàng”.</p>
      )}

      <div className={`run-status run-status--${run.phase}`}>
        <strong>{PHASE_LABEL[run.phase]}</strong>
        {run.taskId && <code>{run.taskId}</code>}
        {run.lastSeq > 0 && <span>seq {run.lastSeq}</span>}
        {run.deltaCount > 0 && <span>{run.deltaCount} đoạn stream</span>}
        {run.usage && (
          <span>
            token vào {run.usage.input_tokens} · ra {run.usage.output_tokens}
          </span>
        )}
      </div>
      {run.error && (
        <div className="alert" role="alert">
          <strong>{run.error.code}</strong> {run.error.message}
          {run.error.detail && <div className="alert__detail">{run.error.detail}</div>}
        </div>
      )}
      {run.phase === "cancelled" && run.cancelReason && (
        <p className="hint">Lý do huỷ: {run.cancelReason}</p>
      )}

      <div className="run-grid">
        <div className="card">
          <h3>Diễn biến</h3>
          {run.timeline.length === 0 ? (
            <p className="empty">Chưa có sự kiện.</p>
          ) : (
            <ol className="timeline">
              {run.timeline.map((event) => (
                <li key={event.seq} className={`timeline__item timeline__item--${event.payload.type.replace(".", "-")}`}>
                  <span className="timeline__seq">#{event.seq}</span>
                  <span className="timeline__time">{formatTime(event.ts)}</span>
                  <span className="timeline__type">{EVENT_LABEL[event.payload.type]}</span>
                  <span className="timeline__text">{describeEvent(event)}</span>
                </li>
              ))}
            </ol>
          )}
        </div>

        <div className="card">
          <h3>Tool</h3>
          {run.tools.length === 0 ? (
            <p className="empty">Chưa gọi tool nào.</p>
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
                  <pre className="tool__args">{JSON.stringify(call.arguments, null, 2)}</pre>
                  {result && <p className="tool__summary">{result.error?.message ?? result.summary}</p>}
                  {result && result.sources.length > 0 && (
                    <ul className="sources">
                      {result.sources.map((source, i) => (
                        <li key={i}>Nguồn: {formatSource(source)}</li>
                      ))}
                    </ul>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      <div className="card">
        <h3>Trả lời</h3>
        {run.answer ? (
          <div className={`answer${isTerminal(run.phase) ? "" : " answer--streaming"}`}>{run.answer}</div>
        ) : (
          <p className="empty">Chưa có dữ liệu.</p>
        )}
      </div>
    </section>
  );
}
