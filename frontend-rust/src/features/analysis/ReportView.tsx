// A saved analysis report: three fixed sections, the automatic number check, and the sources.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { ErrorAlert, Loading } from "../../components/common";
import { api, keys, useReport } from "../../ipc/api";
import type { Citation, Report, ReportTable } from "../../ipc/generated/contracts";
import { formatDateTime, MISSING, sourceLabel } from "../../lib/format";
import { useCitation, useNav } from "../../state/nav";
import { ReportMarkdown } from "./ReportMarkdown";

function Tables({ tables, citations, context }: { tables: ReportTable[]; citations: Map<string, Citation>; context: string }) {
  const show = useCitation((s) => s.show);
  return (
    <>
      {tables.map((table) => (
        <figure key={table.id} className="report-table">
          <figcaption>{table.title}</figcaption>
          <div className="table-wrap">
            <table className="table table--compact">
              <thead>
                <tr>
                  {table.columns.map((c) => (
                    <th key={c}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {table.rows.map((row, i) => (
                  <tr key={i}>
                    {row.map((cell, j) => (
                      <td key={j} className={cell === null ? "missing" : undefined}>
                        {cell ?? MISSING}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {table.citation_ids.length > 0 && (
            <div className="report-table__sources">
              Nguồn:{" "}
              {table.citation_ids.map((id) => {
                const c = citations.get(id);
                return c ? (
                  <button key={id} type="button" className="cite" onClick={() => show({ title: `${context} · [${id}]`, sources: [c.source] })}>
                    {id}
                  </button>
                ) : null;
              })}
            </div>
          )}
        </figure>
      ))}
    </>
  );
}

export function ReportBody({ report }: { report: Report }) {
  const show = useCitation((s) => s.show);
  const citations = useMemo(() => new Map(report.citations.map((c) => [c.id, c])), [report.citations]);
  const context = report.ticker ?? "Báo cáo";
  const sections = [
    { id: "facts", title: "1. Dữ liệu thực tế", section: report.facts },
    { id: "analysis", title: "2. Phân tích", section: report.analysis },
    { id: "risks", title: "3. Rủi ro và miễn trừ trách nhiệm", section: report.risks_disclaimer },
  ];
  return (
    <article className="report">
      <div className={`grounding grounding--${report.grounding.passed ? "ok" : "fail"}`} role="status">
        <strong>{report.grounding.passed ? "✓ Số liệu đã được đối chiếu" : "⚠ Có số liệu chưa khớp nguồn"}</strong>
        <span>
          {" "}
          Kiểm tra tự động {report.grounding.checked_numbers} con số với dữ liệu công cụ đã trả về
          {report.grounding.passed ? "." : `; ${report.grounding.unmatched.length} chưa khớp (xem cuối báo cáo).`}
        </span>
      </div>
      {sections.map(({ id, title, section }) => (
        <section key={id} className={`report__section report__section--${id}`}>
          <h3 className="report__heading">{title}</h3>
          {section.markdown.trim() ? (
            <ReportMarkdown markdown={section.markdown} citations={citations} context={context} />
          ) : (
            <p className="missing">{MISSING}</p>
          )}
          <Tables tables={section.tables} citations={citations} context={context} />
        </section>
      ))}
      {!report.grounding.passed && report.grounding.unmatched.length > 0 && (
        <section className="report__section">
          <h3 className="report__heading">Kiểm tra số liệu: chưa khớp</h3>
          <ul className="unmatched">
            {report.grounding.unmatched.map((u) => (
              <li key={u}>{u}</li>
            ))}
          </ul>
        </section>
      )}
      <section className="report__section">
        <h3 className="report__heading">Nguồn ({report.citations.length})</h3>
        {report.citations.length === 0 ? (
          <p className="missing">Không có trích dẫn.</p>
        ) : (
          <ol className="citations">
            {report.citations.map((c) => (
              <li key={c.id}>
                <button type="button" className="cite" onClick={() => show({ title: `${context} · [${c.id}]`, sources: [c.source] })}>
                  {c.id}
                </button>{" "}
                {sourceLabel(c.source)}
              </li>
            ))}
          </ol>
        )}
      </section>
    </article>
  );
}

export function ReportView({ id }: { id: string }) {
  const report = useReport(id);
  const client = useQueryClient();
  const openReport = useNav((s) => s.openReport);
  const [confirm, setConfirm] = useState(false);
  const remove = useMutation({
    mutationFn: () => api.deleteReport(id),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.allReports });
      void client.invalidateQueries({ queryKey: keys.watchlist });
      openReport(null);
    },
  });

  if (report.isPending) return <Loading />;
  if (report.error) return <ErrorAlert error={report.error} title="Không mở được báo cáo" />;
  const r = report.data;
  return (
    <div className="card report-card">
      <header className="report__head">
        <div>
          <h2>{r.title}</h2>
          <div className="muted">
            {formatDateTime(r.created_at)} · {r.provider} · <code>{r.model}</code>
          </div>
        </div>
        <div className="report__actions">
          {confirm ? (
            <>
              <button type="button" className="button button--small button--danger" onClick={() => remove.mutate()} disabled={remove.isPending}>
                Xoá báo cáo
              </button>
              <button type="button" className="button button--small button--ghost" onClick={() => setConfirm(false)}>
                Thôi
              </button>
            </>
          ) : (
            <button type="button" className="button button--small button--ghost" onClick={() => setConfirm(true)}>
              Xoá
            </button>
          )}
        </div>
      </header>
      <ErrorAlert error={remove.error} title="Không xoá được báo cáo" />
      <ReportBody report={r} />
    </div>
  );
}
