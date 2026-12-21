// An analysis report: three fixed sections, the automatic number check, and the sources. This
// machine's own reports can be shared with the team; a team member's report is read-only.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import { ErrorAlert, Loading, Notice } from "../../components/common";
import {
  api,
  invalidateDocumentData,
  keys,
  useReport,
  useReportShare,
  useTeamReport,
  useTeamSignedIn,
  useTeamStatus,
} from "../../ipc/api";
import type { Citation, Report, ReportShareStatus, ReportTable } from "../../ipc/generated/contracts";
import { formatDateTime, MISSING, sourceLabel } from "../../lib/format";
import { useCitation, useNav, type ReportSource } from "../../state/nav";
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

function authorName(report: Report): string {
  return report.author ? (report.author.display_name ?? report.author.username) : "thành viên nhóm";
}

/** Share one of this machine's reports with the team (signed in only). */
function ShareBar({ id }: { id: string }) {
  const team = useTeamStatus();
  const signedIn = team.data !== undefined && team.data.state !== "off";
  const reader = team.data?.user?.role === "reader";
  const share = useReportShare(id, signedIn);
  const client = useQueryClient();
  const apply = (next: ReportShareStatus) => {
    client.setQueryData(keys.reportShare(id), next);
    void client.invalidateQueries({ queryKey: keys.allTeamReports });
    void client.invalidateQueries({ queryKey: keys.teamStatus });
  };
  const send = useMutation({ mutationFn: () => api.shareReport(id), onSuccess: apply });
  const withdraw = useMutation({ mutationFn: () => api.withdrawReport(id), onSuccess: apply });
  const state = share.data?.state;
  useEffect(() => {
    // the outbox count in the team badge moves with the share (queued -> shared / failed)
    if (state) void client.invalidateQueries({ queryKey: keys.teamStatus });
  }, [state, client]);
  if (!signedIn || !share.data || !state) return null;
  const busy = send.isPending || withdraw.isPending;
  return (
    <div className="report__share">
      {state === "not_shared" && (
        <>
          <button
            type="button"
            className="button button--small"
            disabled={busy || reader}
            title={reader ? "Tài khoản chỉ đọc không chia sẻ được báo cáo" : undefined}
            onClick={() => send.mutate()}
          >
            Chia sẻ lên nhóm
          </button>
          <span className="hint">Cả nhóm sẽ thấy báo cáo và câu hỏi; các tài liệu được trích dẫn cũng được tải lên.</span>
        </>
      )}
      {state === "queued" && (
        <>
          <span className="muted">Đang chờ tải lên, sau các tài liệu được trích dẫn…</span>
          <button type="button" className="button button--small button--ghost" disabled={busy} onClick={() => withdraw.mutate()}>
            Huỷ
          </button>
        </>
      )}
      {state === "shared" && (
        <>
          <span>✓ Đã chia sẻ lên nhóm{share.data.shared_at ? ` lúc ${formatDateTime(share.data.shared_at)}` : ""}</span>
          <button type="button" className="button button--small button--ghost" disabled={busy} onClick={() => withdraw.mutate()}>
            Rút khỏi nhóm
          </button>
        </>
      )}
      {state === "failed" && (
        <>
          <span className="warn-text">Máy chủ nhóm chưa nhận: {share.data.error ?? "không rõ lý do"}</span>
          <button type="button" className="button button--small" disabled={busy} onClick={() => send.mutate()}>
            Thử lại
          </button>
          <button type="button" className="button button--small button--ghost" disabled={busy} onClick={() => withdraw.mutate()}>
            Huỷ
          </button>
        </>
      )}
      <ErrorAlert error={send.error ?? withdraw.error} title="Không thực hiện được" />
    </div>
  );
}

function LocalReportView({ id }: { id: string }) {
  const report = useReport(id);
  const client = useQueryClient();
  const openReport = useNav((s) => s.openReport);
  const signedIn = useTeamSignedIn();
  const shared = useReportShare(id, signedIn).data?.state === "shared";
  const [confirm, setConfirm] = useState(false);
  const remove = useMutation({
    mutationFn: () => api.deleteReport(id),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.allReports });
      void client.invalidateQueries({ queryKey: keys.watchlist });
      void client.invalidateQueries({ queryKey: keys.teamStatus });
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
      {confirm && shared && (
        <p className="hint">Xoá chỉ xoá bản trên máy này: báo cáo vẫn còn trên máy chủ nhóm. Rút khỏi nhóm trước nếu muốn gỡ.</p>
      )}
      <ShareBar id={id} />
      <ErrorAlert error={remove.error} title="Không xoá được báo cáo" />
      <ReportBody report={r} />
    </div>
  );
}

/** A report a team member shared: read-only, with who wrote it. */
function TeamReportView({ id }: { id: string }) {
  const report = useTeamReport(id);
  const team = useTeamStatus();
  const client = useQueryClient();
  const openReport = useNav((s) => s.openReport);
  const [confirm, setConfirm] = useState(false);
  const loaded = report.data?.id;
  useEffect(() => {
    // opening it copied the documents it cites to this machine
    if (loaded) invalidateDocumentData(client);
  }, [loaded, client]);
  const withdraw = useMutation({
    mutationFn: () => api.withdrawReport(id),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.allTeamReports });
      client.removeQueries({ queryKey: keys.teamReport(id) });
      void client.invalidateQueries({ queryKey: keys.reportShare(id) });
      openReport(null);
    },
  });

  if (report.isPending) return <Loading />;
  if (report.error) return <ErrorAlert error={report.error} title="Không mở được báo cáo nhóm" />;
  const r = report.data;
  const me = team.data?.user;
  const mine = me !== null && me !== undefined && r.author?.username === me.username;
  const canWithdraw = mine || me?.role === "admin";
  return (
    <div className="card report-card">
      <header className="report__head">
        <div>
          <h2>{r.title}</h2>
          <div className="muted">
            Chia sẻ bởi <strong>{authorName(r)}</strong>
            {mine ? " (bạn)" : ""} · {formatDateTime(r.created_at)} · {r.provider} · <code>{r.model}</code>
          </div>
        </div>
        {canWithdraw && (
          <div className="report__actions">
            {confirm ? (
              <>
                <button type="button" className="button button--small button--danger" onClick={() => withdraw.mutate()} disabled={withdraw.isPending}>
                  Rút khỏi nhóm
                </button>
                <button type="button" className="button button--small button--ghost" onClick={() => setConfirm(false)}>
                  Thôi
                </button>
              </>
            ) : (
              <button type="button" className="button button--small button--ghost" onClick={() => setConfirm(true)}>
                Rút khỏi nhóm
              </button>
            )}
          </div>
        )}
      </header>
      <Notice>
        Báo cáo của {mine ? "bạn" : authorName(r)}, chỉ đọc. Số liệu đã được kiểm tra trên máy người viết; mở trích dẫn để đối
        chiếu với tài liệu gốc.
      </Notice>
      {r.question && (
        <p className="report__question">
          <span className="muted">Câu hỏi:</span> {r.question}
        </p>
      )}
      <ErrorAlert error={withdraw.error} title="Không rút được báo cáo" />
      <ReportBody report={r} />
    </div>
  );
}

export function ReportView({ id, source }: { id: string; source: ReportSource }) {
  return source === "team" ? <TeamReportView id={id} /> : <LocalReportView id={id} />;
}
