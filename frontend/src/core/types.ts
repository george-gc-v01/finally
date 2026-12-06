// Wire types for the FinAlly HTTP/SSE contract (planning/PLAN.md §6, §8).

export type PriceStatus = "pending" | "live" | "stale";
export type Direction = "up" | "down" | "flat";
export type ProviderStatus = "connected" | "reconnecting" | "disconnected" | "degraded";
export type MarketState = "open" | "closed";
export type MarketSession = "pre" | "regular" | "post" | null;

export interface PriceEntry {
  ticker: string;
  price: number | null;
  previous_price?: number | null;
  change?: number | null;
  change_percent?: number | null;
  direction?: Direction | null;
  previous_close?: number | null;
  daily_change_percent?: number | null;
  baseline_status?: "ready" | "pending" | null;
  source?: string | null;
  source_timestamp?: number | null;
  received_at?: number | null;
  age_seconds?: number | null;
  status: PriceStatus;
}

export interface StreamEvent {
  provider: { name: string; status: ProviderStatus };
  market: { state: MarketState; session?: MarketSession };
  prices: Record<string, PriceEntry>;
}

export interface Position {
  ticker: string;
  quantity: number;
  cost_basis: string;
  avg_cost: string;
  current_price: number | null;
  price_status?: PriceStatus;
  market_value: number | null;
  unrealized_pnl: number | null;
  unrealized_pnl_pct: number | null;
}

export interface Portfolio {
  cash_balance: number;
  total_value: number | null;
  market_value: number | null;
  unrealized_pnl: number | null;
  valuation_complete: boolean;
  positions: Position[];
}

export interface Trade {
  ticker: string;
  side: "buy" | "sell";
  quantity: number;
  price: number;
  executed_at: string;
}

export interface TradeResponse {
  trade: Trade;
  portfolio: Portfolio;
}

export interface HistoryPoint {
  total_value: number;
  recorded_at: string;
}

export interface WatchlistItem {
  ticker: string;
  price: number | null;
  previous_price?: number | null;
  previous_close?: number | null;
  daily_change_percent?: number | null;
  direction?: Direction | null;
  status: PriceStatus;
  age_seconds?: number | null;
}

export interface ActionError {
  code: string;
  message: string;
}

export interface ChatAction {
  index: number;
  type: "trade" | "watchlist_add" | "watchlist_remove";
  ticker: string;
  side?: "buy" | "sell";
  quantity?: number;
  price?: number | null;
  status: "executed" | "failed";
  error: ActionError | null;
}

export interface ChatResponse {
  message: string;
  actions: ChatAction[];
  error: boolean;
}

export interface ErrorEnvelope {
  error: { code: string; message: string; details: unknown };
}
