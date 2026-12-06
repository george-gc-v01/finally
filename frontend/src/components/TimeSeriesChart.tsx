"use client";

import { useEffect, useRef } from "react";
import type { IChartApi, ISeriesApi, UTCTimestamp } from "lightweight-charts";

export interface SeriesPoint {
  time: number; // Unix seconds, strictly ascending
  value: number;
}

interface Props {
  /** Changing the key resets the series (e.g. a different ticker). */
  seriesKey: string;
  data: SeriesPoint[];
  /** Bump to signal that `data` changed when the array is mutated in place. */
  version?: number;
  color?: string;
  /** Price precision for the axis. */
  precision?: number;
  className?: string;
}

/**
 * Lightweight Charts (v5) area chart. The chart is created once per mount
 * (client-only, loaded with a dynamic import) and fed incrementally with
 * series.update() while data only appends; it falls back to setData() when
 * the key changes or history is rewritten.
 */
export function TimeSeriesChart({ seriesKey, data, version, color = "#209dd7", precision = 2, className }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Area"> | null>(null);
  const stateRef = useRef<{ key: string | null; first: number | null; last: number | null }>({ key: null, first: null, last: null });
  const latest = useRef({ seriesKey, data });
  latest.current = { seriesKey, data };

  const sync = () => {
    const series = seriesRef.current;
    if (!series) return;
    const { seriesKey: key, data: pts } = latest.current;
    const st = stateRef.current;
    const toLw = (p: SeriesPoint) => ({ time: p.time as UTCTimestamp, value: p.value });
    const rewrite = key !== st.key || pts.length === 0 || st.first === null || pts[0].time !== st.first || (st.last !== null && pts[pts.length - 1].time < st.last);
    if (rewrite) {
      series.setData(pts.map(toLw));
      chartRef.current?.timeScale().fitContent();
    } else {
      for (const p of pts) {
        if (st.last === null || p.time >= st.last) series.update(toLw(p));
      }
      // Keep the whole "since page load" history in view.
      chartRef.current?.timeScale().fitContent();
    }
    st.key = key;
    st.first = pts.length ? pts[0].time : null;
    st.last = pts.length ? pts[pts.length - 1].time : null;
  };

  useEffect(() => {
    let cancelled = false;
    let chart: IChartApi | null = null;
    void import("lightweight-charts").then(({ createChart, AreaSeries, ColorType, LineStyle }) => {
      if (cancelled || !containerRef.current) return;
      chart = createChart(containerRef.current, {
        autoSize: true,
        layout: {
          background: { type: ColorType.Solid, color: "transparent" },
          textColor: "#7d8590",
          fontFamily: '"JetBrains Mono", ui-monospace, Menlo, Consolas, monospace',
          fontSize: 10,
        },
        grid: {
          vertLines: { color: "rgba(38, 45, 54, 0.6)", style: LineStyle.Dotted },
          horzLines: { color: "rgba(38, 45, 54, 0.6)", style: LineStyle.Dotted },
        },
        rightPriceScale: { borderColor: "#262d36" },
        timeScale: { borderColor: "#262d36", timeVisible: true, secondsVisible: true },
        crosshair: {
          vertLine: { color: "#3a434f", labelBackgroundColor: "#1f2630" },
          horzLine: { color: "#3a434f", labelBackgroundColor: "#1f2630" },
        },
      });
      seriesRef.current = chart.addSeries(AreaSeries, {
        lineColor: color,
        topColor: `${color}55`,
        bottomColor: `${color}05`,
        lineWidth: 2,
        priceFormat: { type: "price", precision, minMove: 1 / 10 ** precision },
      });
      chartRef.current = chart;
      stateRef.current = { key: null, first: null, last: null };
      sync();
    });
    return () => {
      cancelled = true;
      chart?.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    seriesRef.current?.applyOptions({ lineColor: color, topColor: `${color}55`, bottomColor: `${color}05` });
  }, [color]);

  useEffect(() => {
    sync();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seriesKey, data, version]);

  return <div ref={containerRef} className={className ?? "h-full w-full"} />;
}
