// The ledger: filters, the add/edit form, statement import and CSV export, and each transaction
// with a two-step delete.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Empty, ErrorAlert, Loading, Notice } from "../../components/common";
import { api, invalidatePortfolio, useTransactions, type TransactionFilter } from "../../ipc/api";
import { exportPortfolio, inTauri, pickStatementFile } from "../../ipc/commands";
import type {
  PortfolioView,
  StatementCommitResult,
  StatementPreview,
  Transaction,
  TransactionKind,
} from "../../ipc/generated/contracts";
import { formatDecimal } from "../../lib/decimal";
import { formatDate } from "../../lib/format";
import { ImportPanel } from "./ImportPanel";
import { exportFileName, KIND_LABELS, KIND_ORDER } from "./portfolio";
import { TransactionForm } from "./TransactionForm";

const money = (value: string | null) => (value === null ? "" : (formatDecimal(value, 0) ?? value));

function dates(tx: Transaction): string | null {
  const parts: string[] = [];
  if (tx.ex_date) parts.push(`GDKHQ ${formatDate(tx.ex_date)}`);
  if (tx.settle_date) parts.push(`về ${formatDate(tx.settle_date)}`);
  return parts.length ? parts.join(" · ") : null;
}

function Row({
  tx,
  onEdit,
  confirming,
  onAskDelete,
  onCancelDelete,
  onDelete,
  deleting,
}: {
  tx: Transaction;
  onEdit: () => void;
  confirming: boolean;
  onAskDelete: () => void;
  onCancelDelete: () => void;
  onDelete: () => void;
  deleting: boolean;
}) {
  const extra = dates(tx);
  return (
    <tr>
      <td>{formatDate(tx.trade_date)}</td>
      <td>
        {KIND_LABELS[tx.kind]}
        {tx.source === "import" && <div className="row-note">từ sao kê</div>}
      </td>
      <th scope="row">{tx.ticker ? <span className="ticker">{tx.ticker}</span> : <span className="muted">—</span>}</th>
      <td className="num">{tx.quantity === null ? "" : money(String(tx.quantity))}</td>
      <td className="num">{money(tx.price)}</td>
      <td className="num">{money(tx.amount)}</td>
      <td className="num">{money(tx.fee)}</td>
      <td className="num">{money(tx.tax)}</td>
      <td className="name-cell">
        {tx.note && (
          <div className="truncate" title={tx.note}>
            {tx.note}
          </div>
        )}
        {extra && <div className="row-note">{extra}</div>}
      </td>
      <td className="actions">
        {confirming ? (
          <>
            <button
              type="button"
              className="button button--small button--danger"
              onClick={onDelete}
              disabled={deleting}
            >
              {deleting ? "Đang xoá…" : "Xác nhận xoá"}
            </button>
            <button type="button" className="button button--small" onClick={onCancelDelete} disabled={deleting}>
              Huỷ
            </button>
          </>
        ) : (
          <>
            <button type="button" className="button button--small button--ghost" onClick={onEdit}>
              Sửa
            </button>
            <button type="button" className="button button--small button--ghost" onClick={onAskDelete}>
              Xoá
            </button>
          </>
        )}
      </td>
    </tr>
  );
}

export function TransactionsTab({ view }: { view: PortfolioView }) {
  const client = useQueryClient();
  const portfolio = view.portfolio;
  const [ticker, setTicker] = useState("");
  const [kind, setKind] = useState<TransactionKind | "">("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [adding, setAdding] = useState(view.transaction_count === 0);
  const [editing, setEditing] = useState<Transaction | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [importing, setImporting] = useState<{ path: string; preview: StatementPreview } | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  const t = ticker.trim().toUpperCase();
  const filter: TransactionFilter = {
    ticker: /^[A-Z0-9]{3,10}$/.test(t) ? t : undefined,
    kind: kind || undefined,
    from: from || undefined,
    to: to || undefined,
  };
  const filtered = Object.values(filter).some((v) => v !== undefined);
  const transactions = useTransactions(portfolio.id, filter);

  const remove = useMutation({
    mutationFn: (txId: string) => api.deleteTransaction(portfolio.id, txId),
    onSuccess: () => {
      setConfirmId(null);
      invalidatePortfolio(client, portfolio.id);
    },
  });

  const preview = useMutation({
    mutationFn: async () => {
      const path = await pickStatementFile();
      return path ? { path, preview: await api.previewImport(portfolio.id, path) } : null;
    },
    onMutate: () => setStatus(null),
    onSuccess: (result) => {
      if (!result) return;
      setAdding(false);
      setEditing(null);
      setImporting(result);
    },
  });
  const exportCsv = useMutation({
    mutationFn: () => exportPortfolio(portfolio.id, exportFileName(portfolio.name, new Date())),
    onMutate: () => setStatus(null),
    onSuccess: (path) => {
      if (path) setStatus(`Đã lưu sổ giao dịch vào ${path}.`);
    },
  });
  const imported = (result: StatementCommitResult | null) => {
    setImporting(null);
    if (!result) return;
    setStatus(
      result.added > 0
        ? `Đã nhập ${result.added} giao dịch từ sao kê.` +
            (result.skipped > 0 ? ` ${result.skipped} dòng đã chọn không còn là dòng mới nên bỏ qua.` : "")
        : "Không có giao dịch mới nào được nhập.",
    );
  };

  const list = transactions.data ?? [];
  const busy = editing !== null || importing !== null;
  return (
    <div className="stack">
      {importing ? (
        <ImportPanel
          key={importing.preview.file_sha256}
          portfolio={portfolio}
          path={importing.path}
          preview={importing.preview}
          onClose={imported}
        />
      ) : editing ? (
        <TransactionForm
          key={editing.id}
          portfolio={portfolio}
          holdings={view.holdings}
          editing={editing}
          onClose={() => setEditing(null)}
        />
      ) : adding ? (
        <TransactionForm portfolio={portfolio} holdings={view.holdings} onClose={() => setAdding(false)} />
      ) : null}

      <div className="toolbar">
        <div className="inline-form">
          <label className="field field--ticker">
            <span>Mã</span>
            <input value={ticker} onChange={(e) => setTicker(e.target.value)} maxLength={10} placeholder="Tất cả" />
          </label>
          <label className="field">
            <span>Loại</span>
            <select value={kind} onChange={(e) => setKind(e.target.value as TransactionKind | "")}>
              <option value="">Tất cả</option>
              {KIND_ORDER.map((k) => (
                <option key={k} value={k}>
                  {KIND_LABELS[k]}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Từ ngày</span>
            <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label className="field">
            <span>Đến ngày</span>
            <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
          </label>
        </div>
        {!busy && (
          <div className="toolbar__right">
            <button
              type="button"
              className="button"
              onClick={() => preview.mutate()}
              disabled={!inTauri || preview.isPending}
              title={
                inTauri
                  ? "Lịch sử lệnh hoặc Giao dịch tiền xuất từ DNSE (.xlsx), hoặc CSV của spinxstock"
                  : "Chỉ có trong ứng dụng desktop"
              }
            >
              {preview.isPending ? "Đang đọc sao kê…" : "Nhập sao kê…"}
            </button>
            <button
              type="button"
              className="button"
              onClick={() => exportCsv.mutate()}
              disabled={!inTauri || exportCsv.isPending || view.transaction_count === 0}
              title={inTauri ? "Lưu toàn bộ sổ giao dịch thành file CSV (sao lưu, nhập lại được)" : "Chỉ có trong ứng dụng desktop"}
            >
              {exportCsv.isPending ? "Đang xuất…" : "Xuất CSV"}
            </button>
            {!adding && (
              <button type="button" className="button button--primary" onClick={() => setAdding(true)}>
                Thêm giao dịch
              </button>
            )}
          </div>
        )}
      </div>

      {status && (
        <Notice>
          <span role="status">{status}</span>
        </Notice>
      )}
      <ErrorAlert error={preview.error} title="Không đọc được sao kê" />
      <ErrorAlert error={exportCsv.error} title="Không xuất được CSV" />
      <ErrorAlert error={remove.error} title="Không xoá được giao dịch" />
      <ErrorAlert error={transactions.error} title="Không tải được sổ giao dịch" />

      {transactions.isPending ? (
        <Loading />
      ) : list.length === 0 ? (
        <Empty>{filtered ? "Không có giao dịch khớp bộ lọc." : "Sổ chưa có giao dịch nào."}</Empty>
      ) : (
        <div className="table-wrap card card--flush">
          <table className="table table--compact" aria-label="Sổ giao dịch">
            <thead>
              <tr>
                <th>Ngày</th>
                <th>Loại</th>
                <th>Mã</th>
                <th className="num">Số lượng</th>
                <th className="num">Giá</th>
                <th className="num">Số tiền</th>
                <th className="num">Phí</th>
                <th className="num">Thuế</th>
                <th>Ghi chú</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {list.map((tx) => (
                <Row
                  key={tx.id}
                  tx={tx}
                  onEdit={() => {
                    setAdding(false);
                    setConfirmId(null);
                    setEditing(tx);
                  }}
                  confirming={confirmId === tx.id}
                  onAskDelete={() => {
                    remove.reset();
                    setConfirmId(tx.id);
                  }}
                  onCancelDelete={() => setConfirmId(null)}
                  onDelete={() => remove.mutate(tx.id)}
                  deleting={remove.isPending && remove.variables === tx.id}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {list.length > 0 && (
        <Empty>
          Mới nhất ở trên. Đơn vị: đồng. Sửa hoặc xoá một giao dịch thì cả sổ được tính lại; thay đổi làm số cổ phiếu
          bị âm ở bất kỳ ngày nào sẽ bị từ chối.
        </Empty>
      )}
    </div>
  );
}
