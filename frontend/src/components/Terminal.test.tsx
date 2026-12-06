import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Terminal } from "./Terminal";
import { createFakeEventSource, FakeEventSource, streamEvent } from "@/test/fakes";
import type { Portfolio } from "@/core/types";

vi.mock("lightweight-charts", () => {
  const series = { setData: vi.fn(), update: vi.fn(), applyOptions: vi.fn() };
  const chart = { addSeries: vi.fn(() => series), remove: vi.fn(), timeScale: () => ({ fitContent: vi.fn() }) };
  return { createChart: vi.fn(() => chart), AreaSeries: {}, ColorType: { Solid: "solid" }, LineStyle: { Dotted: 1 } };
});

const emptyPortfolio: Portfolio = {
  cash_balance: 10000,
  total_value: 10000,
  market_value: 0,
  unrealized_pnl: 0,
  valuation_complete: true,
  positions: [],
};

const heldPortfolio: Portfolio = {
  cash_balance: 8095,
  total_value: 10012.4,
  market_value: 1917.4,
  unrealized_pnl: 12.4,
  valuation_complete: true,
  positions: [
    { ticker: "AAPL", quantity: 10, cost_basis: "1905.00", avg_cost: "190.500000000000", current_price: 191.74, price_status: "live", market_value: 1917.4, unrealized_pnl: 12.4, unrealized_pnl_pct: 0.6509 },
  ],
};

type Route = (init?: RequestInit) => { status: number; body?: unknown };

function mockFetch(routes: Record<string, Route>) {
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    const route = routes[key];
    if (!route) return new Response(JSON.stringify({ error: { code: "not_found", message: "nope", details: null } }), { status: 404 });
    const { status, body } = route(init);
    return new Response(status === 204 ? null : JSON.stringify(body), { status });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

describe("Terminal", () => {
  beforeEach(() => {
    FakeEventSource.reset();
    // jsdom defaults to a 1024px window, where the chat starts collapsed; use a desktop width.
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1440 });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("loads REST state, then streams live prices and recomputes the total", async () => {
    mockFetch({
      "GET /api/portfolio": () => ({ status: 200, body: heldPortfolio }),
      "GET /api/watchlist": () => ({
        status: 200,
        body: [
          { ticker: "AAPL", price: 191.74, status: "live", daily_change_percent: 1.2 },
          { ticker: "PYPL", price: null, status: "pending" },
        ],
      }),
      "GET /api/portfolio/history": () => ({ status: 200, body: [{ total_value: 10000, recorded_at: "2026-11-24T10:00:00Z" }] }),
    });
    render(<Terminal createEventSource={createFakeEventSource} />);
    expect(await screen.findByTestId("watchlist-row-AAPL")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("total-value")).toHaveTextContent("$10,012.40"));
    expect(screen.getByTestId("cash-balance")).toHaveTextContent("$8,095.00");
    expect(screen.getByTestId("price-PYPL")).toHaveTextContent("—");
    expect(screen.getByTestId("status-dot").dataset.state).toBe("reconnecting");
    await waitFor(() => expect(screen.getByTestId("pnl-chart").dataset.points).toBe("1"));

    const es = FakeEventSource.latest();
    act(() =>
      es.emit(
        streamEvent({
          AAPL: { ticker: "AAPL", price: 200, status: "live", daily_change_percent: 2 },
          PYPL: { ticker: "PYPL", price: 60.5, status: "live", daily_change_percent: -0.5 },
        }),
      ),
    );
    expect(screen.getByTestId("status-dot").dataset.state).toBe("connected");
    expect(screen.getByTestId("provider-name")).toHaveTextContent("Simulator");
    expect(screen.getByTestId("market-badge")).toHaveTextContent("Market open");
    expect(screen.getByTestId("price-AAPL")).toHaveTextContent("200.00");
    expect(screen.getByTestId("price-PYPL")).toHaveTextContent("60.50");
    // 8095 + 10 × 200 = 10095
    expect(screen.getByTestId("total-value")).toHaveTextContent("$10,095.00");
    expect(screen.getByTestId("position-row-AAPL")).toHaveTextContent("+$95.00");
    expect(screen.getByTestId("heatmap-cell-AAPL").dataset.pnl).toBe("pos");

    // A pending update never erases a known price.
    act(() =>
      es.emit(
        streamEvent({
          AAPL: { ticker: "AAPL", price: null, status: "pending" },
          PYPL: { ticker: "PYPL", price: 61, status: "live" },
        }),
      ),
    );
    expect(screen.getByTestId("price-AAPL")).toHaveTextContent("200.00");
    expect(screen.getByTestId("total-value")).toHaveTextContent("$10,095.00");
  });

  it("shows a dash for the total while a held price is unknown", async () => {
    const pending: Portfolio = {
      ...heldPortfolio,
      total_value: null,
      market_value: null,
      unrealized_pnl: null,
      valuation_complete: false,
      positions: [{ ...heldPortfolio.positions[0], current_price: null, price_status: "pending", market_value: null, unrealized_pnl: null, unrealized_pnl_pct: null }],
    };
    mockFetch({
      "GET /api/portfolio": () => ({ status: 200, body: pending }),
      "GET /api/watchlist": () => ({ status: 200, body: [] }),
      "GET /api/portfolio/history": () => ({ status: 200, body: [] }),
    });
    render(<Terminal createEventSource={createFakeEventSource} />);
    await waitFor(() => expect(screen.getByTestId("cash-balance")).toHaveTextContent("$8,095.00"));
    expect(screen.getByTestId("total-value")).toHaveTextContent("—");
    act(() => FakeEventSource.latest().emit(streamEvent({ AAPL: { ticker: "AAPL", price: 191.74, status: "live" } })));
    expect(screen.getByTestId("total-value")).toHaveTextContent("$10,012.40");
  });

  it("executes a trade, updates from the response and refetches", async () => {
    let bought = false;
    const fetchFn = mockFetch({
      "GET /api/portfolio": () => ({ status: 200, body: bought ? heldPortfolio : emptyPortfolio }),
      "GET /api/watchlist": () => ({ status: 200, body: [{ ticker: "AAPL", price: 191.74, status: "live" }] }),
      "GET /api/portfolio/history": () => ({ status: 200, body: [] }),
      "POST /api/portfolio/trade": () => {
        bought = true;
        return {
          status: 200,
          body: { trade: { ticker: "AAPL", side: "buy", quantity: 10, price: 190.5, executed_at: "2026-11-24T10:00:03Z" }, portfolio: heldPortfolio },
        };
      },
    });
    render(<Terminal createEventSource={createFakeEventSource} />);
    await waitFor(() => expect(screen.getByTestId("total-value")).toHaveTextContent("$10,000.00"));
    // The ticker field is prefilled from the selected (first) watchlist ticker.
    await waitFor(() => expect(screen.getByTestId("trade-ticker")).toHaveValue("AAPL"));
    await userEvent.type(screen.getByTestId("trade-quantity"), "10");
    await userEvent.click(screen.getByTestId("trade-buy"));
    expect(await screen.findByTestId("position-row-AAPL")).toBeInTheDocument();
    expect(screen.getByTestId("cash-balance")).toHaveTextContent("$8,095.00");
    const body = JSON.parse((fetchFn.mock.calls.find((c) => c[0] === "/api/portfolio/trade")![1] as RequestInit).body as string);
    expect(body).toEqual({ ticker: "AAPL", quantity: 10, side: "buy" });
    await waitFor(() => expect(fetchFn.mock.calls.filter((c) => c[0] === "/api/portfolio/history").length).toBeGreaterThanOrEqual(2));
  });

  it("reset clears the chat, refetches and restores the portfolio", async () => {
    let reset = false;
    const fetchFn = mockFetch({
      "GET /api/portfolio": () => ({ status: 200, body: reset ? emptyPortfolio : heldPortfolio }),
      "GET /api/watchlist": () => ({ status: 200, body: [{ ticker: "AAPL", price: 191.74, status: "live" }] }),
      "GET /api/portfolio/history": () => ({ status: 200, body: [] }),
      "POST /api/chat": () => ({ status: 200, body: { message: "This is a mock response from FinAlly.", actions: [], error: false } }),
      "POST /api/portfolio/reset": () => {
        reset = true;
        return { status: 200, body: emptyPortfolio };
      },
    });
    render(<Terminal createEventSource={createFakeEventSource} />);
    expect(await screen.findByTestId("position-row-AAPL")).toBeInTheDocument();
    await userEvent.type(screen.getByTestId("chat-input"), "hello{enter}");
    expect(await screen.findByText("This is a mock response from FinAlly.")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("reset-button"));
    await userEvent.click(screen.getByTestId("reset-button"));
    await waitFor(() => expect(screen.queryByTestId("position-row-AAPL")).not.toBeInTheDocument());
    expect(screen.getByTestId("cash-balance")).toHaveTextContent("$10,000.00");
    expect(screen.queryAllByTestId("chat-message")).toHaveLength(0);
    expect(fetchFn.mock.calls.some((c) => c[0] === "/api/portfolio/reset")).toBe(true);
  });

  it("chat responses with executed actions refetch the portfolio", async () => {
    const fetchFn = mockFetch({
      "GET /api/portfolio": () => ({ status: 200, body: emptyPortfolio }),
      "GET /api/watchlist": () => ({ status: 200, body: [] }),
      "GET /api/portfolio/history": () => ({ status: 200, body: [] }),
      "POST /api/chat": () => ({
        status: 200,
        body: {
          message: "Buying 1 AAPL.",
          actions: [{ index: 0, type: "trade", ticker: "AAPL", side: "buy", quantity: 1, price: 190, status: "executed", error: null }],
          error: false,
        },
      }),
    });
    render(<Terminal createEventSource={createFakeEventSource} />);
    await waitFor(() => expect(screen.getByTestId("cash-balance")).toHaveTextContent("$10,000.00"));
    const before = fetchFn.mock.calls.filter((c) => c[0] === "/api/portfolio").length;
    await userEvent.type(screen.getByTestId("chat-input"), "buy 1 AAPL{enter}");
    expect(await screen.findByTestId("chat-action")).toHaveAttribute("data-status", "executed");
    await waitFor(() => expect(fetchFn.mock.calls.filter((c) => c[0] === "/api/portfolio").length).toBeGreaterThan(before));
  });
});
