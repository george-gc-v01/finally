import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ChatPanel } from "./ChatPanel";
import type { ChatResponse } from "@/core/types";
import { ApiError } from "@/core/api";

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const response: ChatResponse = {
  message: "Done — bought 5 NVDA at $875.20.",
  actions: [
    { index: 0, type: "trade", ticker: "NVDA", side: "buy", quantity: 5, price: 875.2, status: "executed", error: null },
    { index: 1, type: "watchlist_add", ticker: "PYPL", status: "failed", error: { code: "already_exists", message: "PYPL is already on the watchlist" } },
  ],
  error: false,
};

const setup = (send: (m: string) => Promise<ChatResponse>, resetToken = 0) => {
  const onActionsExecuted = vi.fn();
  const props = { send, onActionsExecuted, collapsed: false, onToggle: vi.fn() };
  const utils = render(<ChatPanel {...props} resetToken={resetToken} />);
  return { ...utils, onActionsExecuted, rerenderToken: (t: number) => utils.rerender(<ChatPanel {...props} resetToken={t} />) };
};

describe("ChatPanel", () => {
  it("shows a loading state, then the reply with inline action results", async () => {
    const d = deferred<ChatResponse>();
    const send = vi.fn(() => d.promise);
    const { onActionsExecuted } = setup(send);
    await userEvent.type(screen.getByTestId("chat-input"), "Buy 5 NVDA");
    await userEvent.click(screen.getByTestId("chat-send"));
    expect(send).toHaveBeenCalledWith("Buy 5 NVDA");
    expect(screen.getByTestId("chat-loading")).toBeInTheDocument();
    expect(screen.getAllByTestId("chat-message")).toHaveLength(1);
    await act(async () => d.resolve(response));
    expect(screen.queryByTestId("chat-loading")).not.toBeInTheDocument();
    const msgs = screen.getAllByTestId("chat-message");
    expect(msgs).toHaveLength(2);
    expect(msgs[1]).toHaveTextContent("Done — bought 5 NVDA at $875.20.");
    const actions = screen.getAllByTestId("chat-action");
    expect(actions[0].dataset.status).toBe("executed");
    expect(actions[0]).toHaveTextContent("Buy 5 NVDA @ $875.20");
    expect(actions[1].dataset.status).toBe("failed");
    expect(actions[1]).toHaveTextContent("PYPL is already on the watchlist");
    expect(onActionsExecuted).toHaveBeenCalledTimes(1);
  });

  it("renders LLM failures as an error reply without refreshing", async () => {
    const send = vi.fn().mockResolvedValue({ message: "Sorry, I couldn't reach the AI service.", actions: [], error: true });
    const { onActionsExecuted } = setup(send);
    await userEvent.type(screen.getByTestId("chat-input"), "hello{enter}");
    expect(await screen.findByText("Sorry, I couldn't reach the AI service.")).toBeInTheDocument();
    expect(onActionsExecuted).not.toHaveBeenCalled();
  });

  it("clears on reset and drops late responses from the cleared generation", async () => {
    const d = deferred<ChatResponse>();
    const { rerenderToken, onActionsExecuted } = setup(vi.fn(() => d.promise));
    await userEvent.type(screen.getByTestId("chat-input"), "Buy 5 NVDA{enter}");
    expect(screen.getAllByTestId("chat-message")).toHaveLength(1);
    rerenderToken(1);
    expect(screen.queryAllByTestId("chat-message")).toHaveLength(0);
    await act(async () => d.resolve(response));
    expect(screen.queryAllByTestId("chat-message")).toHaveLength(0);
    expect(screen.queryByTestId("chat-loading")).not.toBeInTheDocument();
    expect(onActionsExecuted).not.toHaveBeenCalled();
  });

  it("drops late errors from the cleared generation", async () => {
    const d = deferred<ChatResponse>();
    const { rerenderToken } = setup(vi.fn(() => d.promise));
    await userEvent.type(screen.getByTestId("chat-input"), "hi{enter}");
    rerenderToken(1);
    await act(async () => d.reject(new ApiError(409, "chat_invalidated_by_reset", "Reset")));
    expect(screen.queryAllByTestId("chat-message")).toHaveLength(0);
  });

  it("collapses and expands", async () => {
    const onToggle = vi.fn();
    render(<ChatPanel resetToken={0} send={vi.fn()} onActionsExecuted={vi.fn()} collapsed onToggle={onToggle} />);
    expect(screen.queryByTestId("chat-input")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("chat-toggle"));
    expect(onToggle).toHaveBeenCalled();
  });
});
