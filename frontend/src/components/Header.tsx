"use client";

import { useEffect, useRef, useState } from "react";
import { DASH, formatMoney, formatSignedMoney, marketLabel, providerLabel } from "@/core/format";
import type { DotState } from "@/hooks/usePriceStream";

const DOT_COLORS: Record<DotState, string> = {
  connected: "bg-up shadow-[0_0_8px_#2fbf71]",
  reconnecting: "bg-accent shadow-[0_0_8px_#ecad0a]",
  degraded: "bg-accent shadow-[0_0_8px_#ecad0a]",
  disconnected: "bg-down shadow-[0_0_8px_#f0524f]",
};

const DOT_TITLES: Record<DotState, string> = {
  connected: "Live — connected",
  reconnecting: "Reconnecting…",
  degraded: "Degraded — no recent market data",
  disconnected: "Disconnected",
};

export function StatusArea({
  dot,
  providerName,
  marketState,
  marketSession,
}: {
  dot: DotState;
  providerName: string | null;
  marketState: string | null;
  marketSession: string | null;
}) {
  const open = marketState === "open";
  const label = marketLabel(marketState, marketSession);
  return (
    <div className="flex items-center gap-3 text-xs" aria-label="Data status">
      <span className="flex items-center gap-2" title={DOT_TITLES[dot]}>
        <span data-testid="status-dot" data-state={dot} aria-label={DOT_TITLES[dot]} className={`h-2 w-2 rounded-full ${DOT_COLORS[dot]}`} />
        <span data-testid="provider-name" className="font-mono uppercase tracking-wider text-text">
          {providerLabel(providerName)}
        </span>
      </span>
      <span
        data-testid="market-badge"
        data-state={marketState ?? "unknown"}
        data-session={marketSession ?? ""}
        className={[
          "rounded-sm border px-1.5 py-[1px] text-2xs font-semibold uppercase tracking-wider",
          !marketState
            ? "border-line text-muted"
            : open && (marketSession === "regular" || !marketSession)
              ? "border-up/40 bg-up/10 text-up"
              : open
                ? "border-accent/40 bg-accent/10 text-accent"
                : "border-line bg-ink-700 text-muted",
        ].join(" ")}
      >
        {label}
      </span>
    </div>
  );
}

export function ResetButton({ onConfirm, timeoutMs = 3000 }: { onConfirm: () => Promise<void> | void; timeoutMs?: number }) {
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const click = async () => {
    if (busy) return;
    if (!armed) {
      setArmed(true);
      timer.current = setTimeout(() => setArmed(false), timeoutMs);
      return;
    }
    if (timer.current) clearTimeout(timer.current);
    setArmed(false);
    setBusy(true);
    try {
      await onConfirm();
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      data-testid="reset-button"
      data-armed={armed}
      onClick={click}
      disabled={busy}
      className={[
        "rounded-sm border px-2 py-1 text-2xs font-semibold uppercase tracking-wider transition-colors",
        armed ? "border-down bg-down/15 text-down" : "border-line text-muted hover:border-ink-500 hover:text-text",
      ].join(" ")}
    >
      {busy ? "Resetting…" : armed ? "Confirm reset?" : "Reset"}
    </button>
  );
}

interface HeaderProps {
  totalValue: number | null;
  cash: number | null;
  unrealizedPnl: number | null;
  dot: DotState;
  providerName: string | null;
  marketState: string | null;
  marketSession: string | null;
  onReset: () => Promise<void>;
  resetError: string | null;
}

export function Header(p: HeaderProps) {
  const pnlClass = p.unrealizedPnl === null || p.unrealizedPnl === 0 ? "text-muted" : p.unrealizedPnl > 0 ? "text-up" : "text-down";
  return (
    <header className="flex h-12 shrink-0 items-center gap-6 border-b border-line bg-ink-950/80 px-4">
      <div className="flex items-baseline gap-2">
        <span className="font-mono text-base font-bold tracking-tight text-accent">FinAlly</span>
        <span className="hidden text-2xs uppercase tracking-[0.2em] text-muted lg:inline">AI Trading Workstation</span>
      </div>
      <div className="flex items-center gap-6">
        <Metric label="Total value">
          <span data-testid="total-value" className="font-mono text-sm font-semibold tabular-nums text-text">
            {p.totalValue === null ? DASH : formatMoney(p.totalValue)}
          </span>
        </Metric>
        <Metric label="Cash">
          <span data-testid="cash-balance" className="font-mono text-sm tabular-nums text-text">
            {p.cash === null ? DASH : formatMoney(p.cash)}
          </span>
        </Metric>
        <Metric label="Unrealized P&L">
          <span data-testid="header-pnl" className={`font-mono text-sm tabular-nums ${pnlClass}`}>
            {formatSignedMoney(p.unrealizedPnl)}
          </span>
        </Metric>
      </div>
      <div className="ml-auto flex items-center gap-4">
        <StatusArea dot={p.dot} providerName={p.providerName} marketState={p.marketState} marketSession={p.marketSession} />
        {p.resetError && (
          <span role="alert" data-testid="reset-error" className="text-2xs text-down">
            {p.resetError}
          </span>
        )}
        <ResetButton onConfirm={p.onReset} />
      </div>
    </header>
  );
}

function Metric({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col leading-tight">
      <span className="text-2xs uppercase tracking-wider text-muted">{label}</span>
      {children}
    </div>
  );
}
