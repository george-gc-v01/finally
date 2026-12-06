import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { TradeBar } from "./TradeBar";
import { ApiError } from "@/core/api";

describe("TradeBar", () => {
  it("submits buys and sells with the entered values", async () => {
    const onTrade = vi.fn().mockResolvedValue({
      trade: { ticker: "AAPL", side: "buy", quantity: 10, price: 191.74, executed_at: "2026-11-24T10:00:03Z" },
      portfolio: {},
    });
    render(<TradeBar selectedTicker={null} onTrade={onTrade} />);
    await userEvent.type(screen.getByTestId("trade-ticker"), "aapl");
    await userEvent.type(screen.getByTestId("trade-quantity"), "10");
    await userEvent.click(screen.getByTestId("trade-buy"));
    expect(onTrade).toHaveBeenCalledWith("aapl", 10, "buy");
    expect(await screen.findByTestId("trade-confirmation")).toHaveTextContent("Bought 10 AAPL @ 191.74 ($1,917.40)");
    await userEvent.click(screen.getByTestId("trade-sell"));
    expect(onTrade).toHaveBeenLastCalledWith("aapl", 10, "sell");
  });

  it("shows the error envelope message inline", async () => {
    const onTrade = vi.fn().mockRejectedValue(new ApiError(409, "below_minimum_trade_value", "Minimum trade value is $1"));
    render(<TradeBar selectedTicker="AAPL" onTrade={onTrade} />);
    expect(screen.getByTestId("trade-ticker")).toHaveValue("AAPL");
    await userEvent.type(screen.getByTestId("trade-quantity"), "0.001");
    await userEvent.click(screen.getByTestId("trade-buy"));
    expect(await screen.findByTestId("trade-error")).toHaveTextContent("Minimum trade value is $1");
  });

  it("validates missing input locally", async () => {
    const onTrade = vi.fn();
    render(<TradeBar selectedTicker="AAPL" onTrade={onTrade} />);
    await userEvent.click(screen.getByTestId("trade-sell"));
    expect(screen.getByTestId("trade-error")).toHaveTextContent("Enter a quantity");
    expect(onTrade).not.toHaveBeenCalled();
  });
});
