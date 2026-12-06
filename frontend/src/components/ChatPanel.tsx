"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage } from "@/core/api";
import type { ChatAction, ChatResponse } from "@/core/types";
import { formatPrice, formatQty } from "@/core/format";

export interface ChatMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  actions?: ChatAction[];
  error?: boolean;
}

interface Props {
  /** Changes whenever the portfolio is reset: clears the panel and invalidates in-flight requests. */
  resetToken: number;
  send: (message: string) => Promise<ChatResponse>;
  /** Called after a response that executed at least one action. */
  onActionsExecuted: () => void;
  collapsed: boolean;
  onToggle: () => void;
}

export function describeAction(a: ChatAction): string {
  switch (a.type) {
    case "trade": {
      const verb = a.side === "sell" ? "Sell" : "Buy";
      const qty = a.quantity !== undefined && a.quantity !== null ? formatQty(a.quantity) : "";
      const fill = a.status === "executed" && a.price !== null && a.price !== undefined ? ` @ $${formatPrice(a.price)}` : "";
      return `${verb} ${qty} ${a.ticker}${fill}`.replace(/\s+/g, " ");
    }
    case "watchlist_add":
      return `Add ${a.ticker} to watchlist`;
    case "watchlist_remove":
      return `Remove ${a.ticker} from watchlist`;
    default:
      return String((a as ChatAction).ticker ?? "");
  }
}

let nextId = 1;

export function ChatPanel({ resetToken, send, onActionsExecuted, collapsed, onToggle }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [pending, setPending] = useState(0);
  const generation = useRef(resetToken);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  // Reset: clear the panel and advance the generation so late responses are dropped.
  useEffect(() => {
    if (generation.current !== resetToken) {
      generation.current = resetToken;
      setMessages([]);
      setPending(0);
    }
  }, [resetToken]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, pending]);

  const submit = async (e?: FormEvent) => {
    e?.preventDefault();
    const text = input.trim();
    if (!text || pending > 0) return;
    const gen = generation.current;
    setInput("");
    setMessages((m) => [...m, { id: nextId++, role: "user", content: text }]);
    setPending((n) => n + 1);
    try {
      const res = await send(text);
      if (generation.current !== gen) return; // cleared by a reset
      setMessages((m) => [
        ...m,
        { id: nextId++, role: "assistant", content: res.message, actions: res.actions ?? [], error: !!res.error },
      ]);
      if ((res.actions ?? []).some((a) => a.status === "executed")) onActionsExecuted();
    } catch (err) {
      if (generation.current !== gen) return;
      if (err instanceof ApiError && err.code === "chat_invalidated_by_reset") return;
      setMessages((m) => [...m, { id: nextId++, role: "assistant", content: errorMessage(err), error: true }]);
    } finally {
      if (generation.current === gen) setPending((n) => Math.max(0, n - 1));
    }
  };

  if (collapsed) {
    return (
      <aside className="flex w-9 shrink-0 flex-col items-center border-l border-line bg-ink-950 py-2">
        <button
          type="button"
          data-testid="chat-toggle"
          onClick={onToggle}
          aria-label="Open AI assistant"
          className="rounded-sm px-1 py-2 text-2xs font-semibold uppercase tracking-[0.2em] text-accent [writing-mode:vertical-rl] hover:bg-ink-800"
        >
          AI Assistant
        </button>
      </aside>
    );
  }

  return (
    <aside className="flex w-[340px] shrink-0 flex-col border-l border-line bg-ink-950 xl:w-[380px]" aria-label="AI assistant" data-testid="chat-panel">
      <header className="panel-header border-b border-line">
        <span className="flex items-center gap-2">
          <span className="h-1.5 w-1.5 rounded-full bg-secondary shadow-[0_0_6px_#753991]" />
          FinAlly Assistant
        </span>
        <button type="button" data-testid="chat-toggle" onClick={onToggle} aria-label="Collapse AI assistant" className="text-muted hover:text-text">
          ⟩
        </button>
      </header>
      <div ref={scrollRef} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-3" data-testid="chat-log">
        {messages.length === 0 && pending === 0 && (
          <div className="space-y-2 pt-6 text-center text-xs text-muted">
            <p className="text-text">Ask about your portfolio, or tell me to trade.</p>
            <p className="font-mono text-2xs">“How concentrated am I?” · “Buy 5 NVDA” · “Add PYPL”</p>
          </div>
        )}
        {messages.map((m) => (
          <div key={m.id} data-testid="chat-message" data-role={m.role} className={m.role === "user" ? "flex justify-end" : ""}>
            <div
              className={
                m.role === "user"
                  ? "max-w-[85%] rounded-sm border border-primary/30 bg-primary/10 px-2.5 py-1.5 text-xs text-text"
                  : `max-w-[95%] text-xs leading-relaxed ${m.error ? "text-down" : "text-text"}`
              }
            >
              {m.role === "assistant" && (
                <span className="mb-0.5 block text-2xs font-semibold uppercase tracking-wider text-accent">FinAlly</span>
              )}
              <p className="whitespace-pre-wrap">{m.content}</p>
              {m.actions && m.actions.length > 0 && (
                <ul className="mt-1.5 space-y-1">
                  {m.actions.map((a) => (
                    <li
                      key={a.index}
                      data-testid="chat-action"
                      data-status={a.status}
                      data-type={a.type}
                      className={`rounded-sm border-l-2 px-2 py-1 font-mono text-2xs ${
                        a.status === "executed" ? "border-up bg-up/10 text-up" : "border-down bg-down/10 text-down"
                      }`}
                    >
                      <span className="font-semibold">{a.status === "executed" ? "✓" : "✕"}</span> {describeAction(a)}
                      {a.status === "failed" && a.error && <span className="block text-down/90">{a.error.message}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        ))}
        {pending > 0 && (
          <div data-testid="chat-loading" className="flex items-center gap-1.5 text-2xs text-muted" aria-live="polite">
            <span className="dot-pulse" />
            <span className="dot-pulse [animation-delay:150ms]" />
            <span className="dot-pulse [animation-delay:300ms]" />
            <span className="ml-1">Thinking…</span>
          </div>
        )}
      </div>
      <form onSubmit={submit} className="flex gap-1.5 border-t border-line p-2">
        <input
          data-testid="chat-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Message FinAlly…"
          aria-label="Chat message"
          className="field min-w-0 flex-1"
        />
        <button data-testid="chat-send" type="submit" disabled={pending > 0 || !input.trim()} className="btn-secondary px-3">
          Send
        </button>
      </form>
    </aside>
  );
}
