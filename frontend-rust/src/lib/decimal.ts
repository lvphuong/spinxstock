// Exact formatting of `DecimalStr` values (money in VND can exceed 2^53, so no float on the way).

export interface ParsedDecimal {
  negative: boolean;
  /** All digits, without the decimal point. */
  digits: bigint;
  /** Number of digits after the decimal point. */
  scale: number;
}

const DECIMAL_RE = /^(-)?(\d+)(?:\.(\d+))?$/;

export function parseDecimal(value: string): ParsedDecimal | null {
  const match = DECIMAL_RE.exec(value.trim());
  if (!match) return null;
  const fraction = match[3] ?? "";
  return {
    negative: match[1] === "-",
    digits: BigInt(match[2] + fraction),
    scale: fraction.length,
  };
}

const TEN = BigInt(10);

function pow10(exp: number): bigint {
  let out = BigInt(1);
  for (let i = 0; i < exp; i++) out *= TEN;
  return out;
}

/** `value / 10^shift`, rounded half away from zero to `decimals` places, as a fixed-point
 * integer (value × 10^decimals). Same rounding as Python's ROUND_HALF_UP. */
export function scaledInteger(value: ParsedDecimal, shift: number, decimals: number): bigint {
  const exp = decimals - shift - value.scale; // result = digits × 10^exp
  if (exp >= 0) return value.digits * pow10(exp);
  const divisor = pow10(-exp);
  return (value.digits + divisor / BigInt(2)) / divisor;
}

/** Vietnamese grouping: `1.234.567,89`. */
export function groupVn(fixed: bigint, decimals: number, negative: boolean): string {
  const text = fixed.toString().padStart(decimals + 1, "0");
  const intPart = decimals > 0 ? text.slice(0, -decimals) : text;
  const frac = decimals > 0 ? text.slice(-decimals) : "";
  const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  const sign = negative && fixed !== BigInt(0) ? "-" : "";
  return frac ? `${sign}${grouped},${frac}` : `${sign}${grouped}`;
}

/** Format a decimal string divided by 10^shift with `decimals` places, VN style. */
export function formatDecimal(value: string, decimals: number, shift = 0): string | null {
  const parsed = parseDecimal(value);
  if (!parsed) return null;
  return groupVn(scaledInteger(parsed, shift, decimals), decimals, parsed.negative);
}

/** Magnitude of the integer part (number of digits), to choose a display unit. */
export function integerDigits(value: string): number {
  const parsed = parseDecimal(value);
  if (!parsed) return 0;
  const intDigits = parsed.digits.toString().length - parsed.scale;
  return parsed.digits === BigInt(0) ? 0 : Math.max(intDigits, 0);
}

/** For charts only (pixel positions): the nearest float. */
export function toNumber(value: string | null | undefined): number | null {
  if (value == null) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
