// Side drawer that shows where a number comes from, with the original PDF page when there is one.
import { useEffect, useState } from "react";

import { documentPage } from "../ipc/commands";
import type { DocumentSource } from "../ipc/generated/contracts";
import { formatDateTime, periodLabel } from "../lib/format";
import { uniqueSources, type SourceRef } from "../lib/sources";
import { useCitation } from "../state/nav";
import { ErrorAlert, Loading } from "./common";

function PagePreview({ source }: { source: DocumentSource }) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    let objectUrl: string | null = null;
    let cancelled = false;
    setUrl(null);
    setError(null);
    documentPage(source.document_id, source.page)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(e);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [source.document_id, source.page]);

  if (error) return <ErrorAlert error={error} title="Không hiển thị được trang" />;
  if (!url) return <Loading label={`Đang dựng trang ${source.page}…`} />;
  return (
    <img
      className="page-preview"
      src={url}
      alt={`Trang ${source.page} của ${source.file_name}`}
    />
  );
}

function SourceItem({ source, autoPreview }: { source: SourceRef; autoPreview: boolean }) {
  const [preview, setPreview] = useState(autoPreview);
  switch (source.kind) {
    case "document": {
      const isPdf = source.file_name.toLowerCase().endsWith(".pdf");
      return (
        <li className="source source--document">
          <div className="source__kind">Tài liệu</div>
          <div className="source__title">{source.file_name}</div>
          <dl className="source__meta">
            {source.period && (
              <>
                <dt>Kỳ</dt>
                <dd>{periodLabel(source.period)}</dd>
              </>
            )}
            <dt>Trang</dt>
            <dd>
              {source.page}
              {source.printed_page && source.printed_page !== String(source.page)
                ? ` (số in: ${source.printed_page})`
                : ""}
            </dd>
            {source.table_id && (
              <>
                <dt>Bảng</dt>
                <dd>{source.table_id}</dd>
              </>
            )}
            {source.cell && (
              <>
                <dt>Ô</dt>
                <dd>{source.cell}</dd>
              </>
            )}
          </dl>
          {source.excerpt && <blockquote className="source__excerpt">{source.excerpt}</blockquote>}
          {isPdf && (
            <button type="button" className="button button--small" onClick={() => setPreview(!preview)}>
              {preview ? "Ẩn trang gốc" : "Xem trang gốc"}
            </button>
          )}
          {isPdf && preview && <PagePreview source={source} />}
        </li>
      );
    }
    case "api":
      return (
        <li className="source source--api">
          <div className="source__kind">API</div>
          <div className="source__title">
            {source.provider} · {source.dataset}
          </div>
          <dl className="source__meta">
            {source.upstream && (
              <>
                <dt>Nguồn gốc</dt>
                <dd>{source.upstream}</dd>
              </>
            )}
            <dt>Lấy lúc</dt>
            <dd>{formatDateTime(source.fetched_at)}</dd>
          </dl>
          {Object.keys(source.params).length > 0 && (
            <pre className="source__params">{JSON.stringify(source.params, null, 2)}</pre>
          )}
        </li>
      );
    case "computed":
      return (
        <li className="source source--computed">
          <div className="source__kind">Tính toán</div>
          <div className="source__title">{source.description ?? source.formula_id}</div>
          <dl className="source__meta">
            <dt>Công thức</dt>
            <dd>
              <code>{source.formula_id}</code>
            </dd>
            <dt>Đầu vào</dt>
            <dd>
              {source.formula_id.startsWith("portfolio.")
                ? `chỉ số của ${source.input_fact_ids.length} mã trong danh mục`
                : `${source.input_fact_ids.length} số liệu đã bóc tách`}
            </dd>
          </dl>
        </li>
      );
  }
}

export function CitationDrawer() {
  const { current, close } = useCitation();

  useEffect(() => {
    if (!current) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [current, close]);

  if (!current) return null;
  const sources = uniqueSources(current.sources);
  const firstPdf = sources.findIndex(
    (s) => s.kind === "document" && s.file_name.toLowerCase().endsWith(".pdf"),
  );
  return (
    <aside className="drawer" aria-label="Nguồn số liệu">
      <header className="drawer__header">
        <div>
          <div className="drawer__eyebrow">Nguồn số liệu</div>
          <h2>{current.title}</h2>
          {current.value && <div className="drawer__value">{current.value}</div>}
        </div>
        <button type="button" className="button button--small" onClick={close} aria-label="Đóng">
          Đóng
        </button>
      </header>
      {current.notes && current.notes.length > 0 && (
        <ul className="drawer__notes">
          {current.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      {sources.length === 0 ? (
        <p className="empty">Không có nguồn đi kèm.</p>
      ) : (
        <ol className="sources-list">
          {sources.map((source, i) => (
            <SourceItem
              key={`${current.title}-${i}`}
              source={source}
              autoPreview={i === firstPdf && sources.length <= 3}
            />
          ))}
        </ol>
      )}
    </aside>
  );
}
