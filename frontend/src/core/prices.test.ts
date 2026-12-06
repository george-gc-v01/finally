import { describe, expect, it } from "vitest";
import { appendHistory, mergeSnapshot, seedFromRest, toSecondSeries, type PriceHistory } from "./prices";
import type { PriceEntry } from "./types";

const live = (ticker: string, price: number, extra: Partial<PriceEntry> = {}): PriceEntry => ({ ticker, price, status: "live", ...extra });

describe("mergeSnapshot", () => {
  it("replaces the map with the event's prices", () => {
    const next = mergeSnapshot({ A: live("A", 1) }, { A: live("A", 2), B: live("B", 3) });
    expect(next.A.price).toBe(2);
    expect(next.B.price).toBe(3);
  });

  it("never replaces a known price with null", () => {
    const prev = { A: live("A", 190.5, { daily_change_percent: 0.75, previous_close: 189 }) };
    const next = mergeSnapshot(prev, { A: { ticker: "A", price: null, status: "pending" } });
    expect(next.A.price).toBe(190.5);
    expect(next.A.daily_change_percent).toBe(0.75);
    expect(next.A.status).toBe("pending");
  });

  it("drops tickers that left the tracked set", () => {
    const next = mergeSnapshot({ A: live("A", 1), B: live("B", 2) }, { A: live("A", 1) });
    expect(Object.keys(next)).toEqual(["A"]);
  });

  it("keeps pending tickers that have never had a price", () => {
    const next = mergeSnapshot({}, { P: { ticker: "P", price: null, status: "pending" } });
    expect(next.P.price).toBeNull();
  });
});

describe("seedFromRest", () => {
  it("fills unknown tickers but never overwrites a known price with null", () => {
    const prev = { A: live("A", 5) };
    const next = seedFromRest(prev, [{ ticker: "A", price: null, status: "pending" }, { ticker: "B", price: 7, status: "live" }], null);
    expect(next.A.price).toBe(5);
    expect(next.B.price).toBe(7);
  });

  it("seeds held tickers from portfolio current_price", () => {
    const next = seedFromRest({}, null, {
      cash_balance: 0,
      total_value: null,
      market_value: null,
      unrealized_pnl: null,
      valuation_complete: true,
      positions: [
        { ticker: "Z", quantity: 1, cost_basis: "1", avg_cost: "1", current_price: 2, market_value: 2, unrealized_pnl: 1, unrealized_pnl_pct: 100 },
      ],
    });
    expect(next.Z.price).toBe(2);
  });
});

describe("price history", () => {
  it("appends only when the price changes", () => {
    const h: PriceHistory = {};
    appendHistory(h, { A: live("A", 1) }, 100);
    appendHistory(h, { A: live("A", 1) }, 100.5);
    appendHistory(h, { A: live("A", 2) }, 101);
    appendHistory(h, { A: { ticker: "A", price: null, status: "pending" } }, 102);
    expect(h.A.map((p) => p.price)).toEqual([1, 2]);
  });

  it("collapses to strictly ascending whole seconds (last wins)", () => {
    const s = toSecondSeries([
      { t: 100.1, price: 1 },
      { t: 100.6, price: 2 },
      { t: 101.2, price: 3 },
    ]);
    expect(s).toEqual([
      { time: 100, value: 2 },
      { time: 101, value: 3 },
    ]);
  });
});
