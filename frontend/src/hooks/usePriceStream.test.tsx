import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { dotState, usePriceStream } from "./usePriceStream";
import { createFakeEventSource, FakeEventSource, streamEvent } from "@/test/fakes";

describe("dotState mapping (PLAN §10)", () => {
  it("maps EventSource and provider states", () => {
    expect(dotState("connecting", "connected")).toBe("reconnecting");
    expect(dotState("closed", "connected")).toBe("disconnected");
    expect(dotState("open", "connected")).toBe("connected");
    expect(dotState("open", "reconnecting")).toBe("reconnecting");
    expect(dotState("open", "degraded")).toBe("degraded");
    expect(dotState("open", "disconnected")).toBe("disconnected");
    expect(dotState("open", null)).toBe("reconnecting");
  });
});

describe("usePriceStream", () => {
  beforeEach(() => {
    FakeEventSource.reset();
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it("tracks connection and provider status and forwards events", () => {
    const onEvent = vi.fn();
    const { result } = renderHook(() => usePriceStream(onEvent, { createEventSource: createFakeEventSource }));
    expect(result.current.connection).toBe("connecting");
    const es = FakeEventSource.latest();
    expect(es.url).toBe("/api/stream/prices");
    act(() => es.open());
    expect(result.current.connection).toBe("open");
    act(() => es.emit(streamEvent({}, { provider: { name: "yahoo", status: "degraded" }, market: { state: "closed", session: null } })));
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(result.current.providerName).toBe("yahoo");
    expect(result.current.providerStatus).toBe("degraded");
    expect(result.current.marketState).toBe("closed");
  });

  it("shows connecting on a transient error and reconnects itself after CLOSED", () => {
    const { result } = renderHook(() => usePriceStream(vi.fn(), { createEventSource: createFakeEventSource }));
    const es = FakeEventSource.latest();
    act(() => es.open());
    act(() => es.fail(0));
    expect(result.current.connection).toBe("connecting");
    act(() => es.fail(2));
    expect(result.current.connection).toBe("closed");
    act(() => vi.advanceTimersByTime(1000));
    expect(FakeEventSource.instances).toHaveLength(2);
    const es2 = FakeEventSource.latest();
    act(() => es2.emit(streamEvent({})));
    expect(result.current.connection).toBe("open");
    expect(result.current.providerStatus).toBe("connected");
  });

  it("reconnects when an open stream goes silent", () => {
    const { result } = renderHook(() => usePriceStream(vi.fn(), { createEventSource: createFakeEventSource, watchdogMs: 5000 }));
    const es = FakeEventSource.latest();
    act(() => es.open());
    act(() => vi.advanceTimersByTime(6000));
    expect(es.closed).toBe(true);
    expect(result.current.connection).toBe("connecting");
    act(() => vi.advanceTimersByTime(1000));
    expect(FakeEventSource.instances.length).toBeGreaterThanOrEqual(2);
  });

  it("ignores malformed messages", () => {
    const onEvent = vi.fn();
    renderHook(() => usePriceStream(onEvent, { createEventSource: createFakeEventSource }));
    const es = FakeEventSource.latest();
    act(() => es.onmessage?.(new MessageEvent("message", { data: "not json" })));
    expect(onEvent).not.toHaveBeenCalled();
  });
});
