"use client";

import { FormEvent, memo, useState } from "react";
import type { PriceEntry, WatchlistItem } from "@/core/types";
import type { PricePoint } from "@/core/prices";
import { errorMessage } from "@/core/api";
import { DASH, formatAge, formatPct, formatPrice } from "@/core/format";
import { useFlash } from "@/hooks/useFlash";
import { Sparkline } from "./Sparkline";

interface RowProps {
  ticker: string;
  entry: PriceEntry | undefined;
  points: PricePoint[] | undefined;
  /** Bumped whenever history changes so the memoized row re-renders. */
  historyLen: number;
  selected: boolean;
  held: boolean;
  onSelect: (t: string) => void;
  onRemove: (t: string) => void;
}

export const WatchlistRow = memo(function WatchlistRow({ ticker, entry, points, selected, held, onSelect, onRemove }: RowProps) {
  const price = entry?.price ?? null;
  const status = entry?.status ?? "pending";
  const flash = useFlash(price);
  const stale = status === "stale";
  const pending = price === null;
  const dcp = entry?.daily_change_percent ?? null;
  const baselinePending = !pending && (dcp === null || entry?.baseline_status === "pending");
  const dcpClass = dcp === null ? "text-muted" : dcp > 0 ? "text-up" : dcp < 0 ? "text-down" : "text-muted";

  return (
    <div
      role="row"
      data-testid={`watchlist-row-${ticker}`}
      data-status={status}
      data-flash={flash ?? "none"}
      aria-selected={selected}
      onClick={() => onSelect(ticker)}
      className={[
        "wl-row group grid cursor-pointer grid-cols-[minmax(52px,1fr)_auto_64px_84px_14px] items-center gap-2 border-b border-line/60 px-3 py-[5px] text-xs",
        selected ? "bg-ink-700/70 shadow-[inset_2px_0_0_#ecad0a]" : "hover:bg-ink-800",
        flash === "up" ? "flash-up" : flash === "down" ? "flash-down" : "",
        stale ? "opacity-55" : "",
      ].join(" ")}
    >
      <div className="flex min-w-0 flex-col leading-tight">
        <span className={`font-mono font-semibold tracking-wide ${selected ? "text-accent" : "text-text"}`}>
          {ticker}
          {held && <span className="ml-1 align-middle text-2xs text-primary" title="Open position">●</span>}
        </span>
        {stale && entry?.age_seconds !== null && entry?.age_seconds !== undefined ? (
          <span className="text-2xs text-muted" data-testid={`age-${ticker}`}>{formatAge(entry.age_seconds)}</span>
        ) : pending ? (
          <span className="text-2xs text-muted">awaiting price</span>
        ) : null}
      </div>
      <span
        data-testid={`price-${ticker}`}
        data-status={status}
        className={`text-right font-mono tabular-nums ${pending ? "text-muted" : "text-text"}`}
      >
        {pending ? DASH : formatPrice(price)}
      </span>
      <span
        data-testid={`change-${ticker}`}
        className={`text-right font-mono tabular-nums ${dcpClass}`}
        title={baselinePending ? "Previous close pending" : "Change vs previous close"}
      >
        {baselinePending ? (
          <span className="inline-flex items-center gap-1">
            {DASH}
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent/70" aria-label="baseline pending" />
          </span>
        ) : pending ? (
          DASH
        ) : (
          formatPct(dcp)
        )}
      </span>
      <Sparkline points={points} baseline={entry?.previous_close ?? null} />
      <button
        type="button"
        data-testid={`watchlist-remove-${ticker}`}
        aria-label={`Remove ${ticker} from watchlist`}
        onClick={(e) => {
          e.stopPropagation();
          onRemove(ticker);
        }}
        className="text-muted opacity-0 transition-opacity hover:text-down focus:opacity-100 group-hover:opacity-100"
      >
        ×
      </button>
    </div>
  );
});

interface Props {
  items: WatchlistItem[];
  prices: Record<string, PriceEntry>;
  history: Record<string, PricePoint[]>;
  heldTickers: Set<string>;
  selected: string | null;
  onSelect: (t: string) => void;
  onAdd: (t: string) => Promise<void>;
  onRemove: (t: string) => Promise<void>;
}

export function Watchlist({ items, prices, history, heldTickers, selected, onSelect, onAdd, onRemove }: Props) {
  const [input, setInput] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const t = input.trim();
    if (!t) {
      setError("Enter a ticker symbol, e.g. PYPL");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onAdd(t);
      setInput("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (t: string) => {
    setError(null);
    try {
      await onRemove(t);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  return (
    <section className="panel flex min-h-0 flex-col" aria-label="Watchlist" data-testid="watchlist">
      <header className="panel-header">
        <span>Watchlist</span>
        <span className="font-mono text-2xs text-muted">{items.length}</span>
      </header>
      <div className="grid grid-cols-[minmax(52px,1fr)_auto_64px_84px_14px] gap-2 border-b border-line px-3 py-1 text-2xs uppercase tracking-wider text-muted">
        <span>Sym</span>
        <span className="text-right">Last</span>
        <span className="text-right">Day</span>
        <span className="text-center">Trend</span>
        <span />
      </div>
      <div role="table" className="min-h-0 flex-1 overflow-y-auto">
        {items.length === 0 && <p className="px-3 py-4 text-xs text-muted">Your watchlist is empty. Add a ticker below.</p>}
        {items.map((w) => (
          <WatchlistRow
            key={w.ticker}
            ticker={w.ticker}
            entry={prices[w.ticker]}
            points={history[w.ticker]}
            historyLen={history[w.ticker]?.length ?? 0}
            selected={selected === w.ticker}
            held={heldTickers.has(w.ticker)}
            onSelect={onSelect}
            onRemove={remove}
          />
        ))}
      </div>
      <form onSubmit={submit} className="flex gap-1.5 border-t border-line p-2">
        <input
          data-testid="watchlist-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Add ticker…"
          aria-label="Ticker to add"
          maxLength={12}
          className="field min-w-0 flex-1 uppercase placeholder:normal-case"
        />
        <button data-testid="watchlist-add" type="submit" disabled={busy} className="btn-secondary px-3">
          {busy ? "…" : "Add"}
        </button>
      </form>
      {error && (
        <p data-testid="watchlist-error" role="alert" className="px-2 pb-2 text-2xs text-down">
          {error}
        </p>
      )}
    </section>
  );
}
