import { act, render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Watchlist, WatchlistRow } from "./Watchlist";
import type { PriceEntry } from "@/core/types";
import { ApiError } from "@/core/api";

const entry = (price: number | null, extra: Partial<PriceEntry> = {}): PriceEntry => ({
  ticker: "AAPL",
  price,
  status: price === null ? "pending" : "live",
  daily_change_percent: 0.75,
  previous_close: 189,
  ...extra,
});

function renderRow(e: PriceEntry | undefined) {
  const props = { ticker: "AAPL", points: [], historyLen: 0, selected: false, held: false, onSelect: vi.fn(), onRemove: vi.fn() };
  const utils = render(<WatchlistRow {...props} entry={e} />);
  return { ...utils, rerenderWith: (n: PriceEntry | undefined) => utils.rerender(<WatchlistRow {...props} entry={n} />) };
}

describe("WatchlistRow", () => {
  it("flashes on an actual price change and not on repeated snapshots", () => {
    vi.useFakeTimers();
    const { rerenderWith } = renderRow(entry(190));
    const row = screen.getByTestId("watchlist-row-AAPL");
    expect(row.dataset.flash).toBe("none");
    // Same price again, even with direction "up": no flash
    rerenderWith(entry(190, { direction: "up", change: 0.1 }));
    expect(row.dataset.flash).toBe("none");
    rerenderWith(entry(190.5));
    expect(row.dataset.flash).toBe("up");
    expect(row.className).toContain("flash-up");
    act(() => vi.advanceTimersByTime(600));
    expect(row.dataset.flash).toBe("none");
    rerenderWith(entry(190.5, { direction: "down" }));
    expect(row.dataset.flash).toBe("none");
    rerenderWith(entry(189));
    expect(row.dataset.flash).toBe("down");
    vi.useRealTimers();
  });

  it("shows a placeholder for pending tickers", () => {
    renderRow(entry(null));
    expect(screen.getByTestId("price-AAPL")).toHaveTextContent("—");
    expect(screen.getByTestId("watchlist-row-AAPL").dataset.status).toBe("pending");
  });

  it("dims stale prices and shows their age", () => {
    renderRow(entry(190, { status: "stale", age_seconds: 130 }));
    const row = screen.getByTestId("watchlist-row-AAPL");
    expect(row.className).toContain("opacity-55");
    expect(screen.getByTestId("age-AAPL")).toHaveTextContent("2m ago");
    expect(screen.getByTestId("price-AAPL")).toHaveTextContent("190.00");
  });

  it("shows daily change and a pending-baseline indicator when unavailable", () => {
    const { rerenderWith } = renderRow(entry(190));
    expect(screen.getByTestId("change-AAPL")).toHaveTextContent("+0.75%");
    rerenderWith(entry(190, { daily_change_percent: null, baseline_status: "pending" }));
    expect(screen.getByTestId("change-AAPL")).toHaveTextContent("—");
    expect(screen.getByLabelText("baseline pending")).toBeInTheDocument();
  });
});

describe("Watchlist", () => {
  const base = {
    prices: { AAPL: entry(190) },
    history: {},
    heldTickers: new Set<string>(),
    selected: null,
    onSelect: vi.fn(),
  };

  it("adds a ticker and clears the input", async () => {
    const onAdd = vi.fn().mockResolvedValue(undefined);
    render(<Watchlist {...base} items={[{ ticker: "AAPL", price: 190, status: "live" }]} onAdd={onAdd} onRemove={vi.fn()} />);
    const input = screen.getByTestId("watchlist-input");
    await userEvent.type(input, "pypl");
    await userEvent.click(screen.getByTestId("watchlist-add"));
    expect(onAdd).toHaveBeenCalledWith("pypl");
    expect(input).toHaveValue("");
  });

  it("shows the error envelope message on a failed add", async () => {
    const onAdd = vi.fn().mockRejectedValue(new ApiError(409, "already_exists", "AAPL is already on the watchlist"));
    render(<Watchlist {...base} items={[]} onAdd={onAdd} onRemove={vi.fn()} />);
    await userEvent.type(screen.getByTestId("watchlist-input"), "AAPL");
    await userEvent.click(screen.getByTestId("watchlist-add"));
    expect(await screen.findByTestId("watchlist-error")).toHaveTextContent("AAPL is already on the watchlist");
  });

  it("removes a ticker without selecting it", async () => {
    const onRemove = vi.fn().mockResolvedValue(undefined);
    const onSelect = vi.fn();
    render(<Watchlist {...base} onSelect={onSelect} items={[{ ticker: "AAPL", price: 190, status: "live" }]} onAdd={vi.fn()} onRemove={onRemove} />);
    fireEvent.click(screen.getByTestId("watchlist-remove-AAPL"));
    expect(onRemove).toHaveBeenCalledWith("AAPL");
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("watchlist-row-AAPL"));
    expect(onSelect).toHaveBeenCalledWith("AAPL");
  });
});
