"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorMessage } from "@/core/api";
import { appendHistory, mergeSnapshot, seedFromRest, type PriceHistory, type PriceMap } from "@/core/prices";
import type { HistoryPoint, Portfolio, StreamEvent, WatchlistItem } from "@/core/types";
import { valuePortfolio } from "@/core/valuation";
import { normalizeTicker } from "@/core/format";
import { dotState, usePriceStream } from "@/hooks/usePriceStream";
import { Header } from "./Header";
import { Watchlist } from "./Watchlist";
import { MainChart } from "./MainChart";
import { PnlChart } from "./PnlChart";
import { Heatmap } from "./Heatmap";
import { PositionsTable } from "./PositionsTable";
import { TradeBar } from "./TradeBar";
import { ChatPanel } from "./ChatPanel";

const HISTORY_REFRESH_MS = 30_000;

interface Props {
  /** Test hook: custom EventSource factory. */
  createEventSource?: (url: string) => EventSource;
}

export function Terminal({ createEventSource }: Props) {
  const [portfolio, setPortfolio] = useState<Portfolio | null>(null);
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>([]);
  const [history, setHistory] = useState<HistoryPoint[]>([]);
  const [prices, setPrices] = useState<PriceMap>({});
  const [historyVersion, setHistoryVersion] = useState(0);
  const priceHistory = useRef<PriceHistory>({});
  const [selected, setSelected] = useState<string | null>(null);
  const [resetToken, setResetToken] = useState(0);
  const [resetError, setResetError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [chatCollapsed, setChatCollapsed] = useState(false);

  // ---- SSE ---------------------------------------------------------------
  const onEvent = useCallback((ev: StreamEvent) => {
    const now = Date.now() / 1000;
    setPrices((prev) => {
      const next = mergeSnapshot(prev, ev.prices);
      appendHistory(priceHistory.current, next, now);
      return next;
    });
    setHistoryVersion((v) => v + 1);
  }, []);
  const stream = usePriceStream(onEvent, { createEventSource });

  // ---- REST loading -------------------------------------------------------
  const refreshPortfolio = useCallback(async () => {
    const p = await api.getPortfolio();
    setPortfolio(p);
    setPrices((prev) => seedFromRest(prev, null, p));
    return p;
  }, []);
  const refreshWatchlist = useCallback(async () => {
    const w = await api.getWatchlist();
    setWatchlist(w);
    setPrices((prev) => seedFromRest(prev, w, null));
    return w;
  }, []);
  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await api.getHistory());
    } catch {
      /* keep the last good history; retried on the next tick */
    }
  }, []);

  const refreshAll = useCallback(async () => {
    const results = await Promise.allSettled([refreshPortfolio(), refreshWatchlist(), refreshHistory()]);
    const failed = results.find((r) => r.status === "rejected") as PromiseRejectedResult | undefined;
    setLoadError(failed ? errorMessage(failed.reason) : null);
  }, [refreshPortfolio, refreshWatchlist, refreshHistory]);

  useEffect(() => {
    void refreshAll();
    const id = setInterval(() => void refreshHistory(), HISTORY_REFRESH_MS);
    return () => clearInterval(id);
  }, [refreshAll, refreshHistory]);

  // Desktop-first: on narrower (tablet) screens start with the chat collapsed.
  useEffect(() => {
    if (typeof window !== "undefined" && window.innerWidth < 1280) setChatCollapsed(true);
  }, []);

  // Default the chart selection to the first watchlist ticker.
  useEffect(() => {
    if (!selected && watchlist.length > 0) setSelected(watchlist[0].ticker);
  }, [selected, watchlist]);

  // ---- Derived valuation -------------------------------------------------
  const valuation = useMemo(() => {
    if (!portfolio) return null;
    const rest = new Map(portfolio.positions.map((p) => [p.ticker, p.current_price]));
    return valuePortfolio(portfolio.cash_balance, portfolio.positions, (t) => prices[t]?.price ?? rest.get(t) ?? null);
  }, [portfolio, prices]);
  const heldTickers = useMemo(() => new Set(portfolio?.positions.map((p) => p.ticker) ?? []), [portfolio]);

  // ---- Actions -------------------------------------------------------------
  const trade = useCallback(
    async (ticker: string, quantity: number, side: "buy" | "sell") => {
      const res = await api.trade(ticker, quantity, side);
      setPortfolio(res.portfolio);
      setPrices((prev) => seedFromRest(prev, null, res.portfolio));
      void refreshWatchlist().catch(() => undefined);
      void refreshHistory();
      return res;
    },
    [refreshWatchlist, refreshHistory],
  );

  const addTicker = useCallback(
    async (ticker: string) => {
      const item = await api.addWatchlist(ticker);
      setWatchlist((w) => (w.some((x) => x.ticker === item.ticker) ? w : [...w, item]));
      setPrices((prev) => seedFromRest(prev, [item], null));
      setSelected(item.ticker);
      void refreshWatchlist().catch(() => undefined);
      void refreshPortfolio().catch(() => undefined);
    },
    [refreshWatchlist, refreshPortfolio],
  );

  const removeTicker = useCallback(
    async (ticker: string) => {
      await api.removeWatchlist(ticker);
      setWatchlist((w) => w.filter((x) => x.ticker !== ticker));
      setSelected((s) => (s === ticker ? null : s));
      void refreshWatchlist().catch(() => undefined);
      void refreshPortfolio().catch(() => undefined);
    },
    [refreshWatchlist, refreshPortfolio],
  );

  const reset = useCallback(async () => {
    setResetError(null);
    try {
      const p = await api.reset();
      setResetToken((t) => t + 1); // clears chat + invalidates late chat responses
      setPortfolio(p);
      await Promise.allSettled([refreshPortfolio(), refreshWatchlist(), refreshHistory()]);
    } catch (err) {
      setResetError(errorMessage(err));
    }
  }, [refreshPortfolio, refreshWatchlist, refreshHistory]);

  const afterChatActions = useCallback(() => {
    void refreshPortfolio().catch(() => undefined);
    void refreshWatchlist().catch(() => undefined);
    void refreshHistory();
  }, [refreshPortfolio, refreshWatchlist, refreshHistory]);

  const select = useCallback((t: string) => setSelected(normalizeTicker(t)), []);
  const statusFor = useCallback((t: string) => prices[t]?.status, [prices]);

  const dot = dotState(stream.connection, stream.providerStatus);

  return (
    <div className="flex h-screen min-h-[640px] flex-col overflow-hidden bg-ink-900 text-text">
      <Header
        totalValue={valuation?.totalValue ?? null}
        cash={portfolio?.cash_balance ?? null}
        unrealizedPnl={valuation?.unrealizedPnl ?? null}
        dot={dot}
        providerName={stream.providerName}
        marketState={stream.marketState}
        marketSession={stream.marketSession ?? null}
        onReset={reset}
        resetError={resetError}
      />
      {loadError && (
        <div role="alert" className="border-b border-down/30 bg-down/10 px-4 py-1 text-xs text-down">
          {loadError}{" "}
          <button type="button" className="underline" onClick={() => void refreshAll()}>
            Retry
          </button>
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        <div className="w-[290px] shrink-0 border-r border-line p-1.5 xl:w-[340px]">
          <Watchlist
            items={watchlist}
            prices={prices}
            history={priceHistory.current}
            heldTickers={heldTickers}
            selected={selected}
            onSelect={select}
            onAdd={addTicker}
            onRemove={removeTicker}
          />
        </div>
        <main className="grid min-h-0 min-w-0 flex-1 grid-cols-[minmax(0,1fr)] grid-rows-[minmax(200px,1.25fr)_auto_minmax(150px,1fr)_minmax(130px,0.85fr)] gap-1.5 p-1.5">
          <MainChart
            ticker={selected}
            entry={selected ? prices[selected] : undefined}
            points={selected ? priceHistory.current[selected] : undefined}
            version={historyVersion}
          />
          <TradeBar selectedTicker={selected} onTrade={trade} />
          <div className="grid min-h-0 grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-1.5">
            <Heatmap positions={valuation?.positions ?? []} onSelect={select} />
            <PnlChart history={history} />
          </div>
          <PositionsTable positions={valuation?.positions ?? []} statusFor={statusFor} onSelect={select} />
        </main>
        <ChatPanel
          resetToken={resetToken}
          send={api.chat}
          onActionsExecuted={afterChatActions}
          collapsed={chatCollapsed}
          onToggle={() => setChatCollapsed((c) => !c)}
        />
      </div>
    </div>
  );
}
