"""Schema SQL and the required-column contract (PLAN.md §7)."""

from __future__ import annotations

TABLES_SQL: dict[str, str] = {
    "users_profile": """
        CREATE TABLE IF NOT EXISTS users_profile (
            id           TEXT PRIMARY KEY DEFAULT 'default',
            cash_balance REAL NOT NULL DEFAULT 10000.0,
            created_at   TEXT NOT NULL
        )
    """,
    "watchlist": """
        CREATE TABLE IF NOT EXISTS watchlist (
            id       TEXT PRIMARY KEY,
            user_id  TEXT NOT NULL DEFAULT 'default',
            ticker   TEXT NOT NULL,
            added_at TEXT NOT NULL,
            UNIQUE (user_id, ticker)
        )
    """,
    "positions": """
        CREATE TABLE IF NOT EXISTS positions (
            id         TEXT PRIMARY KEY,
            user_id    TEXT NOT NULL DEFAULT 'default',
            ticker     TEXT NOT NULL,
            quantity   REAL NOT NULL,
            cost_basis TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (user_id, ticker)
        )
    """,
    "trades": """
        CREATE TABLE IF NOT EXISTS trades (
            id          TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL DEFAULT 'default',
            ticker      TEXT NOT NULL,
            side        TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
            quantity    REAL NOT NULL,
            price       REAL NOT NULL,
            executed_at TEXT NOT NULL
        )
    """,
    "portfolio_snapshots": """
        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id           TEXT PRIMARY KEY,
            user_id      TEXT NOT NULL DEFAULT 'default',
            total_value  REAL NOT NULL,
            bucket_start TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            UNIQUE (user_id, bucket_start)
        )
    """,
    "chat_messages": """
        CREATE TABLE IF NOT EXISTS chat_messages (
            id         TEXT PRIMARY KEY,
            user_id    TEXT NOT NULL DEFAULT 'default',
            role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            content    TEXT NOT NULL,
            actions    TEXT,
            created_at TEXT NOT NULL
        )
    """,
}

INDEXES_SQL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_trades_user_executed ON trades (user_id, executed_at)",
    "CREATE INDEX IF NOT EXISTS idx_snapshots_user_recorded "
    "ON portfolio_snapshots (user_id, recorded_at)",
    "CREATE INDEX IF NOT EXISTS idx_chat_user_created ON chat_messages (user_id, created_at)",
)

REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "users_profile": ("id", "cash_balance", "created_at"),
    "watchlist": ("id", "user_id", "ticker", "added_at"),
    "positions": ("id", "user_id", "ticker", "quantity", "cost_basis", "updated_at"),
    "trades": ("id", "user_id", "ticker", "side", "quantity", "price", "executed_at"),
    "portfolio_snapshots": ("id", "user_id", "total_value", "bucket_start", "recorded_at"),
    "chat_messages": ("id", "user_id", "role", "content", "actions", "created_at"),
}

# UNIQUE constraints the repository relies on (ON CONFLICT targets / INSERT OR IGNORE).
REQUIRED_UNIQUE: dict[str, tuple[str, ...]] = {
    "watchlist": ("user_id", "ticker"),
    "positions": ("user_id", "ticker"),
    "portfolio_snapshots": ("user_id", "bucket_start"),
}
