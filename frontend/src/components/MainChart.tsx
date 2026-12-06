"use client";

import { useMemo } from "react";
import type { PriceEntry } from "@/core/types";
import { toSecondSeries, type PricePoint } from "@/core/prices";
import { DASH, formatAge, formatPct, formatPrice } from "@/core/format";
import { TimeSeriesChart } from "./TimeSeriesChart";

interface Props {
  ticker: string | null;
  entry: PriceEntry | undefined;
  points: PricePoint[] | undefined;
  version: number;
}

export function MainChart({ ticker, entry, points, version }: Props) {
  const data = useMemo(
    () => toSecondSeries(points ?? []),
    // `points` is mutated in place; `version` signals new data.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [points, version, ticker],
  );
  const dcp = entry?.daily_change_percent ?? null;
  const up = dcp === null ? null : dcp >= 0;
  const color = up === false ? "#f0524f" : "#209dd7";
  return (
    <section className="panel flex min-h-0 flex-col" aria-label="Price chart" data-testid="main-chart">
      <header className="panel-header">
        <div className="flex items-baseline gap-3">
          <span className="font-mono text-sm font-bold tracking-wide text-accent" data-testid="main-chart-ticker">
            {ticker ?? DASH}
          </span>
          {ticker && (
            <>
              <span className="font-mono text-sm tabular-nums text-text">{formatPrice(entry?.price ?? null)}</span>
              <span className={`font-mono text-xs tabular-nums ${dcp === null ? "text-muted" : dcp >= 0 ? "text-up" : "text-down"}`}>
                {formatPct(dcp)}
              </span>
              {entry?.previous_close !== null && entry?.previous_close !== undefined && (
                <span className="hidden text-2xs normal-case tracking-normal text-muted xl:inline">prev close {formatPrice(entry.previous_close)}</span>
              )}
              {entry?.status === "stale" && (
                <span className="rounded-sm bg-accent/10 px-1 text-2xs normal-case tracking-normal text-accent">
                  stale · {formatAge(entry.age_seconds)}
                </span>
              )}
            </>
          )}
        </div>
        <span className="hidden text-2xs normal-case tracking-normal text-muted xl:inline">since page load</span>
      </header>
      <div className="relative min-h-0 flex-1">
        {ticker ? (
          <>
            <TimeSeriesChart seriesKey={ticker} data={data} version={version} color={color} precision={(entry?.price ?? 2) < 1 ? 4 : 2} />
            {data.length < 2 && (
              <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-xs text-muted">
                Collecting live prices for {ticker}…
              </div>
            )}
          </>
        ) : (
          <div className="flex h-full items-center justify-center text-xs text-muted">Select a ticker to chart it</div>
        )}
      </div>
    </section>
  );
}
