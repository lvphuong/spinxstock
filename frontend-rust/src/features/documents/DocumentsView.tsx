import { useMutation, useQueryClient } from "@tanstack/react-query";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { useEffect, useMemo, useState, type FormEvent } from "react";

import { Cited, Empty, ErrorAlert, Loading, Notice, StatusTag } from "../../components/common";
import {
  api,
  keys,
  useBackendReady,
  useDocument,
  useDocuments,
  useInvalidateDocumentData,
  useTeamSignedIn,
} from "../../ipc/api";
import { inTauri, pickDocumentFiles } from "../../ipc/commands";
import { IpcError } from "../../ipc/errors";
import type { DocumentListItem } from "../../ipc/generated/contracts";
import { formatBytes, formatDateTime, formatValue, periodLabel } from "../../lib/format";
import { STATEMENT_LABEL } from "../../lib/statements";
import { TICKER_RE } from "../watchlist/WatchlistView";
import { STAGE_LABEL, useJobs, type JobView } from "./jobs";
import { AUDIT_LABEL, DOC_TYPE_LABEL, INGEST_LABEL, REGIME_LABEL, SCOPE_LABEL } from "./labels";

const SUPPORTED = /\.(pdf|xlsx|xlsm)$/i;

function JobRow({ job }: { job: JobView }) {
  const { cancel, dismiss } = useJobs();
  const percent = job.total ? Math.min(100, Math.round((job.current / job.total) * 100)) : null;
  return (
    <li className={`job job--${job.phase}`}>
      <div className="job__head">
        <strong className="truncate" title={job.label}>
          {job.kind === "index" ? "Tạo lại chỉ mục: " : ""}
          {job.label}
        </strong>
        <span className="job__state">
          {job.phase === "running"
            ? `${STAGE_LABEL[job.stage ?? ""] ?? "Đang xử lý"}${job.total ? ` ${job.current}/${job.total}` : ""}`
            : job.phase === "completed"
              ? "Xong"
              : job.phase === "failed"
                ? "Lỗi"
                : "Đã huỷ"}
        </span>
        {job.phase === "running" ? (
          <button type="button" className="button button--small" onClick={() => void cancel(job.taskId)}>
            Huỷ
          </button>
        ) : (
          <button type="button" className="button button--small button--ghost" onClick={() => dismiss(job.taskId)}>
            Ẩn
          </button>
        )}
      </div>
      {job.phase === "running" && (
        <div className="progress" role="progressbar" aria-valuenow={percent ?? undefined} aria-valuemin={0} aria-valuemax={100}>
          <div className={`progress__bar${percent === null ? " progress__bar--indeterminate" : ""}`} style={percent === null ? undefined : { width: `${percent}%` }} />
        </div>
      )}
      {job.message && job.phase === "running" && <div className="job__message">{job.message}</div>}
      {job.result && <div className="job__message">{job.result}</div>}
      {job.error && (
        <div className="job__error">
          {job.error.message}
          {job.error.detail ? ` — ${job.error.detail}` : ""}
        </div>
      )}
    </li>
  );
}

function IngestPanel() {
  const ready = useBackendReady();
  const { ingest, jobs, startError, clearFinished } = useJobs();
  const [ticker, setTicker] = useState("");
  const [fullScan, setFullScan] = useState(false);
  const [path, setPath] = useState("");
  const [dragging, setDragging] = useState(false);
  const normalized = ticker.trim().toUpperCase();
  const tickerOk = normalized === "" || TICKER_RE.test(normalized);

  async function send(paths: string[]) {
    const files = paths.filter((p) => SUPPORTED.test(p));
    if (files.length === 0 || !tickerOk) return;
    await ingest(files, normalized || null, fullScan);
  }

  useEffect(() => {
    if (!inTauri) return;
    let unlisten: (() => void) | null = null;
    let disposed = false;
    void getCurrentWebview()
      .onDragDropEvent((event) => {
        const payload = event.payload;
        if (payload.type === "enter" || payload.type === "over") setDragging(true);
        else if (payload.type === "leave") setDragging(false);
        else if (payload.type === "drop") {
          setDragging(false);
          void send(payload.paths);
        }
      })
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      });
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [normalized, fullScan, tickerOk]);

  async function pick() {
    const paths = await pickDocumentFiles().catch(() => []);
    await send(paths);
  }

  function submitPath(e: FormEvent) {
    e.preventDefault();
    void send([path.trim()]).then(() => setPath(""));
  }

  return (
    <div className={`card dropzone${dragging ? " dropzone--active" : ""}`}>
      <div className="dropzone__row">
        <label className="field field--ticker">
          <span>Mã CK</span>
          <input
            value={ticker}
            onChange={(e) => setTicker(e.target.value)}
            placeholder="Tự đoán"
            maxLength={10}
            aria-invalid={!tickerOk}
          />
        </label>
        <label className="check">
          <input type="checkbox" checked={fullScan} onChange={(e) => setFullScan(e.target.checked)} />
          Đọc toàn bộ tài liệu (chậm hơn)
        </label>
        {inTauri ? (
          <button type="button" className="button button--primary" onClick={() => void pick()} disabled={!ready || !tickerOk}>
            Chọn file PDF/Excel…
          </button>
        ) : (
          <form className="inline-form field--grow" onSubmit={submitPath}>
            <label className="field field--grow">
              <span>Đường dẫn tuyệt đối (chế độ trình duyệt)</span>
              <input value={path} onChange={(e) => setPath(e.target.value)} placeholder={"D:\\BCTC\\HPG_2025.pdf"} />
            </label>
            <button type="submit" className="button button--primary" disabled={!ready || !SUPPORTED.test(path.trim())}>
              Nạp
            </button>
          </form>
        )}
      </div>
      <p className="hint">
        {inTauri ? "Hoặc kéo thả file vào cửa sổ. " : ""}
        BCTC scan cần OCR nên có thể mất vài phút; bạn có thể chuyển màn hình trong lúc chờ.
      </p>
      {startError && <ErrorAlert error={new IpcError(startError)} title="Không nạp được" />}
      {jobs.length > 0 && (
        <>
          <ul className="jobs">
            {jobs.map((job) => (
              <JobRow key={job.taskId} job={job} />
            ))}
          </ul>
          {jobs.some((j) => j.phase !== "running") && (
            <button type="button" className="link" onClick={clearFinished}>
              Ẩn các tác vụ đã xong
            </button>
          )}
        </>
      )}
    </div>
  );
}

function IndexCell({ item }: { item: DocumentListItem }) {
  const { chunks, vectors, embedding_model } = item.index;
  if (chunks === 0) return <span className="warn-text">Chưa có</span>;
  if (!embedding_model) return <span title="Chưa cấu hình embedding: tìm theo từ khoá">{chunks} đoạn · từ khoá</span>;
  return (
    <span title={embedding_model} className={vectors < chunks ? "warn-text" : undefined}>
      {chunks} đoạn · {vectors === chunks ? "đủ vector" : `${vectors}/${chunks} vector`}
    </span>
  );
}

/** Team documents arrive without their original file; it is downloaded on request. */
function useFetchOriginal() {
  const client = useQueryClient();
  const invalidate = useInvalidateDocumentData();
  return useMutation({
    mutationFn: (id: string) => api.fetchOriginal(id),
    onSuccess: (detail) => {
      client.setQueryData(keys.document(detail.meta.id), detail);
      invalidate();
    },
  });
}

function SourceCell({ item, signedIn }: { item: DocumentListItem; signedIn: boolean }) {
  const fetch = useFetchOriginal();
  if (item.origin === "local") return <span className="muted">Máy này</span>;
  return (
    <div>
      <span className="source-team" title="Chép về từ máy chủ nhóm">
        Nhóm{item.contributed_by ? ` · ${item.contributed_by}` : ""}
      </span>
      {!item.has_original && (
        <div className="row-note">
          chưa tải bản gốc{" "}
          {signedIn && (
            <button
              type="button"
              className="link"
              disabled={fetch.isPending}
              onClick={() => fetch.mutate(item.meta.id)}
              title="Tải file gốc từ máy chủ nhóm (cần để xem trang trích dẫn)"
            >
              {fetch.isPending ? "đang tải…" : "tải về"}
            </button>
          )}
        </div>
      )}
      {fetch.error && (
        <div className="row-note warn-text" title={fetch.error instanceof IpcError ? (fetch.error.body.detail ?? "") : ""}>
          {fetch.error instanceof IpcError ? fetch.error.body.message : String(fetch.error)}
        </div>
      )}
    </div>
  );
}

function DocumentDetailPanel({ id, onClose }: { id: string; onClose: () => void }) {
  const detail = useDocument(id);
  if (detail.isPending) return <Loading />;
  if (detail.error) return <ErrorAlert error={detail.error} title="Không tải được tài liệu" />;
  const { meta, warnings, facts, index, origin, contributed_by, has_original } = detail.data;
  const statements = [...new Set(facts.map((f) => f.statement_type))];
  return (
    <div className="card detail">
      <header className="detail__head">
        <div>
          <h2 className="truncate">{meta.file_name}</h2>
          <div className="muted">
            {meta.ticker ?? "?"} · {meta.period ? periodLabel(meta.period) : "kỳ ?"} · {DOC_TYPE_LABEL[meta.doc_type]} ·{" "}
            {meta.scope ? SCOPE_LABEL[meta.scope] : "phạm vi ?"} · {AUDIT_LABEL[meta.audit_status]} ·{" "}
            {REGIME_LABEL[meta.regime]}
          </div>
        </div>
        <button type="button" className="button button--small" onClick={onClose}>
          Đóng
        </button>
      </header>
      <dl className="facts-grid">
        <dt>Trang</dt>
        <dd>
          {meta.page_count ?? "?"} (chữ: {meta.page_quality.text_ok}, font cũ: {meta.page_quality.font_legacy}, scan:{" "}
          {meta.page_quality.scanned}, trống: {meta.page_quality.empty})
        </dd>
        <dt>Kích thước</dt>
        <dd>{formatBytes(meta.size_bytes)}</dd>
        <dt>Chỉ mục tìm kiếm</dt>
        <dd>
          {index.chunks} đoạn, {index.vectors} vector {index.embedding_model ? `(${index.embedding_model})` : "(chỉ từ khoá)"}
        </dd>
        {origin === "team" && (
          <>
            <dt>Nguồn</dt>
            <dd>
              Máy chủ nhóm{contributed_by ? `, do ${contributed_by} tải lên` : ""} ·{" "}
              {has_original ? "đã có file gốc" : "chưa tải file gốc"}
            </dd>
          </>
        )}
        <dt>Mã tài liệu</dt>
        <dd>
          <code>{meta.id.slice(0, 16)}…</code>
        </dd>
      </dl>
      {meta.error && <ErrorAlert error={new IpcError(meta.error)} title="Lỗi khi bóc tách" />}
      {warnings.length > 0 && (
        <Notice tone="warn">
          <strong>Cảnh báo khi bóc tách</strong>
          <ul>
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </Notice>
      )}
      {facts.length === 0 ? (
        <Empty>Không có số liệu nào được bóc tách từ tài liệu này.</Empty>
      ) : (
        statements.map((type) => (
          <details key={type} className="detail__group" open={type === "income_statement"}>
            <summary>
              {STATEMENT_LABEL[type]} ({facts.filter((f) => f.statement_type === type).length} số liệu)
            </summary>
            <div className="table-wrap">
              <table className="table table--compact">
                <thead>
                  <tr>
                    <th>Mã số</th>
                    <th>Chỉ tiêu</th>
                    <th>Kỳ</th>
                    <th className="num">Giá trị</th>
                    <th>Trạng thái</th>
                  </tr>
                </thead>
                <tbody>
                  {facts
                    .filter((f) => f.statement_type === type)
                    .map((fact) => (
                      <tr key={fact.id}>
                        <td className="muted">{fact.line_item.source_code ?? ""}</td>
                        <td>{fact.line_item.label_vi}</td>
                        <td>{periodLabel(fact.period)}</td>
                        <td className="num">
                          <Cited
                            text={formatValue(fact.value, fact.unit)}
                            sources={fact.sources}
                            label={`${fact.line_item.label_vi} · ${periodLabel(fact.period)}`}
                            notes={fact.validation_notes}
                          />
                        </td>
                        <td>
                          <StatusTag status={fact.status} />
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          </details>
        ))
      )}
    </div>
  );
}

export function DocumentsTable({ ticker }: { ticker?: string }) {
  const ready = useBackendReady();
  const documents = useDocuments(ticker);
  const signedIn = useTeamSignedIn();
  const rebuildIndex = useJobs((s) => s.rebuildIndex);
  const invalidate = useInvalidateDocumentData();
  const [selected, setSelected] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteDocument(id),
    onSuccess: (_, id) => {
      if (selected === id) setSelected(null);
      setConfirm(null);
      invalidate();
    },
  });

  const items = documents.data ?? [];
  const tickers = useMemo(() => [...new Set(items.map((i) => i.meta.ticker).filter(Boolean))].sort(), [items]);
  const shown = filter ? items.filter((i) => i.meta.ticker === filter) : items;
  // standalone use looks as before: the column appears with a team session or team documents
  const showSource = signedIn || items.some((i) => i.origin === "team");

  if (!ready || documents.isPending) return <Loading />;
  return (
    <div className="stack">
      <ErrorAlert error={documents.error} title="Không tải được danh sách tài liệu" />
      <ErrorAlert error={remove.error} title="Không xoá được tài liệu" />
      {!ticker && tickers.length > 1 && (
        <label className="field field--inline">
          <span>Lọc theo mã</span>
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">Tất cả</option>
            {tickers.map((t) => (
              <option key={t} value={t ?? ""}>
                {t}
              </option>
            ))}
          </select>
        </label>
      )}
      {shown.length === 0 ? (
        <Empty>Chưa có tài liệu nào{ticker ? ` cho ${ticker}` : ""}.</Empty>
      ) : (
        <div className="table-wrap card card--flush">
          <table className="table">
            <thead>
              <tr>
                <th>Tài liệu</th>
                {showSource && <th>Nguồn</th>}
                <th>Mã</th>
                <th>Kỳ</th>
                <th>Loại</th>
                <th>Kiểm toán</th>
                <th className="num">Số liệu</th>
                <th>Chỉ mục</th>
                <th>Trạng thái</th>
                <th>Nạp lúc</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {shown.map((item) => {
                const m = item.meta;
                return (
                  <tr key={m.id} className={selected === m.id ? "row-selected" : undefined}>
                    <td className="name-cell">
                      <button type="button" className="link truncate" onClick={() => setSelected(selected === m.id ? null : m.id)} title={m.file_name}>
                        {m.file_name}
                      </button>
                      <div className="row-note">
                        {m.page_count ?? "?"} trang
                        {m.page_quality.scanned > 0 ? ` · ${m.page_quality.scanned} trang scan` : ""}
                        {m.scope ? ` · ${SCOPE_LABEL[m.scope]}` : ""}
                      </div>
                    </td>
                    {showSource && (
                      <td>
                        <SourceCell item={item} signedIn={signedIn} />
                      </td>
                    )}
                    <td>{m.ticker ?? <span className="muted">?</span>}</td>
                    <td>{m.period ? periodLabel(m.period) : <span className="muted">?</span>}</td>
                    <td>{DOC_TYPE_LABEL[m.doc_type]}</td>
                    <td>{AUDIT_LABEL[m.audit_status]}</td>
                    <td className="num">{item.fact_count}</td>
                    <td>
                      <IndexCell item={item} />
                    </td>
                    <td>
                      <span className={`ingest ingest--${m.ingest_status}`}>{INGEST_LABEL[m.ingest_status]}</span>
                    </td>
                    <td className="nowrap">{formatDateTime(m.uploaded_at)}</td>
                    <td className="actions">
                      <button
                        type="button"
                        className="button button--small"
                        onClick={() => void rebuildIndex(m)}
                        title="Đọc lại toàn văn để tìm kiếm (sau khi đổi model embedding hoặc khi chỉ mục lỗi)"
                      >
                        Tạo lại chỉ mục
                      </button>
                      {confirm === m.id ? (
                        <>
                          <button type="button" className="button button--small button--danger" onClick={() => remove.mutate(m.id)} disabled={remove.isPending}>
                            Xoá hẳn
                          </button>
                          <button type="button" className="button button--small button--ghost" onClick={() => setConfirm(null)}>
                            Thôi
                          </button>
                        </>
                      ) : (
                        <button type="button" className="button button--small button--ghost" onClick={() => setConfirm(m.id)}>
                          Xoá
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {selected && <DocumentDetailPanel id={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}

export function DocumentsView() {
  return (
    <section className="panel">
      <IngestPanel />
      <DocumentsTable />
    </section>
  );
}
