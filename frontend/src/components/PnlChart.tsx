"use client";

import { useMemo } from "react";
import type { HistoryPoint } from "@/core/types";
import { formatMoney } from "@/core/format";
import { TimeSeriesChart, type SeriesPoint } from "./TimeSeriesChart";

/** Convert history (ordered by recorded_at) to strictly ascending one-per-second points. */
export function historyToSeries(history: HistoryPoint[]): SeriesPoint[] {
  const out: SeriesPoint[] = [];
  for (const h of history) {
    const ms = Date.parse(h.recorded_at);
    if (!Number.isFinite(ms) || !Number.isFinite(h.total_value)) continue;
    const time = Math.floor(ms / 1000);
    const last = out[out.length - 1];
    if (last && last.time === time) last.value = h.total_value;
    else if (!last || time > last.time) out.push({ time, value: h.total_value });
  }
  return out;
}

export function PnlChart({ history }: { history: HistoryPoint[] }) {
  const data = useMemo(() => historyToSeries(history), [history]);
  const first = data[0]?.value ?? null;
  const last = data[data.length - 1]?.value ?? null;
  const delta = first !== null && last !== null ? last - first : null;
  const color = delta !== null && delta < 0 ? "#f0524f" : "#2fbf71";
  return (
    <section className="panel flex min-h-0 flex-col" aria-label="Portfolio value chart">
      <header className="panel-header">
        <span>Portfolio value</span>
        <span className="font-mono text-2xs normal-case tracking-normal text-muted">
          {last !== null ? formatMoney(last) : "no snapshots yet"} · 24h
        </span>
      </header>
      <div className="relative min-h-0 flex-1" data-testid="pnl-chart" data-points={data.length}>
        <TimeSeriesChart seriesKey="pnl" data={data} color={color} />
        {data.length === 0 && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-xs text-muted">
            Waiting for the first snapshot…
          </div>
        )}
      </div>
    </section>
  );
}
