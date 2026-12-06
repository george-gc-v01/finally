// Pure price-map logic (PLAN.md §6 SSE, §10 Data Flow).
import type { PriceEntry, Portfolio, WatchlistItem } from "./types";

export type PriceMap = Record<string, PriceEntry>;

const PRICE_FIELDS = [
  "price",
  "previous_price",
  "change",
  "change_percent",
  "direction",
  "previous_close",
  "daily_change_percent",
  "source_timestamp",
  "received_at",
] as const;

/**
 * Replace the live price map with an SSE event's `prices`, except that a
 * known price is never replaced with null: if the incoming entry has no price
 * but the previous entry had one, the previous price fields are kept (status
 * and age still come from the event). Tickers absent from the event are
 * dropped — they have genuinely left the tracked set.
 */
export function mergeSnapshot(prev: PriceMap, incoming: Record<string, PriceEntry>): PriceMap {
  const next: PriceMap = {};
  for (const [ticker, entry] of Object.entries(incoming)) {
    const old = prev[ticker];
    if ((entry.price === null || entry.price === undefined) && old && old.price !== null && old.price !== undefined) {
      const kept: PriceEntry = { ...entry };
      for (const f of PRICE_FIELDS) {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        (kept as any)[f] = (old as any)[f];
      }
      next[ticker] = kept;
    } else {
      next[ticker] = entry;
    }
  }
  return next;
}

/**
 * Seed price entries from REST responses (initial load / refetch). REST values
 * fill tickers the map does not know yet, and never replace a known price with
 * null.
 */
export function seedFromRest(prev: PriceMap, watchlist: WatchlistItem[] | null, portfolio: Portfolio | null): PriceMap {
  const next: PriceMap = { ...prev };
  const put = (entry: PriceEntry) => {
    const old = next[entry.ticker];
    if (!old) {
      next[entry.ticker] = entry;
    } else if ((old.price === null || old.price === undefined) && entry.price !== null && entry.price !== undefined) {
      next[entry.ticker] = { ...old, ...entry };
    }
  };
  for (const w of watchlist ?? []) {
    put({
      ticker: w.ticker,
      price: w.price,
      previous_price: w.previous_price ?? null,
      previous_close: w.previous_close ?? null,
      daily_change_percent: w.daily_change_percent ?? null,
      direction: w.direction ?? null,
      status: w.status,
      age_seconds: w.age_seconds ?? null,
    });
  }
  for (const p of portfolio?.positions ?? []) {
    put({ ticker: p.ticker, price: p.current_price, status: p.price_status ?? (p.current_price === null ? "pending" : "live") });
  }
  return next;
}

export interface PricePoint {
  /** Client-side receive time, Unix seconds. */
  t: number;
  price: number;
}

export type PriceHistory = Record<string, PricePoint[]>;

export const MAX_HISTORY_POINTS = 4000;

/**
 * Append the event's prices to the per-ticker history (mutates and returns
 * the same object for efficiency). A point is added only when the price
 * differs from the last recorded one, so repeated snapshots do not bloat it.
 */
export function appendHistory(history: PriceHistory, prices: PriceMap, t: number): PriceHistory {
  for (const [ticker, entry] of Object.entries(prices)) {
    if (entry.price === null || entry.price === undefined || !Number.isFinite(entry.price)) continue;
    let arr = history[ticker];
    if (!arr) {
      arr = [];
      history[ticker] = arr;
    }
    const last = arr[arr.length - 1];
    if (last && last.price === entry.price) continue;
    arr.push({ t, price: entry.price });
    if (arr.length > MAX_HISTORY_POINTS) arr.splice(0, arr.length - MAX_HISTORY_POINTS);
  }
  return history;
}

/** Collapse points to one per whole second (last wins), strictly ascending — what Lightweight Charts needs. */
export function toSecondSeries(points: PricePoint[]): { time: number; value: number }[] {
  const out: { time: number; value: number }[] = [];
  for (const p of points) {
    const time = Math.floor(p.t);
    const last = out[out.length - 1];
    if (last && last.time === time) last.value = p.price;
    else if (!last || time > last.time) out.push({ time, value: p.price });
  }
  return out;
}

/** True when the entry has a usable known price. */
export function hasPrice(e: PriceEntry | undefined): e is PriceEntry & { price: number } {
  return !!e && e.price !== null && e.price !== undefined && Number.isFinite(e.price);
}
