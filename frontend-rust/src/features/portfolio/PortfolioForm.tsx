// Create or edit a portfolio: name, broker, cash tracking, and the fee rates that prefill the
// transaction form (nothing is guessed: empty rates mean no prefill).
import { useState, type FormEvent, type ReactNode } from "react";

import type { Portfolio, PortfolioInput } from "../../ipc/generated/contracts";
import { parseVnNumber } from "./portfolio";

const asText = (value: string | null | undefined) => (value ?? "").replace(".", ",");

export function PortfolioForm({
  initial,
  title,
  submitLabel,
  pending,
  onSubmit,
  onCancel,
  children,
}: {
  initial?: Portfolio;
  title: string;
  submitLabel: string;
  pending: boolean;
  onSubmit: (input: PortfolioInput) => void;
  onCancel?: () => void;
  /** Extra actions under the form (deleting the portfolio). */
  children?: ReactNode;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [broker, setBroker] = useState(initial?.broker ?? "");
  const [trackCash, setTrackCash] = useState(initial?.track_cash ?? false);
  const [buyFee, setBuyFee] = useState(asText(initial?.buy_fee_pct));
  const [sellFee, setSellFee] = useState(asText(initial?.sell_fee_pct));
  const [sellTax, setSellTax] = useState(asText(initial?.sell_tax_pct));
  const [error, setError] = useState<string | null>(null);

  function submit(e: FormEvent) {
    e.preventDefault();
    const rates = [buyFee, sellFee, sellTax].map(parseVnNumber);
    if (rates.some((r) => r === null)) {
      setError("Tỷ lệ phí và thuế là số phần trăm, ví dụ 0,15.");
      return;
    }
    if (name.trim() === "") {
      setError("Cần đặt tên danh mục.");
      return;
    }
    setError(null);
    onSubmit({
      name: name.trim(),
      broker: broker.trim() || null,
      track_cash: trackCash,
      buy_fee_pct: rates[0] || null,
      sell_fee_pct: rates[1] || null,
      sell_tax_pct: rates[2] || null,
    });
  }

  return (
    <form className="card form-card" onSubmit={submit}>
      <h2 className="form-card__title">{title}</h2>
      <div className="form-grid">
        <label className="field">
          <span>Tên danh mục</span>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} placeholder="VD: DNSE" />
        </label>
        <label className="field">
          <span>Công ty chứng khoán (tuỳ chọn)</span>
          <input value={broker} onChange={(e) => setBroker(e.target.value)} maxLength={80} />
        </label>
        <label className="field">
          <span>Phí mua (%)</span>
          <input value={buyFee} onChange={(e) => setBuyFee(e.target.value)} inputMode="decimal" placeholder="để trống" />
        </label>
        <label className="field">
          <span>Phí bán (%)</span>
          <input value={sellFee} onChange={(e) => setSellFee(e.target.value)} inputMode="decimal" placeholder="để trống" />
        </label>
        <label className="field">
          <span>Thuế bán (%)</span>
          <input value={sellTax} onChange={(e) => setSellTax(e.target.value)} inputMode="decimal" placeholder="để trống" />
        </label>
      </div>
      <label className="check">
        <input type="checkbox" checked={trackCash} onChange={(e) => setTrackCash(e.target.checked)} />
        Theo dõi tiền mặt (cần nhập cả nộp và rút tiền)
      </label>
      <p className="hint">
        Tỷ lệ phí và thuế chỉ dùng để điền sẵn ô phí khi nhập giao dịch; số lưu vào sổ là số bạn nhập, khớp với sao kê.
      </p>
      {error && (
        <div className="alert" role="alert">
          {error}
        </div>
      )}
      <div className="form-card__actions">
        <button type="submit" className="button button--primary" disabled={pending}>
          {pending ? "Đang lưu…" : submitLabel}
        </button>
        {onCancel && (
          <button type="button" className="button" onClick={onCancel} disabled={pending}>
            Huỷ
          </button>
        )}
        {children}
      </div>
    </form>
  );
}
