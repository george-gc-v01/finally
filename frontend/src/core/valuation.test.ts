import { describe, expect, it } from "vitest";
import { pnlSign, valuePortfolio, valuePosition } from "./valuation";
import type { Position } from "./types";

const pos = (o: Partial<Position> & Pick<Position, "ticker" | "quantity" | "cost_basis">): Position => ({
  avg_cost: "0",
  current_price: null,
  market_value: null,
  unrealized_pnl: null,
  unrealized_pnl_pct: null,
  ...o,
});

describe("valuation (PLAN §8)", () => {
  it("matches the fractional-share example", () => {
    const p = pos({ ticker: "X", quantity: 0.33333, cost_basis: "1.00", avg_cost: "3.000030000300" });
    const v = valuePortfolio(9.0, [p], () => 3.01);
    expect(v.marketValue).toBe(1.0);
    expect(v.unrealizedPnl).toBe(0.0);
    expect(v.totalValue).toBe(10.0);
    expect(v.positions[0].marketValue).toBe(1.0);
    expect(v.positions[0].unrealizedPnl).toBe(0.0);
    expect(v.positions[0].unrealizedPnlPct).toBe(0.3323);
    expect(v.complete).toBe(true);
  });

  it("uses the exact cost_basis string, not the rounded avg_cost", () => {
    // basis 100 over 3 shares: avg_cost string is rounded, basis is authoritative
    const p = pos({ ticker: "A", quantity: 3, cost_basis: "100", avg_cost: "33.333333333333" });
    const v = valuePosition(p, 33.333333333333);
    // 3 × 33.333333333333 = 99.999999999999 → P&L −0.000000000001 → $0.00, not derived from avg cost
    expect(v.unrealizedPnl).toBe(0);
    const v2 = valuePosition(pos({ ticker: "A", quantity: 3, cost_basis: "100.02", avg_cost: "33.34" }), 33.34);
    // 100.02 − 100.02 = 0 exactly
    expect(v2.unrealizedPnl).toBe(0);
    expect(v2.unrealizedPnlPct).toBe(0);
  });

  it("rounds totals half-up to cents (1.005 → 1.01)", () => {
    const p = pos({ ticker: "A", quantity: 1, cost_basis: "0" });
    const v = valuePortfolio(0, [p], () => 1.005);
    expect(v.totalValue).toBe(1.01);
    expect(v.marketValue).toBe(1.01);
  });

  it("sums unrounded position values before rounding", () => {
    // each position worth 0.004 → individually $0.00, together 0.008 → $0.01
    const a = pos({ ticker: "A", quantity: 0.001, cost_basis: "0" });
    const b = pos({ ticker: "B", quantity: 0.001, cost_basis: "0" });
    const v = valuePortfolio(0, [a, b], () => 4);
    expect(v.positions[0].marketValue).toBe(0);
    expect(v.marketValue).toBe(0.01);
  });

  it("never values a missing price as zero", () => {
    const a = pos({ ticker: "A", quantity: 1, cost_basis: "10" });
    const b = pos({ ticker: "B", quantity: 1, cost_basis: "10" });
    const v = valuePortfolio(100, [a, b], (t) => (t === "A" ? 12 : null));
    expect(v.complete).toBe(false);
    expect(v.totalValue).toBeNull();
    expect(v.marketValue).toBeNull();
    expect(v.unrealizedPnl).toBeNull();
    expect(v.positions[0].marketValue).toBe(12);
    expect(v.positions[1].marketValue).toBeNull();
    expect(v.positions[1].unrealizedPnlPct).toBeNull();
  });

  it("returns a null percentage for a zero basis", () => {
    const v = valuePosition(pos({ ticker: "A", quantity: 1, cost_basis: "0" }), 5);
    expect(v.unrealizedPnlPct).toBeNull();
    expect(v.unrealizedPnl).toBe(5);
  });

  it("computes losses and percentages half-up to 4dp", () => {
    const v = valuePosition(pos({ ticker: "A", quantity: 10, cost_basis: "1905.00" }), 191.74);
    expect(v.marketValue).toBe(1917.4);
    expect(v.unrealizedPnl).toBe(12.4);
    expect(v.unrealizedPnlPct).toBe(0.6509);
    const loss = valuePosition(pos({ ticker: "A", quantity: 2, cost_basis: "300" }), 140);
    expect(loss.unrealizedPnl).toBe(-20);
    expect(loss.unrealizedPnlPct).toBe(-6.6667);
  });

  it("empty portfolio totals equal cash", () => {
    const v = valuePortfolio(10000, [], () => null);
    expect(v.totalValue).toBe(10000);
    expect(v.unrealizedPnl).toBe(0);
  });

  it("pnlSign", () => {
    expect(pnlSign(1)).toBe("pos");
    expect(pnlSign(-0.01)).toBe("neg");
    expect(pnlSign(0)).toBe("flat");
    expect(pnlSign(null)).toBe("flat");
  });
});
