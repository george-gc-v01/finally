import type { StreamEvent } from "@/core/types";

/** Minimal controllable EventSource stand-in. */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readyState = 0;
  onopen: ((e: Event) => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;
  onerror: ((e: Event) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  static latest(): FakeEventSource {
    return FakeEventSource.instances[FakeEventSource.instances.length - 1];
  }
  static reset() {
    FakeEventSource.instances = [];
  }
  open() {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }
  emit(ev: StreamEvent) {
    this.readyState = 1;
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(ev) }));
  }
  fail(readyState: 0 | 2) {
    this.readyState = readyState;
    this.onerror?.(new Event("error"));
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
}

export const createFakeEventSource = (url: string) => new FakeEventSource(url) as unknown as EventSource;

export function streamEvent(prices: StreamEvent["prices"], over: Partial<StreamEvent> = {}): StreamEvent {
  return {
    provider: { name: "simulator", status: "connected" },
    market: { state: "open", session: "regular" },
    prices,
    ...over,
  };
}
