import Decimal from "decimal.js-light";
import { dec } from "./valuation";

export const DASH = "—";

function groupDigits(intPart: string): string {
  return intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** Format a decimal string with grouping, assuming it is already rounded. */
function grouped(fixed: string): string {
  const neg = fixed.startsWith("-");
  const body = neg ? fixed.slice(1) : fixed;
  const [i, f] = body.split(".");
  return `${neg ? "-" : ""}${groupDigits(i)}${f !== undefined ? "." + f : ""}`;
}

/** $1,234.56 — half-up rounding to cents. */
export function formatMoney(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  const fixed = dec(value).toFixed(2, Decimal.ROUND_HALF_UP);
  const s = grouped(fixed);
  return s.startsWith("-") ? `-$${s.slice(1)}` : `$${s}`;
}

/** Signed money: +$12.40 / -$3.10 / $0.00. */
export function formatSignedMoney(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  const m = formatMoney(value);
  if (value > 0 && dec(value).toFixed(2, Decimal.ROUND_HALF_UP) !== "0.00") return `+${m}`;
  return m === "-$0.00" ? "$0.00" : m;
}

/** Unit price: 2dp at or above $1, 4dp below. No currency symbol. */
export function formatPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  const dp = Math.abs(value) < 1 ? 4 : 2;
  return grouped(dec(value).toFixed(dp, Decimal.ROUND_HALF_UP));
}

/** Decimal string (e.g. avg_cost) to 2dp for display. */
export function formatDecimalString(value: string | null | undefined, dp = 2): string {
  if (value === null || value === undefined) return DASH;
  try {
    return grouped(dec(value).toFixed(dp, Decimal.ROUND_HALF_UP));
  } catch {
    return DASH;
  }
}

/** +0.7509% style, half-up to `dp` places (default 2 for compact display). */
export function formatPct(value: number | null | undefined, dp = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  const fixed = dec(value).toFixed(dp, Decimal.ROUND_HALF_UP);
  const zero = Number(fixed) === 0;
  const body = zero ? fixed.replace("-", "") : fixed;
  return `${!zero && value > 0 ? "+" : ""}${body}%`;
}

/** Quantity with up to 5 decimals, trailing zeros trimmed. */
export function formatQty(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return DASH;
  const fixed = dec(value).toFixed(5, Decimal.ROUND_HALF_UP);
  const trimmed = fixed.includes(".") ? fixed.replace(/0+$/, "").replace(/\.$/, "") : fixed;
  return grouped(trimmed);
}

/** "3s ago", "2m ago", "1h ago", "3d ago". */
export function formatAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "";
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function providerLabel(name: string | null | undefined): string {
  switch ((name ?? "").toLowerCase()) {
    case "simulator":
      return "Simulator";
    case "yahoo":
      return "Yahoo";
    case "massive":
      return "Massive";
    case "":
      return DASH;
    default:
      return name as string;
  }
}

export function marketLabel(state: string | null | undefined, session: string | null | undefined): string {
  if (!state) return DASH;
  if (state !== "open") return "Market closed";
  switch (session) {
    case "pre":
      return "Pre-market";
    case "post":
      return "After hours";
    default:
      return "Market open";
  }
}

/** Normalize user ticker input the way the backend does, for local display/keys. */
export function normalizeTicker(input: string): string {
  return input.trim().toUpperCase().replace(/-/g, ".");
}
