"""Repository functions. Every function takes ``conn`` first so calls compose
inside one ``db.transaction()``.

REAL columns are returned as ``float`` (callers use ``Decimal(str(x))``);
``cost_basis`` is returned as the exact decimal ``str``.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from .init import DEFAULT_USER_ID, STARTING_CASH
from .timeutil import bucket_start_for, parse_iso, to_iso, utc_now

When = datetime | str | None

Number = Decimal | float | int

_CENTS = Decimal("0.01")
_QTY = Decimal("0.00001")


# --------------------------------------------------------------------------- rows


@dataclass(frozen=True, slots=True)
class WatchlistEntry:
    ticker: str
    added_at: str


@dataclass(frozen=True, slots=True)
class Position:
    ticker: str
    quantity: float
    cost_basis: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Trade:
    id: str
    ticker: str
    side: str
    quantity: float
    price: float
    executed_at: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    id: str
    total_value: float
    bucket_start: str
    recorded_at: str


@dataclass(frozen=True, slots=True)
class ChatMessage:
    id: str
    role: str
    content: str
    actions: list[Any] | None
    created_at: str


# --------------------------------------------------------------------------- helpers


def _dec(value: Number | str, name: str) -> Decimal:
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} is not a valid number: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"{name} must be finite: {value!r}")
    return d


def _cents(value: Number, name: str) -> float:
    return float(_dec(value, name).quantize(_CENTS, rounding=ROUND_HALF_UP))


def _qty(value: Number, name: str = "quantity") -> float:
    return float(_dec(value, name).quantize(_QTY, rounding=ROUND_HALF_UP))


def _dt(value: datetime | str | None) -> datetime:
    """Accept a datetime (naive = UTC), an ISO 8601 string, or None (= now)."""
    if value is None:
        return utc_now()
    if isinstance(value, str):
        return parse_iso(value)
    return value


def _ts(value: datetime | str | None) -> str:
    return to_iso(_dt(value))


def _new_id() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------------- profile


def get_cash_balance(conn: sqlite3.Connection, *, user_id: str = DEFAULT_USER_ID) -> float:
    row = conn.execute(
        "SELECT cash_balance FROM users_profile WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"No users_profile row for user {user_id!r}")
    return float(row["cash_balance"])


def set_cash_balance(
    conn: sqlite3.Connection, cash: Number, *, user_id: str = DEFAULT_USER_ID
) -> None:
    value = _cents(cash, "cash_balance")
    conn.execute(
        """
        INSERT INTO users_profile (id, cash_balance, created_at) VALUES (?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET cash_balance = excluded.cash_balance
        """,
        (user_id, value, _ts(None)),
    )


# --------------------------------------------------------------------------- watchlist


def list_watchlist(
    conn: sqlite3.Connection, *, user_id: str = DEFAULT_USER_ID
) -> list[WatchlistEntry]:
    rows = conn.execute(
        "SELECT ticker, added_at FROM watchlist WHERE user_id = ? ORDER BY added_at, rowid",
        (user_id,),
    ).fetchall()
    return [WatchlistEntry(r["ticker"], r["added_at"]) for r in rows]


def list_watchlist_tickers(
    conn: sqlite3.Connection, *, user_id: str = DEFAULT_USER_ID
) -> list[str]:
    return [e.ticker for e in list_watchlist(conn, user_id=user_id)]


def watchlist_contains(
    conn: sqlite3.Connection, ticker: str, *, user_id: str = DEFAULT_USER_ID
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM watchlist WHERE user_id = ? AND ticker = ?", (user_id, ticker)
    ).fetchone()
    return row is not None


def add_watchlist_ticker(
    conn: sqlite3.Connection,
    ticker: str,
    *,
    user_id: str = DEFAULT_USER_ID,
    added_at: When = None,
) -> bool:
    """Insert ``ticker``; returns False if it was already on the watchlist."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO watchlist (id, user_id, ticker, added_at) VALUES (?, ?, ?, ?)",
        (_new_id(), user_id, ticker, _ts(added_at)),
    )
    return cur.rowcount == 1


def remove_watchlist_ticker(
    conn: sqlite3.Connection, ticker: str, *, user_id: str = DEFAULT_USER_ID
) -> bool:
    """Delete ``ticker``; returns False if it was not on the watchlist."""
    cur = conn.execute(
        "DELETE FROM watchlist WHERE user_id = ? AND ticker = ?", (user_id, ticker)
    )
    return cur.rowcount > 0


# --------------------------------------------------------------------------- positions


def _position(row: sqlite3.Row) -> Position:
    return Position(row["ticker"], float(row["quantity"]), str(row["cost_basis"]), row["updated_at"])


def list_positions(
    conn: sqlite3.Connection, *, user_id: str = DEFAULT_USER_ID
) -> list[Position]:
    rows = conn.execute(
        "SELECT ticker, quantity, cost_basis, updated_at FROM positions "
        "WHERE user_id = ? ORDER BY ticker",
        (user_id,),
    ).fetchall()
    return [_position(r) for r in rows]


def get_position(
    conn: sqlite3.Connection, ticker: str, *, user_id: str = DEFAULT_USER_ID
) -> Position | None:
    row = conn.execute(
        "SELECT ticker, quantity, cost_basis, updated_at FROM positions "
        "WHERE user_id = ? AND ticker = ?",
        (user_id, ticker),
    ).fetchone()
    return _position(row) if row is not None else None


def upsert_position(
    conn: sqlite3.Connection,
    ticker: str,
    quantity: Number,
    cost_basis: Decimal | str,
    *,
    user_id: str = DEFAULT_USER_ID,
    updated_at: When = None,
) -> None:
    """Create or replace the position. ``cost_basis`` is stored exactly as ``str(Decimal)``."""
    if isinstance(cost_basis, float):
        raise TypeError("cost_basis must be a Decimal or decimal string, not float")
    basis = _dec(cost_basis, "cost_basis")
    if basis < 0:
        raise ValueError(f"cost_basis must be nonnegative: {cost_basis!r}")
    qty = _qty(quantity)
    if qty <= 0:
        raise ValueError(f"position quantity must be > 0 after rounding: {quantity!r}")
    conn.execute(
        """
        INSERT INTO positions (id, user_id, ticker, quantity, cost_basis, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, ticker) DO UPDATE SET
            quantity = excluded.quantity,
            cost_basis = excluded.cost_basis,
            updated_at = excluded.updated_at
        """,
        (_new_id(), user_id, ticker, qty, str(basis), _ts(updated_at)),
    )


def delete_position(
    conn: sqlite3.Connection, ticker: str, *, user_id: str = DEFAULT_USER_ID
) -> bool:
    cur = conn.execute(
        "DELETE FROM positions WHERE user_id = ? AND ticker = ?", (user_id, ticker)
    )
    return cur.rowcount > 0


# --------------------------------------------------------------------------- tracked set


def get_tracked_tickers(
    conn: sqlite3.Connection, *, user_id: str = DEFAULT_USER_ID
) -> list[str]:
    """Watchlist ∪ open positions (PLAN §6), sorted and de-duplicated."""
    rows = conn.execute(
        """
        SELECT ticker FROM watchlist WHERE user_id = ?
        UNION
        SELECT ticker FROM positions WHERE user_id = ?
        ORDER BY ticker
        """,
        (user_id, user_id),
    ).fetchall()
    return [r["ticker"] for r in rows]


# --------------------------------------------------------------------------- trades


def _trade(row: sqlite3.Row) -> Trade:
    return Trade(
        row["id"], row["ticker"], row["side"], float(row["quantity"]),
        float(row["price"]), row["executed_at"],
    )


def insert_trade(
    conn: sqlite3.Connection,
    ticker: str,
    side: Literal["buy", "sell"],
    quantity: Number,
    price: Number,
    *,
    user_id: str = DEFAULT_USER_ID,
    executed_at: When = None,
) -> Trade:
    if side not in ("buy", "sell"):
        raise ValueError(f"side must be 'buy' or 'sell': {side!r}")
    trade = Trade(
        id=_new_id(),
        ticker=ticker,
        side=side,
        quantity=_qty(quantity),
        price=float(_dec(price, "price")),
        executed_at=_ts(executed_at),
    )
    conn.execute(
        "INSERT INTO trades (id, user_id, ticker, side, quantity, price, executed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (trade.id, user_id, trade.ticker, trade.side, trade.quantity, trade.price,
         trade.executed_at),
    )
    return trade


def list_trades(
    conn: sqlite3.Connection, *, user_id: str = DEFAULT_USER_ID, limit: int | None = None
) -> list[Trade]:
    sql = (
        "SELECT id, ticker, side, quantity, price, executed_at FROM trades "
        "WHERE user_id = ? ORDER BY executed_at DESC, rowid DESC"
    )
    params: tuple[Any, ...] = (user_id,)
    if limit is not None:
        sql += " LIMIT ?"
        params += (int(limit),)
    return [_trade(r) for r in conn.execute(sql, params).fetchall()]


# --------------------------------------------------------------------------- snapshots


def insert_periodic_snapshot(
    conn: sqlite3.Connection,
    total_value: Number,
    *,
    user_id: str = DEFAULT_USER_ID,
    recorded_at: When = None,
) -> bool:
    """Write a periodic snapshot unless its 30 s bucket already has one.

    Returns True if a row was written.
    """
    now = _dt(recorded_at)
    cur = conn.execute(
        """
        INSERT INTO portfolio_snapshots (id, user_id, total_value, bucket_start, recorded_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id, bucket_start) DO NOTHING
        """,
        (_new_id(), user_id, _cents(total_value, "total_value"), bucket_start_for(now),
         to_iso(now)),
    )
    return cur.rowcount == 1


def upsert_trade_snapshot(
    conn: sqlite3.Connection,
    total_value: Number,
    *,
    user_id: str = DEFAULT_USER_ID,
    recorded_at: When = None,
) -> None:
    """Write the snapshot for the trade's bucket, replacing value and timestamp if present."""
    now = _dt(recorded_at)
    conn.execute(
        """
        INSERT INTO portfolio_snapshots (id, user_id, total_value, bucket_start, recorded_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id, bucket_start) DO UPDATE SET
            total_value = excluded.total_value,
            recorded_at = excluded.recorded_at
        """,
        (_new_id(), user_id, _cents(total_value, "total_value"), bucket_start_for(now),
         to_iso(now)),
    )


def get_snapshot_history(
    conn: sqlite3.Connection,
    *,
    user_id: str = DEFAULT_USER_ID,
    now: When = None,
    window: timedelta = timedelta(hours=24),
) -> list[Snapshot]:
    """Snapshots recorded within ``window`` before ``now``, ordered by (recorded_at, id)."""
    cutoff = to_iso(_dt(now) - window)
    rows = conn.execute(
        """
        SELECT id, total_value, bucket_start, recorded_at FROM portfolio_snapshots
        WHERE user_id = ? AND recorded_at >= ?
        ORDER BY recorded_at, id
        """,
        (user_id, cutoff),
    ).fetchall()
    return [
        Snapshot(r["id"], float(r["total_value"]), r["bucket_start"], r["recorded_at"])
        for r in rows
    ]


# --------------------------------------------------------------------------- reset


def reset_portfolio(
    conn: sqlite3.Connection,
    *,
    user_id: str = DEFAULT_USER_ID,
    now: When = None,
) -> None:
    """Restore the starting state (PLAN §8). Call inside one transaction.

    Cash -> 10000; positions, trades, snapshots and chat cleared; exactly one
    10000 snapshot written. The watchlist is kept.
    """
    ts = _dt(now)
    set_cash_balance(conn, STARTING_CASH, user_id=user_id)
    for table in ("positions", "trades", "portfolio_snapshots", "chat_messages"):
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
    conn.execute(
        "INSERT INTO portfolio_snapshots (id, user_id, total_value, bucket_start, recorded_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (_new_id(), user_id, STARTING_CASH, bucket_start_for(ts), to_iso(ts)),
    )


# --------------------------------------------------------------------------- chat


def _chat(row: sqlite3.Row) -> ChatMessage:
    raw = row["actions"]
    return ChatMessage(
        row["id"], row["role"], row["content"],
        json.loads(raw) if raw is not None else None, row["created_at"],
    )


def insert_chat_message(
    conn: sqlite3.Connection,
    role: Literal["user", "assistant"],
    content: str,
    actions: list[Any] | None = None,
    *,
    user_id: str = DEFAULT_USER_ID,
    created_at: When = None,
) -> ChatMessage:
    if role not in ("user", "assistant"):
        raise ValueError(f"role must be 'user' or 'assistant': {role!r}")
    msg = ChatMessage(
        id=_new_id(),
        role=role,
        content=content,
        actions=actions,
        created_at=_ts(created_at),
    )
    conn.execute(
        "INSERT INTO chat_messages (id, user_id, role, content, actions, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (msg.id, user_id, role, content,
         json.dumps(actions) if actions is not None else None, msg.created_at),
    )
    return msg


def save_chat_exchange(
    conn: sqlite3.Connection,
    user_content: str,
    assistant_content: str,
    actions: list[Any] | None,
    *,
    user_id: str = DEFAULT_USER_ID,
    created_at: When = None,
) -> tuple[ChatMessage, ChatMessage]:
    """Store a user message and its assistant reply (call inside one transaction)."""
    ts = _dt(created_at)
    user_msg = insert_chat_message(conn, "user", user_content, None, user_id=user_id,
                                   created_at=ts)
    assistant_msg = insert_chat_message(
        conn, "assistant", assistant_content, actions, user_id=user_id,
        created_at=ts + timedelta(microseconds=1),
    )
    return user_msg, assistant_msg


def get_recent_chat_messages(
    conn: sqlite3.Connection, limit: int = 20, *, user_id: str = DEFAULT_USER_ID
) -> list[ChatMessage]:
    """The last ``limit`` messages, returned oldest first."""
    rows = conn.execute(
        """
        SELECT * FROM (
            SELECT rowid AS rid, id, role, content, actions, created_at FROM chat_messages
            WHERE user_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?
        ) ORDER BY created_at, rid
        """,
        (user_id, int(limit)),
    ).fetchall()
    return [_chat(r) for r in rows]
