// Live portfolio valuation using exact decimal arithmetic (PLAN.md §8
// "Portfolio Valuation and History"). Mirrors the backend formulas:
//   market value   = Σ(quantity × price)
//   total value    = cash + market value
//   unrealized P&L = Σ(quantity × price − cost_basis)
//   P&L %          = (quantity × price − cost_basis) / cost_basis × 100
// Unrounded position values are summed before rounding totals to cents
// half-up. Percentages are rounded half-up to 4 places. A missing price is
// never valued as zero.
import Decimal from "decimal.js-light";
import type { Position } from "./types";

const D = Decimal.clone({ precision: 60, rounding: Decimal.ROUND_HALF_UP });

/** Parse a JS number the way Python's Decimal(str(x)) does (shortest repr). */
export function dec(value: number | string): Decimal {
  return new D(typeof value === "number" ? String(value) : value);
}

export function roundCents(value: Decimal): Decimal {
  return value.toDecimalPlaces(2, Decimal.ROUND_HALF_UP);
}

export function roundPct(value: Decimal): Decimal {
  return value.toDecimalPlaces(4, Decimal.ROUND_HALF_UP);
}

export interface PositionValuation {
  ticker: string;
  quantity: number;
  costBasis: Decimal;
  /** Average cost as transmitted (display only — never used for P&L). */
  avgCost: Decimal;
  price: number | null;
  /** Cent-rounded market value, or null when the price is unknown. */
  marketValue: number | null;
  /** Cent-rounded unrealized P&L, or null when the price is unknown. */
  unrealizedPnl: number | null;
  /** P&L % rounded to 4dp; null when price unknown or basis is zero. */
  unrealizedPnlPct: number | null;
  /** Unrounded market value, for exact portfolio sums and treemap weights. */
  exactMarketValue: Decimal | null;
}

export interface PortfolioValuation {
  cash: number;
  positions: PositionValuation[];
  marketValue: number | null;
  totalValue: number | null;
  unrealizedPnl: number | null;
  complete: boolean;
}

export function valuePosition(pos: Position, price: number | null | undefined): PositionValuation {
  const costBasis = dec(pos.cost_basis);
  const avgCost = dec(pos.avg_cost);
  const base = { ticker: pos.ticker, quantity: pos.quantity, costBasis, avgCost };
  if (price === null || price === undefined || !Number.isFinite(price)) {
    return {
      ...base,
      price: null,
      marketValue: null,
      unrealizedPnl: null,
      unrealizedPnlPct: null,
      exactMarketValue: null,
    };
  }
  const mv = dec(pos.quantity).times(dec(price));
  const pnl = mv.minus(costBasis);
  const pct = costBasis.isZero() ? null : roundPct(pnl.dividedBy(costBasis).times(100)).toNumber();
  return {
    ...base,
    price,
    marketValue: roundCents(mv).toNumber(),
    unrealizedPnl: roundCents(pnl).toNumber(),
    unrealizedPnlPct: pct,
    exactMarketValue: mv,
  };
}

/**
 * Value the portfolio from positions × prices. `priceFor` returns the latest
 * known price for a ticker (or null/undefined when unknown).
 */
export function valuePortfolio(
  cash: number,
  positions: Position[],
  priceFor: (ticker: string) => number | null | undefined,
): PortfolioValuation {
  const valued = positions.map((p) => valuePosition(p, priceFor(p.ticker)));
  const complete = valued.every((v) => v.exactMarketValue !== null);
  if (!complete) {
    return { cash, positions: valued, marketValue: null, totalValue: null, unrealizedPnl: null, complete };
  }
  let mv = new D(0);
  let pnl = new D(0);
  for (const v of valued) {
    mv = mv.plus(v.exactMarketValue as Decimal);
    pnl = pnl.plus((v.exactMarketValue as Decimal).minus(v.costBasis));
  }
  return {
    cash,
    positions: valued,
    marketValue: roundCents(mv).toNumber(),
    totalValue: roundCents(dec(cash).plus(mv)).toNumber(),
    unrealizedPnl: roundCents(pnl).toNumber(),
    complete,
  };
}

/** Sign class used by the heatmap and P&L colouring, from the cent-rounded P&L. */
export function pnlSign(pnl: number | null): "pos" | "neg" | "flat" {
  if (pnl === null || pnl === 0) return "flat";
  return pnl > 0 ? "pos" : "neg";
}
