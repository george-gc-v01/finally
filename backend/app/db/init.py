"""Idempotent database initialization (PLAN.md §7)."""

from __future__ import annotations

import logging
import os
import sqlite3
import uuid

from .connection import Database, resolve_db_path
from .schema import INDEXES_SQL, REQUIRED_COLUMNS, REQUIRED_UNIQUE, TABLES_SQL
from .timeutil import to_iso, utc_now

logger = logging.getLogger(__name__)

DEFAULT_USER_ID = "default"
STARTING_CASH = 10000.0
DEFAULT_WATCHLIST: tuple[str, ...] = (
    "AAPL", "GOOGL", "MSFT", "AMZN", "TSLA", "NVDA", "META", "JPM", "V", "NFLX",
)


class IncompatibleSchemaError(RuntimeError):
    """An existing table lacks a column or constraint the app requires."""

    def __init__(self, table: str, problem: str, db_path: os.PathLike[str] | str) -> None:
        self.table = table
        self.problem = problem
        self.db_path = str(db_path)
        super().__init__(
            f"Incompatible database schema: table '{table}' {problem}. "
            f"Delete the database file ({self.db_path}) and restart to recreate it."
        )


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _unique_column_sets(conn: sqlite3.Connection, table: str) -> list[tuple[str, ...]]:
    sets: list[tuple[str, ...]] = []
    for idx in conn.execute(f"PRAGMA index_list({table})"):
        if not idx["unique"]:
            continue
        cols = tuple(r["name"] for r in conn.execute(f"PRAGMA index_info({idx['name']})"))
        sets.append(cols)
    return sets


def _check_schema(conn: sqlite3.Connection, db_path: os.PathLike[str] | str) -> None:
    for table, required in REQUIRED_COLUMNS.items():
        present = _table_columns(conn, table)
        missing = [c for c in required if c not in present]
        if missing:
            raise IncompatibleSchemaError(
                table, f"is missing column(s) {', '.join(missing)}", db_path
            )
    for table, cols in REQUIRED_UNIQUE.items():
        if not any(set(s) == set(cols) for s in _unique_column_sets(conn, table)):
            raise IncompatibleSchemaError(
                table, f"is missing the UNIQUE constraint on ({', '.join(cols)})", db_path
            )


def _seed(conn: sqlite3.Connection) -> None:
    now = to_iso(utc_now())
    cur = conn.execute(
        "INSERT OR IGNORE INTO users_profile (id, cash_balance, created_at) VALUES (?, ?, ?)",
        (DEFAULT_USER_ID, STARTING_CASH, now),
    )
    if cur.rowcount != 1:
        return  # profile existed: never refill the watchlist
    conn.executemany(
        "INSERT OR IGNORE INTO watchlist (id, user_id, ticker, added_at) VALUES (?, ?, ?, ?)",
        [(str(uuid.uuid4()), DEFAULT_USER_ID, t, now) for t in DEFAULT_WATCHLIST],
    )
    logger.info("Seeded default profile and %d watchlist tickers", len(DEFAULT_WATCHLIST))


def init_db(path: str | os.PathLike[str] | None = None) -> Database:
    """Open (creating if needed) and initialize the database. Safe on every startup.

    Raises :class:`IncompatibleSchemaError` if an existing table is incompatible.
    """
    db_path = resolve_db_path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = Database(db_path)
    with db.transaction() as conn:
        for sql in TABLES_SQL.values():
            conn.execute(sql)
        _check_schema(conn, db_path)
        for sql in INDEXES_SQL:
            conn.execute(sql)
        _seed(conn)
    logger.info("Database ready at %s", db_path)
    return db
