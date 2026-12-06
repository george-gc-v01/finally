"use client";

import { FormEvent, useEffect, useState } from "react";
import { errorMessage } from "@/core/api";
import { formatMoney, formatPrice, formatQty } from "@/core/format";
import type { TradeResponse } from "@/core/types";
import { dec, roundCents } from "@/core/valuation";

interface Props {
  /** Ticker to prefill when the selection changes. */
  selectedTicker: string | null;
  onTrade: (ticker: string, quantity: number, side: "buy" | "sell") => Promise<TradeResponse>;
}

export function TradeBar({ selectedTicker, onTrade }: Props) {
  const [ticker, setTicker] = useState(selectedTicker ?? "");
  const [qty, setQty] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<string | null>(null);
  const [busy, setBusy] = useState<"buy" | "sell" | null>(null);

  useEffect(() => {
    if (selectedTicker) {
      setTicker(selectedTicker);
      setError(null);
      setConfirmation(null);
    }
  }, [selectedTicker]);

  const submit = async (side: "buy" | "sell") => {
    if (busy) return;
    setConfirmation(null);
    const t = ticker.trim();
    if (!t) {
      setError("Enter a ticker symbol");
      return;
    }
    const q = Number(qty.trim());
    if (qty.trim() === "" || !Number.isFinite(q)) {
      setError("Enter a quantity");
      return;
    }
    setError(null);
    setBusy(side);
    try {
      const res = await onTrade(t, q, side);
      const tr = res.trade;
      setConfirmation(
        `${tr.side === "buy" ? "Bought" : "Sold"} ${formatQty(tr.quantity)} ${tr.ticker} @ ${formatPrice(tr.price)} (${formatMoney(
          roundCents(dec(tr.quantity).times(dec(tr.price))).toNumber(),
        )})`,
      );
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submit("buy");
  };

  return (
    <section className="panel" aria-label="Trade">
      <form onSubmit={onSubmit} className="flex flex-wrap items-center gap-2 px-3 py-2">
        <span className="mr-1 text-2xs font-semibold uppercase tracking-wider text-muted">Order</span>
        <input
          data-testid="trade-ticker"
          value={ticker}
          onChange={(e) => setTicker(e.target.value)}
          placeholder="Ticker"
          aria-label="Ticker"
          maxLength={12}
          className="field w-24 uppercase placeholder:normal-case"
        />
        <input
          data-testid="trade-quantity"
          value={qty}
          onChange={(e) => setQty(e.target.value)}
          placeholder="Qty"
          aria-label="Quantity"
          inputMode="decimal"
          className="field w-24"
        />
        <button
          type="button"
          data-testid="trade-buy"
          disabled={busy !== null}
          onClick={() => void submit("buy")}
          className="rounded-sm bg-up/90 px-4 py-1 text-xs font-bold uppercase tracking-wider text-ink-950 transition hover:bg-up disabled:opacity-50"
        >
          {busy === "buy" ? "…" : "Buy"}
        </button>
        <button
          type="button"
          data-testid="trade-sell"
          disabled={busy !== null}
          onClick={() => void submit("sell")}
          className="rounded-sm bg-down/90 px-4 py-1 text-xs font-bold uppercase tracking-wider text-ink-950 transition hover:bg-down disabled:opacity-50"
        >
          {busy === "sell" ? "…" : "Sell"}
        </button>
        <span className="text-2xs text-muted">Market order · instant fill</span>
        <div className="ml-auto min-w-0 text-xs">
          {error ? (
            <span data-testid="trade-error" role="alert" className="text-down">
              {error}
            </span>
          ) : confirmation ? (
            <span data-testid="trade-confirmation" className="text-up">
              {confirmation}
            </span>
          ) : null}
        </div>
      </form>
    </section>
  );
}
