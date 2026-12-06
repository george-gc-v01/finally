"""System prompt, portfolio context and history serialization (PLAN.md §9).

The context builder works on the same JSON-shaped dicts the REST API returns
(``GET /api/portfolio``, ``GET /api/watchlist``, the SSE ``market`` block), so it
stays independent of internal service types.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any

HISTORY_LIMIT = 20

SYSTEM_PROMPT = """\
You are FinAlly, an AI trading assistant inside a simulated trading workstation. \
The user trades a virtual portfolio (fake money) of US-listed stocks and ETFs.

What you do:
- Analyze the portfolio: composition, risk concentration, unrealized P&L.
- Suggest trades with brief, data-driven reasoning.
- Execute trades when the user asks for them or agrees to a suggestion.
- Manage the watchlist proactively (add or remove tickers when it helps the user).
- Be concise. Use the numbers from the context below; never invent prices.

Trade rules (the backend enforces them; respect them in what you propose):
- Market orders only, instant fill at the current price, no fees.
- Fractional quantities are allowed (up to 5 decimal places).
- Every trade must be worth at least $1, except selling an entire position.
- You cannot spend more cash than available or sell more shares than held.
- Only US-listed stocks and ETFs; no crypto, FX, indices or futures.
- When the market is closed, say so: trades fill at the last session price.

Actions:
- Put every trade or watchlist change you want executed in "actions", in the order \
it should run. Use {"type": "trade", "ticker", "side": "buy"|"sell", "quantity"}, \
{"type": "watchlist_add", "ticker"} or {"type": "watchlist_remove", "ticker"}.
- Use "actions": [] when nothing should be executed (questions, analysis, suggestions \
the user has not agreed to).
- Your "message" is written before the actions run, so describe what you are doing \
("Buying 5 NVDA."), not a confirmed result. The user sees each action's actual \
outcome separately.
- Previous assistant turns may end with an "[Action results: ...]" line that records \
what actually happened; trust it over the earlier message.

Always respond with valid JSON matching the required schema: \
{"message": string, "actions": [...]}."""


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def fmt_money(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"${Decimal(str(value)):,.2f}"


def fmt_price(value: Any) -> str:
    """Dollar price with at least 2 and at most 4 decimals."""
    if value is None:
        return "n/a"
    d = Decimal(str(value))
    q = d.quantize(Decimal("0.0001"))
    s = f"{q:,.4f}".rstrip("0")
    if len(s.split(".")[1]) < 2:
        s = f"{q:,.2f}"
    return f"${s}"


def fmt_qty(value: Any) -> str:
    d = Decimal(str(value)).quantize(Decimal("0.00001")).normalize()
    return format(d, "f")


def fmt_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{Decimal(str(value)):+.2f}%"


# ---------------------------------------------------------------------------
# Portfolio context
# ---------------------------------------------------------------------------


def build_context(
    portfolio: Mapping[str, Any],
    watchlist: Sequence[Mapping[str, Any]],
    market: Mapping[str, Any] | None = None,
    provider: Mapping[str, Any] | None = None,
) -> str:
    """Render the user's current state as a compact text block for the LLM."""
    lines: list[str] = ["# Current portfolio state"]

    if market:
        state = market.get("state", "unknown")
        session = market.get("session")
        label = f"{state}" + (f" ({session})" if session and state == "open" else "")
        lines.append(f"Market: {label}")
    if provider:
        lines.append(f"Data provider: {provider.get('name')} ({provider.get('status')})")

    lines.append(f"Cash: {fmt_money(portfolio.get('cash_balance'))}")
    total = portfolio.get("total_value")
    if portfolio.get("valuation_complete", total is not None) and total is not None:
        lines.append(f"Total value: {fmt_money(total)}")
        lines.append(f"Positions market value: {fmt_money(portfolio.get('market_value'))}")
        lines.append(f"Unrealized P&L: {fmt_money(portfolio.get('unrealized_pnl'))}")
    else:
        lines.append("Total value: unavailable (some held prices are pending)")

    positions = portfolio.get("positions") or []
    lines.append("")
    if positions:
        lines.append("## Positions")
        mv_total = portfolio.get("market_value")
        for p in positions:
            parts = [
                f"{p.get('ticker')}: {fmt_qty(p.get('quantity'))} sh",
                f"avg cost {fmt_price(p.get('avg_cost'))}",
                f"price {fmt_price(p.get('current_price'))}",
            ]
            if p.get("market_value") is not None:
                parts.append(f"value {fmt_money(p.get('market_value'))}")
                if mv_total:
                    weight = Decimal(str(p["market_value"])) / Decimal(str(mv_total)) * 100
                    parts.append(f"{weight:.1f}% of holdings")
            if p.get("unrealized_pnl") is not None:
                parts.append(
                    f"P&L {fmt_money(p.get('unrealized_pnl'))} "
                    f"({fmt_pct(p.get('unrealized_pnl_pct'))})"
                )
            status = p.get("price_status")
            if status and status != "live":
                parts.append(f"price {status}")
            lines.append("- " + ", ".join(parts))
    else:
        lines.append("## Positions\n(none)")

    lines.append("")
    lines.append("## Watchlist")
    if watchlist:
        for w in watchlist:
            parts = [f"{w.get('ticker')}: {fmt_price(w.get('price'))}"]
            if w.get("daily_change_percent") is not None:
                parts.append(f"day {fmt_pct(w.get('daily_change_percent'))}")
            status = w.get("status")
            if status and status != "live":
                parts.append(status)
            lines.append("- " + ", ".join(parts))
    else:
        lines.append("(empty)")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def summarize_action(result: Mapping[str, Any]) -> str:
    """One action result as text, e.g. ``buy 5 NVDA executed @ $875.20``."""
    kind = result.get("type")
    ticker = result.get("ticker")
    if kind == "trade":
        head = f"{result.get('side')} {fmt_qty(result.get('quantity', 0))} {ticker}"
    elif kind == "watchlist_add":
        head = f"add {ticker}"
    elif kind == "watchlist_remove":
        head = f"remove {ticker}"
    else:
        head = f"{kind} {ticker}"

    if result.get("status") == "executed":
        if kind == "trade" and result.get("price") is not None:
            return f"{head} executed @ {fmt_price(result['price'])}"
        return f"{head} executed"
    err = result.get("error") or {}
    return f"{head} failed ({err.get('code', 'error')}: {err.get('message', '')})"


def assistant_turn_text(content: str, actions: Sequence[Mapping[str, Any]] | None) -> str:
    if not actions:
        return content
    summary = "; ".join(summarize_action(a) for a in actions)
    return f"{content}\n[Action results: {summary}]"


def _field(row: Any, name: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def history_messages(rows: Iterable[Any]) -> list[dict[str, str]]:
    """Stored chat rows (oldest first) → LiteLLM ``user``/``assistant`` turns.

    Rows may be ``app.db.ChatMessage`` objects or dicts with ``role``,
    ``content`` and ``actions`` (a list, a JSON string, or ``None``).
    """
    out: list[dict[str, str]] = []
    for row in rows:
        role = _field(row, "role")
        content = _field(row, "content") or ""
        if role == "assistant":
            actions = _field(row, "actions")
            if isinstance(actions, str):
                try:
                    actions = json.loads(actions)
                except ValueError:
                    actions = None
            out.append({"role": "assistant", "content": assistant_turn_text(content, actions)})
        elif role == "user":
            out.append({"role": "user", "content": content})
    return out


def build_messages(
    context: str, history_rows: Iterable[Any], user_message: str
) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": context},
        *history_messages(history_rows),
        {"role": "user", "content": user_message},
    ]
