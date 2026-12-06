import type {
  ChatResponse,
  HistoryPoint,
  Portfolio,
  TradeResponse,
  WatchlistItem,
} from "./types";

/** An error carrying the backend's error envelope (PLAN.md §8 Errors). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;

  constructor(status: number, code: string, message: string, details: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export const NETWORK_ERROR_MESSAGE = "Couldn't reach the FinAlly server — check your connection and try again.";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers: { Accept: "application/json", ...(init?.body ? { "Content-Type": "application/json" } : {}) },
    });
  } catch {
    throw new ApiError(0, "network_error", NETWORK_ERROR_MESSAGE);
  }
  if (res.status === 204) return undefined as T;
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  if (!res.ok) {
    const env = body as { error?: { code?: string; message?: string; details?: unknown } } | null;
    if (env && env.error && typeof env.error.message === "string") {
      throw new ApiError(res.status, env.error.code ?? "error", env.error.message, env.error.details ?? null);
    }
    throw new ApiError(res.status, "http_error", `Request failed (${res.status})`);
  }
  return body as T;
}

export const api = {
  getPortfolio: () => request<Portfolio>("/api/portfolio"),
  getHistory: () => request<HistoryPoint[]>("/api/portfolio/history"),
  getWatchlist: () => request<WatchlistItem[]>("/api/watchlist"),
  trade: (ticker: string, quantity: number, side: "buy" | "sell") =>
    request<TradeResponse>("/api/portfolio/trade", {
      method: "POST",
      body: JSON.stringify({ ticker, quantity, side }),
    }),
  reset: () => request<Portfolio>("/api/portfolio/reset", { method: "POST" }),
  addWatchlist: (ticker: string) =>
    request<WatchlistItem>("/api/watchlist", { method: "POST", body: JSON.stringify({ ticker }) }),
  removeWatchlist: (ticker: string) =>
    request<void>(`/api/watchlist/${encodeURIComponent(ticker)}`, { method: "DELETE" }),
  chat: (message: string) =>
    request<ChatResponse>("/api/chat", { method: "POST", body: JSON.stringify({ message }) }),
};

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Something went wrong.";
}
