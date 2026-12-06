"use client";

import type { PositionValuation } from "@/core/valuation";
import { pnlSign } from "@/core/valuation";
import { DASH, formatDecimalString, formatMoney, formatPct, formatPrice, formatQty, formatSignedMoney } from "@/core/format";
import type { PriceStatus } from "@/core/types";

interface Props {
  positions: PositionValuation[];
  statusFor: (ticker: string) => PriceStatus | undefined;
  onSelect: (ticker: string) => void;
}

const SIGN_CLASS = { pos: "text-up", neg: "text-down", flat: "text-muted" } as const;

export function PositionsTable({ positions, statusFor, onSelect }: Props) {
  return (
    <section className="panel flex min-h-0 flex-col" aria-label="Positions">
      <header className="panel-header">
        <span>Positions</span>
        <span className="font-mono text-2xs text-muted">{positions.length}</span>
      </header>
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-collapse text-xs" data-testid="positions-table">
          <thead className="sticky top-0 bg-ink-850 text-2xs uppercase tracking-wider text-muted">
            <tr>
              <th className="px-3 py-1 text-left font-medium">Ticker</th>
              <th className="px-2 py-1 text-right font-medium">Qty</th>
              <th className="px-2 py-1 text-right font-medium">Avg cost</th>
              <th className="px-2 py-1 text-right font-medium">Last</th>
              <th className="px-2 py-1 text-right font-medium">Mkt value</th>
              <th className="px-2 py-1 text-right font-medium">Unrl P&amp;L</th>
              <th className="px-3 py-1 text-right font-medium">P&amp;L %</th>
            </tr>
          </thead>
          <tbody>
            {positions.length === 0 && (
              <tr>
                <td colSpan={7} className="px-3 py-4 text-center text-muted">
                  No open positions — place an order or ask the assistant.
                </td>
              </tr>
            )}
            {positions.map((p) => {
              const sign = pnlSign(p.unrealizedPnl);
              const status = statusFor(p.ticker);
              return (
                <tr
                  key={p.ticker}
                  data-testid={`position-row-${p.ticker}`}
                  onClick={() => onSelect(p.ticker)}
                  className={`cursor-pointer border-b border-line/50 font-mono tabular-nums hover:bg-ink-800 ${status === "stale" ? "opacity-60" : ""}`}
                >
                  <td className="px-3 py-1 text-left font-semibold text-text">{p.ticker}</td>
                  <td className="px-2 py-1 text-right" data-testid={`position-qty-${p.ticker}`}>{formatQty(p.quantity)}</td>
                  <td className="px-2 py-1 text-right text-muted">{formatDecimalString(p.avgCost.toString())}</td>
                  <td className="px-2 py-1 text-right">{p.price === null ? DASH : formatPrice(p.price)}</td>
                  <td className="px-2 py-1 text-right">{formatMoney(p.marketValue)}</td>
                  <td className={`px-2 py-1 text-right ${SIGN_CLASS[sign]}`}>{formatSignedMoney(p.unrealizedPnl)}</td>
                  <td className={`px-3 py-1 text-right ${SIGN_CLASS[sign]}`}>{formatPct(p.unrealizedPnlPct)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
