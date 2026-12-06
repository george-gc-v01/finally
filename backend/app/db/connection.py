"""SQLite connection management.

One short-lived connection per operation: each ``transaction()`` / ``read()``
opens a fresh connection, applies pragmas and closes it on exit. No connection
object is shared, so the API is safe from any thread (e.g. ``asyncio.to_thread``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

# backend/app/db/connection.py -> parents: db, app, backend, <repo root>
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = REPO_ROOT / "db" / "finally.db"

BUSY_TIMEOUT_MS = 5000


def resolve_db_path(path: str | os.PathLike[str] | None = None) -> Path:
    """Resolve the SQLite file location.

    Order: explicit ``path`` -> env ``DB_PATH`` (if non-empty) -> ``<repo>/db/finally.db``.
    Relative paths are resolved against the current working directory.
    """
    if path is None:
        env = os.environ.get("DB_PATH", "").strip()
        if env:
            path = env
    if path is None:
        return DEFAULT_DB_PATH
    return Path(path).expanduser().resolve()


class Database:
    """Handle to one SQLite file. Cheap to copy; holds no open connection."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._wal_checked = False
        self._use_wal = True

    def __repr__(self) -> str:
        return f"Database({str(self.path)!r})"

    def connect(self) -> sqlite3.Connection:
        """Open a configured connection in autocommit mode (caller closes it)."""
        conn = sqlite3.connect(
            self.path,
            timeout=BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,  # we manage BEGIN/COMMIT explicitly
            check_same_thread=True,
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA foreign_keys = ON")
            self._apply_journal_mode(conn)
            conn.execute("PRAGMA synchronous = NORMAL")
        except Exception:
            conn.close()
            raise
        return conn

    def _apply_journal_mode(self, conn: sqlite3.Connection) -> None:
        if not self._use_wal:
            return
        if self._wal_checked:
            # WAL is persistent in the file; nothing to do once it worked.
            return
        try:
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                logger.info("SQLite WAL unavailable (journal_mode=%s); using default journal", mode)
                self._use_wal = False
        except sqlite3.OperationalError as exc:  # e.g. filesystems without shared memory
            logger.warning("SQLite WAL could not be enabled (%s); using default journal", exc)
            self._use_wal = False
        self._wal_checked = True

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` ... commit on normal exit, rollback on exception."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """A connection for reads (autocommit; each statement sees committed data)."""
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def run_sync(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run ``fn(conn, *args, **kwargs)`` inside one transaction."""
        with self.transaction() as conn:
            return fn(conn, *args, **kwargs)

    async def run(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run ``fn(conn, *args, **kwargs)`` in one transaction in a worker thread.

        If the awaiting task is cancelled the worker still finishes (and commits).
        """
        return await asyncio.to_thread(self.run_sync, fn, *args, **kwargs)
