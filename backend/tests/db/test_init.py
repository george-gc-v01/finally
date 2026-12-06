"""Database initialization: fresh file, idempotency, partial schema, incompatible schema."""

import sqlite3
from pathlib import Path

import pytest

from app.db import (
    DEFAULT_DB_PATH,
    DEFAULT_WATCHLIST,
    IncompatibleSchemaError,
    init_db,
    resolve_db_path,
)
from app.db import (
    repository as repo,
)

TABLES = {
    "users_profile", "watchlist", "positions", "trades", "portfolio_snapshots", "chat_messages",
}


def _tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


class TestPathResolution:
    def test_default_is_repo_db_folder(self, monkeypatch):
        monkeypatch.delenv("DB_PATH", raising=False)
        assert resolve_db_path() == DEFAULT_DB_PATH
        assert DEFAULT_DB_PATH.parent.name == "db"
        assert (DEFAULT_DB_PATH.parent.parent / "backend").is_dir()

    def test_empty_env_uses_default(self, monkeypatch):
        monkeypatch.setenv("DB_PATH", "   ")
        assert resolve_db_path() == DEFAULT_DB_PATH

    def test_env_var(self, monkeypatch, tmp_path):
        target = tmp_path / "x" / "custom.db"
        monkeypatch.setenv("DB_PATH", str(target))
        assert resolve_db_path() == target

    def test_explicit_beats_env(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DB_PATH", str(tmp_path / "env.db"))
        assert resolve_db_path(tmp_path / "arg.db") == tmp_path / "arg.db"

    def test_init_uses_env(self, monkeypatch, tmp_path):
        target = tmp_path / "nested" / "dir" / "env.db"
        monkeypatch.setenv("DB_PATH", str(target))
        db = init_db()
        assert db.path == target
        assert target.exists()


class TestFreshInit:
    def test_creates_file_dir_and_tables(self, tmp_path):
        path = tmp_path / "a" / "b" / "finally.db"
        init_db(path)
        assert path.exists()
        assert TABLES <= _tables(path)

    def test_seeds_profile_and_watchlist(self, db):
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 10000.0
            assert repo.list_watchlist_tickers(conn) == list(DEFAULT_WATCHLIST)
            assert repo.list_positions(conn) == []
            assert repo.list_trades(conn) == []
            assert repo.get_recent_chat_messages(conn) == []

    def test_default_watchlist_order_and_content(self):
        assert DEFAULT_WATCHLIST == (
            "AAPL", "GOOGL", "MSFT", "AMZN", "TSLA", "NVDA", "META", "JPM", "V", "NFLX",
        )


class TestIdempotency:
    def test_reinit_does_not_duplicate_seeds(self, tmp_path):
        path = tmp_path / "f.db"
        init_db(path)
        init_db(path)
        db = init_db(path)
        with db.read() as conn:
            assert conn.execute("SELECT COUNT(*) FROM users_profile").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] == 10

    def test_user_data_preserved(self, tmp_path):
        path = tmp_path / "f.db"
        db = init_db(path)
        with db.transaction() as conn:
            repo.set_cash_balance(conn, 1234.56)
            repo.upsert_position(conn, "AAPL", 2, "380.00")
            repo.remove_watchlist_ticker(conn, "TSLA")
            repo.add_watchlist_ticker(conn, "PYPL")
            repo.insert_trade(conn, "AAPL", "buy", 2, 190)
        db = init_db(path)
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 1234.56
            assert repo.get_position(conn, "AAPL").cost_basis == "380.00"
            tickers = repo.list_watchlist_tickers(conn)
            assert "TSLA" not in tickers and "PYPL" in tickers
            assert len(repo.list_trades(conn)) == 1

    def test_emptied_watchlist_not_refilled(self, tmp_path):
        path = tmp_path / "f.db"
        db = init_db(path)
        with db.transaction() as conn:
            for t in DEFAULT_WATCHLIST:
                repo.remove_watchlist_ticker(conn, t)
        db = init_db(path)
        with db.read() as conn:
            assert repo.list_watchlist_tickers(conn) == []


class TestPartialSchema:
    def test_missing_tables_are_created(self, tmp_path):
        path = tmp_path / "partial.db"
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE users_profile (id TEXT PRIMARY KEY DEFAULT 'default', "
                "cash_balance REAL NOT NULL DEFAULT 10000.0, created_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO users_profile VALUES ('default', 500.0, '2026-01-01T00:00:00.000000Z')"
            )
        db = init_db(path)
        assert TABLES <= _tables(path)
        with db.read() as conn:
            # existing profile kept, and therefore the watchlist is not seeded
            assert repo.get_cash_balance(conn) == 500.0
            assert repo.list_watchlist_tickers(conn) == []

    def test_missing_profile_row_reseeded(self, tmp_path):
        path = tmp_path / "f.db"
        db = init_db(path)
        with db.transaction() as conn:
            conn.execute("DELETE FROM users_profile")
            conn.execute("DELETE FROM watchlist")
        db = init_db(path)
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 10000.0
            assert repo.list_watchlist_tickers(conn) == list(DEFAULT_WATCHLIST)


class TestIncompatibleSchema:
    def test_missing_column_raises_clear_error(self, tmp_path):
        path = tmp_path / "bad.db"
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE positions (id TEXT PRIMARY KEY, user_id TEXT, ticker TEXT, "
                "quantity REAL, avg_cost REAL, updated_at TEXT, UNIQUE(user_id, ticker))"
            )
        with pytest.raises(IncompatibleSchemaError) as exc_info:
            init_db(path)
        err = exc_info.value
        assert err.table == "positions"
        msg = str(err)
        assert "positions" in msg and "cost_basis" in msg
        assert "Delete the database file" in msg and str(path) in msg

    def test_missing_unique_constraint_raises(self, tmp_path):
        path = tmp_path / "bad.db"
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE portfolio_snapshots (id TEXT PRIMARY KEY, user_id TEXT, "
                "total_value REAL, bucket_start TEXT, recorded_at TEXT)"
            )
        with pytest.raises(IncompatibleSchemaError, match="portfolio_snapshots"):
            init_db(path)

    def test_failed_init_writes_nothing(self, tmp_path):
        path = tmp_path / "bad.db"
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE chat_messages (id TEXT PRIMARY KEY, content TEXT)")
        with pytest.raises(IncompatibleSchemaError):
            init_db(path)
        assert _tables(path) == {"chat_messages"}

    def test_is_runtime_error(self):
        assert issubclass(IncompatibleSchemaError, RuntimeError)
