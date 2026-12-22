// Add or edit one ledger transaction. The fields follow the kind; fee and sale tax are prefilled
// from the portfolio's rates until the user types their own; dividends have a small calculator.
// The backend replays the whole ledger and refuses a change that would oversell.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { ErrorAlert } from "../../components/common";
import { api, invalidatePortfolio } from "../../ipc/api";
import type { Holding, Portfolio, Transaction, TransactionInput, TransactionKind } from "../../ipc/generated/contracts";
import { formatDecimal } from "../../lib/decimal";
import {
  buildInput,
  dividendAmount,
  emptyForm,
  fieldLabel,
  fieldsOf,
  KIND_LABELS,
  KIND_ORDER,
  parseQuantity,
  RULES,
  stockDividendShares,
  suggestedCharges,
  toForm,
  todayIso,
  type Field,
  type TxForm,
} from "./portfolio";

const shown = (value: string | null) => (value === null ? "" : (formatDecimal(value, 0) ?? value));

const DATE_FIELDS: ReadonlySet<Field> = new Set(["ex_date", "settle_date"]);

function summary(input: TransactionInput): string {
  const parts = [KIND_LABELS[input.kind]];
  if (input.quantity) parts.push(formatDecimal(String(input.quantity), 0) ?? String(input.quantity));
  if (input.ticker) parts.push(input.ticker);
  if (input.amount) parts.push(`${shown(input.amount)} đ`);
  return parts.join(" ");
}

export function TransactionForm({
  portfolio,
  holdings,
  editing,
  onClose,
}: {
  portfolio: Portfolio;
  holdings: Holding[];
  /** The transaction being edited; absent to add new ones. */
  editing?: Transaction;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const [form, setForm] = useState<TxForm>(() => (editing ? toForm(editing) : emptyForm("buy", todayIso())));
  // a fee or tax typed (or loaded) by the user is never overwritten by the suggestion
  const [typed, setTyped] = useState<{ fee: boolean; tax: boolean }>({ fee: !!editing, tax: !!editing });
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [perShare, setPerShare] = useState("");
  const [ratio, setRatio] = useState("");
  const [heldText, setHeldText] = useState("");

  const save = useMutation({
    mutationFn: (input: TransactionInput) =>
      editing
        ? api.updateTransaction(portfolio.id, editing.id, input)
        : api.addTransaction(portfolio.id, input),
    onSuccess: (_tx, input) => {
      invalidatePortfolio(client, portfolio.id);
      if (editing) {
        onClose();
        return;
      }
      setSaved(`Đã lưu: ${summary(input)}.`);
      // ready for the next one: same kind and day
      setForm((prev) => ({ ...emptyForm(prev.kind, prev.trade_date) }));
      setTyped({ fee: false, tax: false });
    },
  });

  function update(patch: Partial<TxForm>, typedNow: Partial<{ fee: boolean; tax: boolean }> = {}) {
    const marks = { ...typed, ...typedNow };
    if (typedNow.fee !== undefined || typedNow.tax !== undefined) setTyped(marks);
    setSaved(null);
    setForm((prev) => {
      const next = { ...prev, ...patch };
      const suggestion = suggestedCharges(portfolio, next);
      if (!marks.fee && (portfolio.buy_fee_pct || portfolio.sell_fee_pct)) next.fee = shown(suggestion.fee);
      if (!marks.tax && portfolio.sell_tax_pct) next.tax = shown(suggestion.tax);
      return next;
    });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const built = buildInput(form);
    if ("error" in built) {
      setProblem(built.error);
      return;
    }
    setProblem(null);
    save.mutate(built.input);
  }

  const kind = form.kind;
  const fields = fieldsOf(kind);
  const optional = new Set(RULES[kind].optional);
  const ticker = form.ticker.trim().toUpperCase();
  const holding = holdings.find((h) => h.ticker === ticker);
  const held = parseQuantity(heldText) ?? holding?.quantity ?? null;
  const rate =
    kind === "buy" ? portfolio.buy_fee_pct : kind === "sell" ? portfolio.sell_fee_pct : null;

  function field(name: Field) {
    const label = `${fieldLabel(kind, name)}${optional.has(name) ? " (tuỳ chọn)" : ""}`;
    const value = form[name];
    if (DATE_FIELDS.has(name)) {
      return (
        <label key={name} className="field">
          <span>{label}</span>
          <input type="date" value={value} onChange={(e) => update({ [name]: e.target.value } as Partial<TxForm>)} />
        </label>
      );
    }
    const charge = name === "fee" || name === "tax";
    return (
      <label key={name} className={`field${name === "ticker" ? " field--ticker" : ""}`}>
        <span>{label}</span>
        <input
          value={value}
          inputMode={name === "ticker" ? "text" : "decimal"}
          maxLength={name === "ticker" ? 10 : 20}
          onChange={(e) =>
            update(
              { [name]: e.target.value } as Partial<TxForm>,
              charge ? { [name]: e.target.value.trim() !== "" } : {},
            )
          }
        />
      </label>
    );
  }

  return (
    <form className="card form-card" onSubmit={submit} aria-label={editing ? "Sửa giao dịch" : "Thêm giao dịch"}>
      <h2 className="form-card__title">{editing ? "Sửa giao dịch" : "Thêm giao dịch"}</h2>
      <div className="form-grid">
        <label className="field">
          <span>Loại giao dịch</span>
          <select value={kind} onChange={(e) => update({ kind: e.target.value as TransactionKind })}>
            {KIND_ORDER.map((k) => (
              <option key={k} value={k}>
                {KIND_LABELS[k]}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{fieldLabel(kind, "trade_date")}</span>
          <input type="date" value={form.trade_date} onChange={(e) => update({ trade_date: e.target.value })} />
        </label>
        {fields.map(field)}
        <label className="field field--grow">
          <span>Ghi chú (tuỳ chọn)</span>
          <input value={form.note} maxLength={500} onChange={(e) => update({ note: e.target.value })} />
        </label>
      </div>

      {kind === "dividend_cash" && (
        <div className="helper">
          <span className="helper__label">Tính nhanh:</span>
          <label className="field field--inline">
            <span>đ/cp</span>
            <input value={perShare} onChange={(e) => setPerShare(e.target.value)} inputMode="decimal" size={8} />
          </label>
          <label className="field field--inline">
            <span>× SL hưởng</span>
            <input
              value={heldText}
              onChange={(e) => setHeldText(e.target.value)}
              placeholder={holding ? shown(String(holding.quantity)) : ""}
              inputMode="numeric"
              size={10}
            />
          </label>
          <button
            type="button"
            className="button button--small"
            disabled={dividendAmount(perShare, held) === null}
            onClick={() => update({ amount: shown(dividendAmount(perShare, held)) })}
          >
            Điền số tiền
          </button>
        </div>
      )}
      {kind === "dividend_stock" && (
        <div className="helper">
          <span className="helper__label">Tính nhanh:</span>
          <label className="field field--inline">
            <span>Tỷ lệ a:b</span>
            <input value={ratio} onChange={(e) => setRatio(e.target.value)} placeholder="100:15" size={8} />
          </label>
          <label className="field field--inline">
            <span>SL hưởng</span>
            <input
              value={heldText}
              onChange={(e) => setHeldText(e.target.value)}
              placeholder={holding ? shown(String(holding.quantity)) : ""}
              inputMode="numeric"
              size={10}
            />
          </label>
          <button
            type="button"
            className="button button--small"
            disabled={stockDividendShares(ratio, held) === null}
            onClick={() => update({ quantity: shown(String(stockDividendShares(ratio, held))) })}
          >
            Điền số lượng
          </button>
        </div>
      )}

      <p className="hint">
        {kind === "opening" && "Số dư đầu kỳ: cổ phiếu đang nắm khi bắt đầu dùng sổ, với giá vốn bình quân của bạn. Không động tới tiền mặt. "}
        {(kind === "dividend_cash" || kind === "dividend_stock" || kind === "rights") &&
          "Ngày GDKHQ để trống thì tính như ngày giao dịch. Từ ngày GDKHQ, phần được hưởng tính vào danh mục; trước ngày nhận là “chờ về”. Tính nhanh chỉ là gợi ý: hãy nhập đúng số trên sao kê. "}
        {rate && (kind === "buy" || kind === "sell") && `Phí điền sẵn theo ${rate.replace(".", ",")}% của danh mục. `}
        {kind === "sell" && portfolio.sell_tax_pct && `Thuế bán điền sẵn theo ${portfolio.sell_tax_pct.replace(".", ",")}%. `}
        {(kind === "deposit" || kind === "withdraw") && !portfolio.track_cash &&
          "Danh mục này không theo dõi tiền mặt: nộp/rút được lưu nhưng không hiện trên tổng. "}
        Số có thể gõ kiểu 25.000 hoặc 25000; phần thập phân dùng dấu phẩy.
      </p>

      {problem && (
        <div className="alert" role="alert">
          {problem}
        </div>
      )}
      <ErrorAlert error={save.error} title="Không lưu được giao dịch" />
      {saved && (
        <p className="hint" role="status">
          {saved}
        </p>
      )}
      <div className="form-card__actions">
        <button type="submit" className="button button--primary" disabled={save.isPending}>
          {save.isPending ? "Đang lưu…" : editing ? "Lưu thay đổi" : "Lưu giao dịch"}
        </button>
        <button type="button" className="button" onClick={onClose} disabled={save.isPending}>
          {editing ? "Huỷ" : "Đóng"}
        </button>
      </div>
    </form>
  );
}
