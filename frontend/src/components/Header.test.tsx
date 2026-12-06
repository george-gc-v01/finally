import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Header, ResetButton, StatusArea } from "./Header";

describe("StatusArea", () => {
  it("renders dot state, provider and market badge", () => {
    const { rerender } = render(<StatusArea dot="connected" providerName="simulator" marketState="open" marketSession="regular" />);
    expect(screen.getByTestId("status-dot").dataset.state).toBe("connected");
    expect(screen.getByTestId("provider-name")).toHaveTextContent("Simulator");
    expect(screen.getByTestId("market-badge")).toHaveTextContent("Market open");
    rerender(<StatusArea dot="degraded" providerName="yahoo" marketState="open" marketSession="pre" />);
    expect(screen.getByTestId("status-dot").dataset.state).toBe("degraded");
    expect(screen.getByTestId("provider-name")).toHaveTextContent("Yahoo");
    expect(screen.getByTestId("market-badge")).toHaveTextContent("Pre-market");
    rerender(<StatusArea dot="disconnected" providerName="yahoo" marketState="closed" marketSession={null} />);
    expect(screen.getByTestId("market-badge")).toHaveTextContent("Market closed");
    expect(screen.getByTestId("status-dot").dataset.state).toBe("disconnected");
  });
});

describe("ResetButton", () => {
  it("requires an inline second click within the timeout", async () => {
    vi.useFakeTimers();
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    render(<ResetButton onConfirm={onConfirm} />);
    const btn = screen.getByTestId("reset-button");
    fireEvent.click(btn);
    expect(btn).toHaveTextContent("Confirm reset?");
    expect(onConfirm).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(3100));
    expect(btn).toHaveTextContent("Reset");
    fireEvent.click(btn);
    await act(async () => {
      fireEvent.click(btn);
    });
    expect(onConfirm).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });
});

describe("Header", () => {
  it("shows totals, and a dash when the total is unknown", () => {
    const props = {
      cash: 8095,
      unrealizedPnl: 12.4,
      dot: "connected" as const,
      providerName: "simulator",
      marketState: "open",
      marketSession: "regular",
      onReset: vi.fn(),
      resetError: null,
    };
    const { rerender } = render(<Header {...props} totalValue={10012.4} />);
    expect(screen.getByTestId("total-value")).toHaveTextContent("$10,012.40");
    expect(screen.getByTestId("cash-balance")).toHaveTextContent("$8,095.00");
    rerender(<Header {...props} totalValue={null} />);
    expect(screen.getByTestId("total-value")).toHaveTextContent("—");
  });
});
