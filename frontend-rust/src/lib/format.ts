// Vietnamese display formats. Money values arrive as decimal strings in VND (`DecimalStr`).
// The rules mirror the backend (`agent/numbers.py`) so the UI and the agent's reports agree.
import type { SourceRef } from "./sources";
import type { Unit } from "../ipc/generated/contracts";
import { formatDecimal, integerDigits } from "./decimal";

export const MISSING = "Chưa có dữ liệu";

/** `138.855 tỷ đồng`, `512,3 triệu đồng`, `9.500 đồng`. */
export function formatMoney(value: string): string {
  const digits = integerDigits(value);
  if (digits >= 10) {
    const decimals = digits <= 11 ? 2 : digits <= 13 ? 1 : 0;
    return `${formatDecimal(value, decimals, 9)} tỷ đồng`;
  }
  if (digits >= 7) return `${formatDecimal(value, 1, 6)} triệu đồng`;
  return `${formatDecimal(value, 0)} đồng`;
}

/** A value with its unit, or `null` when missing (callers show {@link MISSING}). */
export function formatValue(value: string | null | undefined, unit: Unit): string | null {
  if (value == null) return null;
  switch (unit) {
    case "VND":
      return formatMoney(value);
    case "VND/share":
      return `${formatDecimal(value, 0)} đồng/cp`;
    case "shares":
      return `${formatDecimal(value, 0)} cp`;
    case "ratio":
      return `${formatDecimal(value, 2, -2)}%`;
    case "percent":
      return `${formatDecimal(value, 2)}%`;
    case "times":
      return `${formatDecimal(value, 2)} lần`;
    case "days":
      return `${formatDecimal(value, 1)} ngày`;
  }
}

/** Share price in VND without the unit (`40.000`). */
export function formatPrice(value: string): string {
  return formatDecimal(value, 0) ?? value;
}

export type MoneyScale = "ty" | "trieu";

export const MONEY_SCALE_LABEL: Record<MoneyScale, string> = {
  ty: "tỷ đồng",
  trieu: "triệu đồng",
};

/** Number only, in a fixed unit for table columns (`156.116,3`). */
export function formatInScale(value: string, scale: MoneyScale, decimals = 1): string {
  return formatDecimal(value, decimals, scale === "ty" ? 9 : 6) ?? value;
}

/** Table cell for a fact/metric value: money in the table's scale, others with their unit. */
export function formatCell(value: string | null, unit: Unit, scale: MoneyScale): string | null {
  if (value == null) return null;
  if (unit === "VND") return formatInScale(value, scale);
  return formatValue(value, unit);
}

/** Signed percentage from a float (`+1,25%`, `-0,40%`). */
export function formatChangePct(value: number | null | undefined): string | null {
  if (value == null || !Number.isFinite(value)) return null;
  const sign = value > 0 ? "+" : value < 0 ? "-" : "";
  return `${sign}${Math.abs(value).toFixed(2).replace(".", ",")}%`;
}

/** Plain number with VN grouping from a float (axis ticks, tooltips of charts). */
export function formatNumber(value: number, decimals = 0): string {
  return value.toLocaleString("vi-VN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

const pad = (n: number) => String(n).padStart(2, "0");

/** `2026-12-17` → `17/12/2026`. */
export function formatDate(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return match ? `${match[3]}/${match[2]}/${match[1]}` : iso;
}

/** ISO date-time → local `17/12/2026 09:30`. */
export function formatDateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${pad(date.getDate())}/${pad(date.getMonth() + 1)}/${date.getFullYear()} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const PERIOD_RE = /^(\d{4})(Q[1-4]|H[12]|9M|FY)$/;

/** `2025Q3` → `Q3/2025`, `2025FY` → `Năm 2025`, `2025H1` → `6T/2025`, `20259M` → `9T/2025`. */
export function periodLabel(period: string): string {
  const match = PERIOD_RE.exec(period);
  if (!match) return period;
  const [, year, kind] = match;
  if (kind === "FY") return `Năm ${year}`;
  if (kind === "9M") return `9T/${year}`;
  if (kind === "H1") return `6T/${year}`;
  if (kind === "H2") return `6T cuối/${year}`;
  return `${kind}/${year}`;
}

/** Sort key: later period end first when sorted descending; same end → the longer span. */
export function periodOrder(period: string): number {
  const match = PERIOD_RE.exec(period);
  if (!match) return 0;
  const year = Number(match[1]);
  const kind = match[2];
  const ends: Record<string, number> = { FY: 12, "9M": 9, H1: 6, H2: 12 };
  const spans: Record<string, number> = { FY: 12, "9M": 9, H1: 6, H2: 6 };
  const end = ends[kind] ?? 3 * Number(kind.slice(1));
  const span = spans[kind] ?? 3;
  return year * 10_000 + end * 100 + span;
}

export function isQuarter(period: string): boolean {
  return /Q[1-4]$/.test(period);
}

export function isAnnual(period: string): boolean {
  return period.endsWith("FY");
}

/** Short citation line for a source (file + period + page/cell, API, or formula). */
export function sourceLabel(source: SourceRef): string {
  switch (source.kind) {
    case "document": {
      const parts = [source.file_name];
      if (source.period) parts.push(periodLabel(source.period));
      parts.push(
        source.printed_page && source.printed_page !== String(source.page)
          ? `tr. ${source.page} (in: ${source.printed_page})`
          : `tr. ${source.page}`,
      );
      if (source.cell) parts.push(source.cell);
      return parts.join(" · ");
    }
    case "api":
      return [
        `API ${source.provider}/${source.dataset}`,
        source.upstream && `nguồn ${source.upstream}`,
        `lấy lúc ${formatDateTime(source.fetched_at)}`,
      ]
        .filter(Boolean)
        .join(" · ");
    case "computed":
      return `Tính toán: ${source.description ?? source.formula_id}`;
  }
}

export function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${formatNumber(bytes / (1024 * 1024), 1)} MB`;
  if (bytes >= 1024) return `${formatNumber(bytes / 1024, 0)} KB`;
  return `${bytes} B`;
}
