"use client";

import { useMemo } from "react";
import type { PositionValuation } from "@/core/valuation";
import { pnlSign } from "@/core/valuation";
import { squarify } from "@/core/treemap";
import { formatMoney, formatPct } from "@/core/format";

interface Props {
  positions: PositionValuation[];
  onSelect: (ticker: string) => void;
}

/** Colour intensity saturates at ±5% P&L. */
function cellColor(pct: number | null, sign: "pos" | "neg" | "flat"): string {
  if (sign === "flat" || pct === null) return "rgba(58, 67, 79, 0.55)";
  const k = Math.min(Math.abs(pct) / 5, 1);
  const alpha = 0.25 + 0.6 * k;
  return sign === "pos" ? `rgba(47, 191, 113, ${alpha.toFixed(3)})` : `rgba(240, 82, 79, ${alpha.toFixed(3)})`;
}

export function Heatmap({ positions, onSelect }: Props) {
  const rects = useMemo(() => {
    const inputs = positions.map((p) => ({
      // Size by market value; fall back to cost basis while a price is unknown.
      value: p.exactMarketValue !== null ? Number(p.exactMarketValue.toString()) : Number(p.costBasis.toString()),
      item: p,
    }));
    return squarify(inputs);
  }, [positions]);

  return (
    <section className="panel flex min-h-0 flex-col" aria-label="Portfolio heatmap">
      <header className="panel-header">
        <span>Heatmap</span>
        <span className="hidden text-2xs normal-case tracking-normal text-muted xl:inline">size = weight · colour = P&amp;L</span>
      </header>
      <div className="relative min-h-0 flex-1 p-1" data-testid="heatmap">
        {rects.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-muted">No positions</div>
        ) : (
          <div className="relative h-full w-full">
            {rects.map(({ item: p, x, y, w, h }) => {
              const sign = pnlSign(p.unrealizedPnl);
              const small = w < 12 || h < 14;
              return (
                <button
                  type="button"
                  key={p.ticker}
                  data-testid={`heatmap-cell-${p.ticker}`}
                  data-pnl={sign}
                  onClick={() => onSelect(p.ticker)}
                  title={`${p.ticker}  ${formatMoney(p.marketValue)}  ${formatPct(p.unrealizedPnlPct)}`}
                  className="absolute overflow-hidden border border-ink-900 text-left transition-[background-color] duration-500 hover:brightness-125"
                  style={{
                    left: `${x}%`,
                    top: `${y}%`,
                    width: `${w}%`,
                    height: `${h}%`,
                    backgroundColor: cellColor(p.unrealizedPnlPct, sign),
                  }}
                >
                  <span className="flex h-full flex-col justify-center px-1.5 leading-tight">
                    <span className={`font-mono font-bold text-white ${small ? "text-2xs" : "text-xs"}`}>{p.ticker}</span>
                    {!small && <span className="font-mono text-2xs text-white/80">{formatPct(p.unrealizedPnlPct)}</span>}
                  </span>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
