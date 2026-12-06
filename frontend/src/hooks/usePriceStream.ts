"use client";

import { useEffect, useRef, useState } from "react";
import type { MarketSession, MarketState, ProviderStatus, StreamEvent } from "@/core/types";

export type StreamConnection = "connecting" | "open" | "closed";
export type DotState = "connected" | "reconnecting" | "degraded" | "disconnected";

/**
 * Connection dot mapping (PLAN.md §10): EventSource CONNECTING → yellow,
 * CLOSED → red; while OPEN, reflect the backend provider status.
 */
export function dotState(conn: StreamConnection, provider: ProviderStatus | null): DotState {
  if (conn === "connecting") return "reconnecting";
  if (conn === "closed") return "disconnected";
  if (!provider) return "reconnecting";
  return provider;
}

export interface StreamState {
  connection: StreamConnection;
  providerName: string | null;
  providerStatus: ProviderStatus | null;
  marketState: MarketState | null;
  marketSession: MarketSession;
}

interface Options {
  url?: string;
  /** Reconnect if no event arrives for this long while OPEN (server heartbeat is ≤5s). */
  watchdogMs?: number;
  /** Factory for tests. */
  createEventSource?: (url: string) => EventSource;
}

export function usePriceStream(onEvent: (ev: StreamEvent) => void, opts: Options = {}): StreamState {
  const { url = "/api/stream/prices", watchdogMs = 15000, createEventSource } = opts;
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  const [state, setState] = useState<StreamState>({
    connection: "connecting",
    providerName: null,
    providerStatus: null,
    marketState: null,
    marketSession: null,
  });

  useEffect(() => {
    let es: EventSource | null = null;
    let disposed = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let watchdog: ReturnType<typeof setInterval> | null = null;
    let lastMessageAt = Date.now();
    let backoff = 1000;

    const setConn = (connection: StreamConnection) =>
      setState((s) => (s.connection === connection ? s : { ...s, connection }));

    const scheduleReconnect = () => {
      if (disposed || reconnectTimer) return;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connect();
      }, backoff);
      backoff = Math.min(backoff * 2, 10000);
    };

    const connect = () => {
      if (disposed) return;
      es?.close();
      setConn("connecting");
      lastMessageAt = Date.now();
      const source = createEventSource ? createEventSource(url) : new EventSource(url);
      es = source;
      source.onopen = () => {
        if (es !== source) return;
        lastMessageAt = Date.now();
        setConn("open");
      };
      source.onmessage = (msg: MessageEvent) => {
        if (es !== source) return;
        lastMessageAt = Date.now();
        backoff = 1000;
        let ev: StreamEvent;
        try {
          ev = JSON.parse(msg.data as string) as StreamEvent;
        } catch {
          return;
        }
        if (!ev || typeof ev !== "object" || !ev.prices) return;
        setState({
          connection: "open",
          providerName: ev.provider?.name ?? null,
          providerStatus: ev.provider?.status ?? null,
          marketState: ev.market?.state ?? null,
          marketSession: ev.market?.session ?? null,
        });
        onEventRef.current(ev);
      };
      source.onerror = () => {
        if (es !== source) return;
        // readyState 2 = CLOSED: the browser gave up; reconnect ourselves.
        if (source.readyState === 2) {
          setConn("closed");
          scheduleReconnect();
        } else {
          setConn("connecting");
        }
      };
    };

    connect();
    watchdog = setInterval(() => {
      if (!es || disposed) return;
      if (es.readyState === 1 && Date.now() - lastMessageAt > watchdogMs) {
        // Silent connection (e.g. network went away without an error event).
        es.close();
        setConn("connecting");
        scheduleReconnect();
      }
    }, 1000);

    return () => {
      disposed = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (watchdog) clearInterval(watchdog);
      es?.close();
      es = null;
    };
  }, [url, watchdogMs, createEventSource]);

  return state;
}
