// Statement import: what a file would add to the ledger, line by line, before anything is written.
// The commit sends back the file's hash: if the file changed since this preview, nothing is
// imported. Only rows marked "mới" can be chosen.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { ErrorAlert, Notice, Segmented, StatusTag } from "../../components/common";
import { api, invalidatePortfolio } from "../../ipc/api";
import type {
  ImportRow,
  ImportRowStatus,
  Portfolio,
  StatementCommitResult,
  StatementPreview,
} from "../../ipc/generated/contracts";
import { formatDecimal } from "../../lib/decimal";
import { formatDate } from "../../lib/format";
import { KIND_LABELS } from "./portfolio";

type Show = "all" | ImportRowStatus;

const money = (value: string | null | undefined) => (value ? (formatDecimal(value, 0) ?? value) : "");

function detail(row: ImportRow): string {
  const parts = [row.message, row.transaction?.note, row.transaction ? null : row.source_text];
  return parts.filter((p): p is string => Boolean(p)).join(" · ");
}

export function ImportPanel({
  portfolio,
  path,
  preview,
  onClose,
}: {
  portfolio: Portfolio;
  path: string;
  preview: StatementPreview;
  onClose: (result: StatementCommitResult | null) => void;
}) {
  const client = useQueryClient();
  const newRows = useMemo(() => preview.rows.filter((r) => r.status === "new"), [preview]);
  const [chosen, setChosen] = useState<Set<number>>(() => new Set(newRows.map((r) => r.row_no)));
  const [show, setShow] = useState<Show>(
    preview.skipped_count + preview.duplicate_count > 0 && preview.new_count > 0 ? "new" : "all",
  );

  const commit = useMutation({
    mutationFn: () =>
      api.commitImport(portfolio.id, {
        path,
        file_sha256: preview.file_sha256,
        accept_rows: [...chosen].sort((a, b) => a - b),
      }),
    onSuccess: (result) => {
      invalidatePortfolio(client, portfolio.id);
      onClose(result);
    },
  });

  const toggle = (rowNo: number) =>
    setChosen((old) => {
      const next = new Set(old);
      if (next.has(rowNo)) next.delete(rowNo);
      else next.add(rowNo);
      return next;
    });
  const allChosen = newRows.length > 0 && newRows.every((r) => chosen.has(r.row_no));
  const rows = show === "all" ? preview.rows : preview.rows.filter((r) => r.status === show);
  const period =
    preview.period_start && preview.period_end
      ? `${formatDate(preview.period_start)} – ${formatDate(preview.period_end)}`
      : null;
  const ledgerProblem = preview.warnings.find((w) => w.startsWith("Nếu nhập tất cả dòng mới"));

  return (
    <section className="card form-card" aria-label="Nhập sao kê">
      <h3 className="form-card__title">
        Nhập sao kê: {preview.file_name}
        <span className="muted">
          {" "}
          · {preview.parser_label}
          {period && ` · ${period}`}
        </span>
      </h3>
      <p className="hint">
        {preview.new_count} dòng mới · {preview.duplicate_count} đã có trong sổ · {preview.skipped_count} bỏ qua ·{" "}
        {preview.error_count} lỗi. File sao kê không được chép vào app; chỉ các giao dịch bạn chọn được ghi vào sổ.
      </p>
      {ledgerProblem && <Notice tone="warn">{ledgerProblem}</Notice>}
      {preview.warnings.some((w) => w !== ledgerProblem) && (
        <Notice>
          <ul>
            {preview.warnings
              .filter((w) => w !== ledgerProblem)
              .map((w) => (
                <li key={w}>{w}</li>
              ))}
          </ul>
        </Notice>
      )}

      <div className="toolbar">
        <Segmented<Show>
          label="Lọc dòng"
          value={show}
          onChange={setShow}
          options={[
            { id: "all", label: `Tất cả (${preview.rows.length})` },
            { id: "new", label: `Mới (${preview.new_count})` },
            { id: "duplicate", label: `Trùng (${preview.duplicate_count})` },
            { id: "skipped", label: `Bỏ qua (${preview.skipped_count})` },
            { id: "error", label: `Lỗi (${preview.error_count})` },
          ]}
        />
        <div className="toolbar__right">
          <button type="button" className="button" onClick={() => onClose(null)} disabled={commit.isPending}>
            Huỷ
          </button>
          <button
            type="button"
            className="button button--primary"
            onClick={() => commit.mutate()}
            disabled={commit.isPending || chosen.size === 0}
          >
            {commit.isPending ? "Đang nhập…" : `Nhập ${chosen.size} giao dịch`}
          </button>
        </div>
      </div>
      <ErrorAlert error={commit.error} title="Không nhập được sao kê" />

      <div className="table-wrap card card--flush import-table">
        <table className="table table--compact" aria-label="Xem trước sao kê">
          <thead>
            <tr>
              <th>
                <input
                  type="checkbox"
                  aria-label="Chọn tất cả dòng mới"
                  checked={allChosen}
                  disabled={newRows.length === 0}
                  onChange={() => setChosen(allChosen ? new Set() : new Set(newRows.map((r) => r.row_no)))}
                />
              </th>
              <th className="num">Dòng</th>
              <th>Trạng thái</th>
              <th>Ngày</th>
              <th>Loại</th>
              <th>Mã</th>
              <th className="num">Số lượng</th>
              <th className="num">Giá</th>
              <th className="num">Số tiền</th>
              <th className="num">Phí</th>
              <th className="num">Thuế</th>
              <th>Chi tiết</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const tx = row.transaction;
              return (
                <tr key={row.row_no}>
                  <td>
                    {row.status === "new" && (
                      <input
                        type="checkbox"
                        aria-label={`Nhập dòng ${row.row_no}`}
                        checked={chosen.has(row.row_no)}
                        onChange={() => toggle(row.row_no)}
                      />
                    )}
                  </td>
                  <td className="num">{row.row_no}</td>
                  <td>
                    <StatusTag status={`import-${row.status}`} />
                  </td>
                  <td>{tx ? formatDate(tx.trade_date) : ""}</td>
                  <td>{tx ? KIND_LABELS[tx.kind] : ""}</td>
                  <th scope="row">{tx?.ticker ? <span className="ticker">{tx.ticker}</span> : ""}</th>
                  <td className="num">{tx?.quantity == null ? "" : money(String(tx.quantity))}</td>
                  <td className="num">{money(tx?.price)}</td>
                  <td className="num">{money(tx?.amount)}</td>
                  <td className="num">{money(tx?.fee)}</td>
                  <td className="num">{money(tx?.tax)}</td>
                  <td className="name-cell">
                    <div className="truncate" title={detail(row)}>
                      {detail(row)}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
