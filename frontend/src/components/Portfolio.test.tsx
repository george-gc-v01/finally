import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PositionsTable } from "./PositionsTable";
import { Heatmap } from "./Heatmap";
import { valuePortfolio } from "@/core/valuation";
import type { Position } from "@/core/types";
import { historyToSeries } from "./PnlChart";

const positions: Position[] = [
  { ticker: "AAPL", quantity: 10, cost_basis: "1905.00", avg_cost: "190.500000000000", current_price: 191.74, market_value: 1917.4, unrealized_pnl: 12.4, unrealized_pnl_pct: 0.6509 },
  { ticker: "TSLA", quantity: 2, cost_basis: "500", avg_cost: "250.000000000000", current_price: 240, market_value: 480, unrealized_pnl: -20, unrealized_pnl_pct: -4 },
  { ticker: "X", quantity: 0.33333, cost_basis: "1.00", avg_cost: "3.000030000300", current_price: 3.01, market_value: 1, unrealized_pnl: 0, unrealized_pnl_pct: 0.3323 },
];

describe("PositionsTable", () => {
  it("renders live-recomputed values", () => {
    const prices: Record<string, number> = { AAPL: 191.74, TSLA: 240, X: 3.01 };
    const v = valuePortfolio(8095, positions, (t) => prices[t]);
    render(<PositionsTable positions={v.positions} statusFor={() => "live"} onSelect={vi.fn()} />);
    const aapl = screen.getByTestId("position-row-AAPL");
    expect(aapl).toHaveTextContent("190.50");
    expect(aapl).toHaveTextContent("191.74");
    expect(aapl).toHaveTextContent("$1,917.40");
    expect(aapl).toHaveTextContent("+$12.40");
    expect(aapl).toHaveTextContent("+0.65%");
    expect(screen.getByTestId("position-row-TSLA")).toHaveTextContent("-$20.00");
    const x = screen.getByTestId("position-row-X");
    expect(x).toHaveTextContent("0.33333");
    expect(x).toHaveTextContent("3.00"); // avg cost from the decimal string
    expect(x).toHaveTextContent("$1.00");
    expect(x).toHaveTextContent("$0.00");
    expect(x).toHaveTextContent("+0.33%");
  });

  it("shows dashes for unknown prices", () => {
    const v = valuePortfolio(0, positions.slice(0, 1), () => null);
    render(<PositionsTable positions={v.positions} statusFor={() => "pending"} onSelect={vi.fn()} />);
    expect(screen.getByTestId("position-row-AAPL")).toHaveTextContent("—");
  });

  it("shows an empty state", () => {
    render(<PositionsTable positions={[]} statusFor={() => undefined} onSelect={vi.fn()} />);
    expect(screen.getByText(/No open positions/)).toBeInTheDocument();
  });
});

describe("Heatmap", () => {
  it("renders one cell per position coloured by P&L sign", () => {
    const prices: Record<string, number> = { AAPL: 191.74, TSLA: 240, X: 3.01 };
    const v = valuePortfolio(0, positions, (t) => prices[t]);
    render(<Heatmap positions={v.positions} onSelect={vi.fn()} />);
    expect(screen.getByTestId("heatmap-cell-AAPL").dataset.pnl).toBe("pos");
    expect(screen.getByTestId("heatmap-cell-TSLA").dataset.pnl).toBe("neg");
    expect(screen.getByTestId("heatmap-cell-X").dataset.pnl).toBe("flat");
    // Largest weight gets the largest cell
    const area = (id: string) => {
      const s = screen.getByTestId(id).style;
      return parseFloat(s.width) * parseFloat(s.height);
    };
    expect(area("heatmap-cell-AAPL")).toBeGreaterThan(area("heatmap-cell-TSLA"));
  });
});

describe("historyToSeries", () => {
  it("produces strictly ascending one-per-second points", () => {
    const s = historyToSeries([
      { total_value: 10000, recorded_at: "2026-11-24T10:00:00Z" },
      { total_value: 10010, recorded_at: "2026-11-24T10:00:00.500Z" },
      { total_value: 10020, recorded_at: "2026-11-24T10:00:30Z" },
    ]);
    expect(s).toHaveLength(2);
    expect(s[0].value).toBe(10010);
    expect(s[1].time - s[0].time).toBe(30);
  });
});
