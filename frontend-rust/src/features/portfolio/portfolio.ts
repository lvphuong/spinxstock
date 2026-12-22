// Pure helpers of the portfolio screen: labels, the fields of each transaction kind (mirrors
// `spinx_contracts.portfolio._RULES`), Vietnamese number input, and form prefills. The backend
// checks everything again: these only make the form helpful.
import type {
  MonthReturn,
  Portfolio,
  Transaction,
  TransactionInput,
  TransactionKind,
} from "../../ipc/generated/contracts";
import { formatDecimal, parseDecimal } from "../../lib/decimal";

export const KIND_LABELS: Record<TransactionKind, string> = {
  buy: "Mua",
  sell: "Bán",
  opening: "Số dư đầu kỳ",
  transfer_out: "Chuyển ra",
  dividend_cash: "Cổ tức tiền",
  dividend_stock: "Cổ tức cổ phiếu",
  rights: "Mua quyền phát hành",
  deposit: "Nộp tiền",
  withdraw: "Rút tiền",
  fee: "Phí khác",
  interest: "Lãi tiền gửi",
};

/** Order in the kind selector: the frequent ones first. */
export const KIND_ORDER: TransactionKind[] = [
  "buy",
  "sell",
  "opening",
  "dividend_cash",
  "dividend_stock",
  "rights",
  "transfer_out",
  "deposit",
  "withdraw",
  "fee",
  "interest",
];

export type Field = "ticker" | "quantity" | "price" | "amount" | "fee" | "tax" | "ex_date" | "settle_date";

const NUMBER_FIELDS: Field[] = ["price", "amount", "fee", "tax"];

export const RULES: Record<TransactionKind, { required: Field[]; optional: Field[] }> = {
  buy: { required: ["ticker", "quantity", "price"], optional: ["fee"] },
  sell: { required: ["ticker", "quantity", "price"], optional: ["fee", "tax"] },
  opening: { required: ["ticker", "quantity", "price"], optional: [] },
  transfer_out: { required: ["ticker", "quantity"], optional: [] },
  dividend_cash: { required: ["ticker", "amount"], optional: ["ex_date", "tax"] },
  dividend_stock: { required: ["ticker", "quantity"], optional: ["ex_date"] },
  rights: { required: ["ticker", "quantity", "price"], optional: ["ex_date", "settle_date", "fee"] },
  deposit: { required: ["amount"], optional: [] },
  withdraw: { required: ["amount"], optional: [] },
  fee: { required: ["amount"], optional: [] },
  interest: { required: ["amount"], optional: ["tax"] },
};

export function fieldsOf(kind: TransactionKind): Field[] {
  return [...RULES[kind].required, ...RULES[kind].optional];
}

/** Label of a field for a kind: the same column means different things per transaction. */
export function fieldLabel(kind: TransactionKind, field: Field | "trade_date"): string {
  switch (field) {
    case "trade_date":
      if (kind === "dividend_cash") return "Ngày nhận tiền";
      if (kind === "dividend_stock") return "Ngày cổ phiếu về";
      if (kind === "rights") return "Ngày nộp tiền";
      if (kind === "buy" || kind === "sell") return "Ngày khớp";
      return "Ngày";
    case "ticker":
      return "Mã CK";
    case "quantity":
      return kind === "dividend_stock" ? "Số cổ phiếu nhận" : "Số lượng";
    case "price":
      if (kind === "opening") return "Giá vốn BQ (đ/cp)";
      if (kind === "rights") return "Giá phát hành (đ/cp)";
      return "Giá khớp (đ/cp)";
    case "amount":
      return kind === "dividend_cash" ? "Số tiền trước thuế (đ)" : "Số tiền (đ)";
    case "fee":
      return "Phí (đ)";
    case "tax":
      return kind === "sell" ? "Thuế bán (đ)" : "Thuế khấu trừ (đ)";
    case "ex_date":
      return "Ngày GDKHQ";
    case "settle_date":
      return "Ngày cổ phiếu về";
  }
}

/**
 * A number typed the Vietnamese way, as a plain decimal string: `25.000` and `25000` are
 * twenty-five thousand, `25,5` and `25.5` are twenty-five and a half. Empty → `""`; not a
 * number → `null`.
 */
export function parseVnNumber(text: string): string | null {
  const raw = text.trim().replace(/[\s_]/g, "");
  if (raw === "") return "";
  let canonical: string;
  if (raw.includes(",")) {
    // comma = decimal point; dots are thousands separators
    if ((raw.match(/,/g) ?? []).length > 1) return null;
    canonical = raw.replace(/\./g, "").replace(",", ".");
  } else if (/^[1-9]\d{0,2}(\.\d{3})+$/.test(raw)) {
    canonical = raw.replace(/\./g, "");
  } else {
    canonical = raw;
  }
  if (!/^\d+(\.\d+)?$/.test(canonical)) return null;
  // drop leading zeros and trailing fractional zeros: "025.50" → "25.5"
  const [int, frac = ""] = canonical.split(".");
  const intPart = int.replace(/^0+(?=\d)/, "");
  const fracPart = frac.replace(/0+$/, "");
  return fracPart ? `${intPart}.${fracPart}` : intPart;
}

/** Whole shares: `1.000` or `1000`; `null` when not a positive integer. */
export function parseQuantity(text: string): number | null {
  const value = parseVnNumber(text);
  if (value === null || value === "" || value.includes(".")) return null;
  const n = Number(value);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}

/** `quantity × price × pct%`, rounded half up to the đồng; `null` when an input is missing. */
export function percentOf(quantity: number | null, price: string | null, pct: string | null): string | null {
  if (quantity === null || !price || !pct) return null;
  const p = parseDecimal(price);
  const r = parseDecimal(pct);
  if (!p || !r || p.negative || r.negative) return null;
  const scale = p.scale + r.scale + 2; // the /100 of a percentage
  const product = BigInt(quantity) * p.digits * r.digits;
  const divisor = BigInt(10) ** BigInt(scale);
  return ((product + divisor / BigInt(2)) / divisor).toString();
}

/** `per share × shares` in đồng (cash dividend helper). */
export function dividendAmount(perShare: string, shares: number | null): string | null {
  return percentOf(shares, parseVnNumber(perShare), "100");
}

/** Shares from a stock dividend `a:b` (b new shares for every a held); fractions are dropped. */
export function stockDividendShares(ratio: string, held: number | null): number | null {
  const match = /^\s*(\d+)\s*[:/]\s*(\d+)\s*$/.exec(ratio);
  if (!match || held === null) return null;
  const a = Number(match[1]);
  const b = Number(match[2]);
  if (a <= 0 || b <= 0) return null;
  return Math.floor((held * b) / a);
}

/** What the form holds: text as typed. */
export interface TxForm {
  kind: TransactionKind;
  trade_date: string;
  ticker: string;
  quantity: string;
  price: string;
  amount: string;
  fee: string;
  tax: string;
  ex_date: string;
  settle_date: string;
  note: string;
}

export function emptyForm(kind: TransactionKind, today: string): TxForm {
  return {
    kind,
    trade_date: today,
    ticker: "",
    quantity: "",
    price: "",
    amount: "",
    fee: "",
    tax: "",
    ex_date: "",
    settle_date: "",
    note: "",
  };
}

const display = (value: string | null): string => (value === null ? "" : (formatDecimal(value, decimalsOf(value)) ?? value));

function decimalsOf(value: string): number {
  const dot = value.indexOf(".");
  return dot < 0 ? 0 : value.length - dot - 1;
}

/** A stored transaction in the form, numbers in the Vietnamese style. */
export function toForm(tx: Transaction): TxForm {
  return {
    kind: tx.kind,
    trade_date: tx.trade_date,
    ticker: tx.ticker ?? "",
    quantity: tx.quantity === null ? "" : display(String(tx.quantity)),
    price: display(tx.price),
    amount: display(tx.amount),
    fee: display(tx.fee),
    tax: display(tx.tax),
    ex_date: tx.ex_date ?? "",
    settle_date: tx.settle_date ?? "",
    note: tx.note ?? "",
  };
}

const TICKER_RE = /^[A-Z0-9]{3,10}$/;

/** The request body, or the first problem in Vietnamese. Fields the kind does not use are left out. */
export function buildInput(form: TxForm): { input: TransactionInput } | { error: string } {
  const { required } = RULES[form.kind];
  const used = new Set(fieldsOf(form.kind));
  const input: TransactionInput = { kind: form.kind, trade_date: form.trade_date };
  if (!/^\d{4}-\d{2}-\d{2}$/.test(form.trade_date)) {
    return { error: `Chưa có ${fieldLabel(form.kind, "trade_date").toLowerCase()}.` };
  }
  const missing: string[] = [];
  for (const field of used) {
    const text = form[field].trim();
    if (text === "") {
      if (required.includes(field)) missing.push(fieldLabel(form.kind, field));
      continue;
    }
    if (field === "ticker") {
      const ticker = text.toUpperCase();
      if (!TICKER_RE.test(ticker)) return { error: `Mã CK “${text}” không hợp lệ.` };
      input.ticker = ticker;
    } else if (field === "quantity") {
      const quantity = parseQuantity(text);
      if (quantity === null) return { error: `${fieldLabel(form.kind, field)} phải là số nguyên dương.` };
      input.quantity = quantity;
    } else if (NUMBER_FIELDS.includes(field)) {
      const value = parseVnNumber(text);
      if (value === null) return { error: `${fieldLabel(form.kind, field)}: “${text}” không phải là số.` };
      input[field as "price" | "amount" | "fee" | "tax"] = value;
    } else {
      input[field as "ex_date" | "settle_date"] = text;
    }
  }
  if (missing.length > 0) return { error: `Cần nhập: ${missing.join(", ")}.` };
  const note = form.note.trim();
  if (note) input.note = note;
  return { input };
}

/** Fee and tax suggested from the portfolio's rates (prefill only; empty when no rate is set). */
export function suggestedCharges(
  portfolio: Portfolio,
  form: TxForm,
): { fee: string | null; tax: string | null } {
  const quantity = parseQuantity(form.quantity);
  const price = parseVnNumber(form.price);
  if (form.kind === "buy") return { fee: percentOf(quantity, price, portfolio.buy_fee_pct), tax: null };
  if (form.kind === "sell") {
    return {
      fee: percentOf(quantity, price, portfolio.sell_fee_pct),
      tax: percentOf(quantity, price, portfolio.sell_tax_pct),
    };
  }
  return { fee: null, tax: null };
}

/** `+1.234.567` / `-890` / `0` from a VND decimal string. */
export function signedMoney(value: string): string {
  const text = formatDecimal(value, 0) ?? value;
  return text.startsWith("-") || text === "0" ? text : `+${text}`;
}

/** CSS class of a profit or loss. */
export function plClass(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return "";
  const n = typeof value === "number" ? value : Number(value);
  return n > 0 ? "up" : n < 0 ? "down" : "";
}

/** Today in local time, ISO. */
export function todayIso(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** Suggested name of the CSV export: the portfolio's name and the day, safe on every OS. */
export function exportFileName(name: string, now: Date = new Date()): string {
  const base = name
    .normalize("NFC")
    .replace(/[^\p{L}\p{N} _-]+/gu, "-")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 60)
    .replace(/^[-\s]+|[-\s]+$/g, "");
  return `${base || "danh-muc"}-${todayIso(now)}.csv`;
}

// ---------------------------------------------------------------------- performance (P3)

export type PerfRange = "all" | "ytd" | "1y" | "6m" | "3m";

export const PERF_RANGES: { id: PerfRange; label: string }[] = [
  { id: "all", label: "Từ đầu sổ" },
  { id: "ytd", label: "Từ đầu năm" },
  { id: "1y", label: "1 năm" },
  { id: "6m", label: "6 tháng" },
  { id: "3m", label: "3 tháng" },
];

/** First day of a range (ISO, local time); `undefined` means from the first transaction. */
export function rangeStart(range: PerfRange, now: Date = new Date()): string | undefined {
  if (range === "all") return undefined;
  if (range === "ytd") return `${now.getFullYear()}-01-01`;
  const months = range === "1y" ? 12 : range === "6m" ? 6 : 3;
  const day = new Date(now.getFullYear(), now.getMonth() - months, now.getDate());
  // 31 March − 1 month is 3 March in JavaScript: keep the last day of the shorter month
  if (day.getDate() !== now.getDate()) day.setDate(0);
  return todayIso(day);
}

export interface MonthCell {
  pct: number | null;
  partial: boolean;
}

export interface YearRow {
  year: number;
  /** January … December; null where the range has no session. */
  months: (MonthCell | null)[];
  /** The months chained; partial when a month is partial or missing. */
  total: MonthCell;
}

/** Monthly returns as a year × month grid, oldest year first. */
export function monthGrid(months: MonthReturn[]): YearRow[] {
  const rows = new Map<number, YearRow>();
  for (const m of months) {
    const [year, month] = m.month.split("-").map(Number);
    let row = rows.get(year);
    if (!row) {
      row = { year, months: Array.from({ length: 12 }, () => null), total: { pct: null, partial: false } };
      rows.set(year, row);
    }
    row.months[month - 1] = { pct: m.return_pct ?? null, partial: m.partial };
  }
  for (const row of rows.values()) {
    const cells = row.months.filter((c): c is MonthCell => c !== null);
    const known = cells.filter((c) => c.pct !== null);
    const product = known.reduce((acc, c) => acc * (1 + (c.pct as number) / 100), 1);
    row.total = {
      pct: known.length ? Math.round((product - 1) * 10000) / 100 : null,
      partial: cells.length < 12 || cells.some((c) => c.partial || c.pct === null),
    };
  }
  return [...rows.values()].sort((a, b) => a.year - b.year);
}

/** VND decimal string → millions, for charts (one axis, one unit). */
export function toMillions(value: string | null | undefined): number | null {
  if (value === null || value === undefined) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n / 1e6 : null;
}
