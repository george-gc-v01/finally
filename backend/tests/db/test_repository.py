"""Repository functions, transactions, snapshots, reset and chat persistence."""

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.db import (
    DEFAULT_WATCHLIST,
    bucket_start_for,
    parse_iso,
    to_iso,
)
from app.db import (
    repository as repo,
)

T0 = datetime(2026, 11, 24, 10, 0, 5, tzinfo=UTC)  # bucket 10:00:00


class BoomError(Exception):
    pass


# --------------------------------------------------------------------------- time helpers


class TestTime:
    def test_iso_format_sortable(self):
        assert to_iso(T0) == "2026-11-24T10:00:05.000000Z"
        assert parse_iso(to_iso(T0)) == T0

    def test_naive_treated_as_utc(self):
        assert to_iso(datetime(2026, 1, 1, 0, 0, 0)) == "2026-01-01T00:00:00.000000Z"

    def test_buckets(self):
        assert bucket_start_for(T0) == "2026-11-24T10:00:00Z"
        assert bucket_start_for(T0.replace(second=29, microsecond=999999)) == "2026-11-24T10:00:00Z"
        assert bucket_start_for(T0.replace(second=30)) == "2026-11-24T10:00:30Z"
        assert bucket_start_for(T0.replace(second=59)) == "2026-11-24T10:00:30Z"

    def test_bucket_converts_timezone(self):
        from zoneinfo import ZoneInfo

        ny = datetime(2026, 11, 24, 5, 0, 31, tzinfo=ZoneInfo("America/New_York"))
        assert bucket_start_for(ny) == "2026-11-24T10:00:30Z"


# --------------------------------------------------------------------------- transactions


class TestTransactions:
    def test_commit(self, db):
        with db.transaction() as conn:
            repo.set_cash_balance(conn, 5000)
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 5000.0

    def test_rollback_on_exception(self, db):
        with pytest.raises(BoomError):
            with db.transaction() as conn:
                repo.set_cash_balance(conn, 1.0)
                repo.upsert_position(conn, "AAPL", 1, "190")
                repo.insert_trade(conn, "AAPL", "buy", 1, 190)
                repo.upsert_trade_snapshot(conn, 10000)
                raise BoomError
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 10000.0
            assert repo.list_positions(conn) == []
            assert repo.list_trades(conn) == []
            assert repo.get_snapshot_history(conn) == []

    def test_rollback_on_sql_error_midway(self, db):
        with pytest.raises(ValueError):
            with db.transaction() as conn:
                repo.set_cash_balance(conn, 1.0)
                repo.insert_trade(conn, "AAPL", "hold", 1, 1)  # invalid side
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 10000.0

    def test_run_sync(self, db):
        assert db.run_sync(repo.get_cash_balance) == 10000.0

    async def test_run_in_thread(self, db):
        await db.run(repo.set_cash_balance, 42)
        assert await db.run(repo.get_cash_balance) == 42.0

    async def test_concurrent_run_calls_serialize(self, db):
        def bump(conn):
            cash = repo.get_cash_balance(conn)
            repo.set_cash_balance(conn, cash + 1)

        await asyncio.gather(*(db.run(bump) for _ in range(20)))
        assert db.run_sync(repo.get_cash_balance) == 10020.0

    def test_threads_with_immediate_transactions(self, db):
        def worker():
            for _ in range(10):
                with db.transaction() as conn:
                    cash = repo.get_cash_balance(conn)
                    repo.set_cash_balance(conn, cash - 1)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert db.run_sync(repo.get_cash_balance) == 9960.0

    def test_pragmas(self, db):
        with db.read() as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


# --------------------------------------------------------------------------- profile


class TestCash:
    def test_rounds_half_up_to_cents(self, db):
        with db.transaction() as conn:
            repo.set_cash_balance(conn, Decimal("1.005"))
            assert repo.get_cash_balance(conn) == 1.01
            repo.set_cash_balance(conn, Decimal("2.004"))
            assert repo.get_cash_balance(conn) == 2.0
            repo.set_cash_balance(conn, 1.005)  # float goes via str -> 1.005 -> 1.01
            assert repo.get_cash_balance(conn) == 1.01

    def test_rejects_nan(self, db):
        with db.transaction() as conn, pytest.raises(ValueError):
            repo.set_cash_balance(conn, float("nan"))

    def test_unknown_user(self, db):
        with db.read() as conn, pytest.raises(LookupError):
            repo.get_cash_balance(conn, user_id="nobody")


# --------------------------------------------------------------------------- watchlist


class TestWatchlist:
    def test_add_remove_contains(self, db):
        with db.transaction() as conn:
            assert repo.add_watchlist_ticker(conn, "PYPL") is True
            assert repo.add_watchlist_ticker(conn, "PYPL") is False
            assert repo.watchlist_contains(conn, "PYPL")
            assert repo.remove_watchlist_ticker(conn, "PYPL") is True
            assert repo.remove_watchlist_ticker(conn, "PYPL") is False
            assert not repo.watchlist_contains(conn, "PYPL")

    def test_insertion_order(self, db):
        with db.transaction() as conn:
            repo.add_watchlist_ticker(conn, "ZZZ")
            repo.add_watchlist_ticker(conn, "BRK.B")
            entries = repo.list_watchlist(conn)
        assert [e.ticker for e in entries] == [*DEFAULT_WATCHLIST, "ZZZ", "BRK.B"]
        assert entries[-1].added_at.endswith("Z")

    def test_readd_goes_to_end(self, db):
        with db.transaction() as conn:
            repo.remove_watchlist_ticker(conn, "AAPL")
            repo.add_watchlist_ticker(conn, "AAPL")
            assert repo.list_watchlist_tickers(conn)[-1] == "AAPL"


# --------------------------------------------------------------------------- positions


class TestPositions:
    def test_upsert_insert_and_update(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "AAPL", Decimal("10"), Decimal("1905.00"))
            p = repo.get_position(conn, "AAPL")
            assert (p.ticker, p.quantity, p.cost_basis) == ("AAPL", 10.0, "1905.00")
            repo.upsert_position(conn, "AAPL", 5, "952.500000000000")
            p = repo.get_position(conn, "AAPL")
            assert (p.quantity, p.cost_basis) == (5.0, "952.500000000000")
            assert len(repo.list_positions(conn)) == 1

    def test_cost_basis_stored_exactly(self, db):
        basis = Decimal("1.0033233000001234567")
        with db.transaction() as conn:
            repo.upsert_position(conn, "X", "0.33333", basis)
            assert Decimal(repo.get_position(conn, "X").cost_basis) == basis

    def test_quantity_rounded_to_5dp_half_up(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "X", Decimal("0.123455"), "1")
            assert repo.get_position(conn, "X").quantity == 0.12346

    def test_float_safe_quantity(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "X", 0.1 + 0.2, "1")
            q = repo.get_position(conn, "X").quantity
        assert Decimal(str(q)) == Decimal("0.3")

    def test_rejects_bad_basis(self, db):
        with db.transaction() as conn:
            with pytest.raises(ValueError):
                repo.upsert_position(conn, "X", 1, "-0.01")
            with pytest.raises(TypeError):
                repo.upsert_position(conn, "X", 1, 1.5)
            with pytest.raises(ValueError):
                repo.upsert_position(conn, "X", 1, "abc")
            with pytest.raises(ValueError):
                repo.upsert_position(conn, "X", 1, "Infinity")

    def test_rejects_zero_quantity(self, db):
        with db.transaction() as conn, pytest.raises(ValueError):
            repo.upsert_position(conn, "X", Decimal("0.000004"), "0")

    def test_zero_basis_allowed(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "X", 1, "0")
            assert repo.get_position(conn, "X").cost_basis == "0"

    def test_delete(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "AAPL", 1, "190")
            assert repo.delete_position(conn, "AAPL") is True
            assert repo.delete_position(conn, "AAPL") is False
            assert repo.get_position(conn, "AAPL") is None

    def test_list_sorted(self, db):
        with db.transaction() as conn:
            for t in ("TSLA", "AAPL", "MSFT"):
                repo.upsert_position(conn, t, 1, "1")
            assert [p.ticker for p in repo.list_positions(conn)] == ["AAPL", "MSFT", "TSLA"]


class TestTrackedTickers:
    def test_union_of_watchlist_and_positions(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "PYPL", 1, "60")
            repo.upsert_position(conn, "AAPL", 1, "190")  # also on watchlist
            repo.remove_watchlist_ticker(conn, "TSLA")
            tracked = repo.get_tracked_tickers(conn)
        expected = sorted((set(DEFAULT_WATCHLIST) - {"TSLA"}) | {"PYPL"})
        assert tracked == expected

    def test_held_ticker_stays_tracked_after_watchlist_removal(self, db):
        with db.transaction() as conn:
            repo.upsert_position(conn, "AAPL", 1, "190")
            repo.remove_watchlist_ticker(conn, "AAPL")
            assert "AAPL" in repo.get_tracked_tickers(conn)
            repo.delete_position(conn, "AAPL")
            assert "AAPL" not in repo.get_tracked_tickers(conn)


# --------------------------------------------------------------------------- trades


class TestTrades:
    def test_insert_and_list(self, db):
        with db.transaction() as conn:
            t1 = repo.insert_trade(conn, "AAPL", "buy", Decimal("10"), Decimal("191.7412"),
                                   executed_at=T0)
            t2 = repo.insert_trade(conn, "AAPL", "sell", 2.5, 192, executed_at=T0)
            trades = repo.list_trades(conn)
        assert t1.price == 191.7412  # quote precision preserved
        assert t1.executed_at == "2026-11-24T10:00:05.000000Z"
        assert [t.id for t in trades] == [t2.id, t1.id]  # newest first, rowid tiebreak
        assert trades[0].quantity == 2.5 and trades[0].side == "sell"

    def test_limit(self, db):
        with db.transaction() as conn:
            for _ in range(5):
                repo.insert_trade(conn, "AAPL", "buy", 1, 1)
            assert len(repo.list_trades(conn, limit=3)) == 3

    def test_invalid_side(self, db):
        with db.transaction() as conn, pytest.raises(ValueError):
            repo.insert_trade(conn, "AAPL", "short", 1, 1)


# --------------------------------------------------------------------------- snapshots


def _snaps(db):
    with db.read() as conn:
        return conn.execute(
            "SELECT total_value, bucket_start, recorded_at FROM portfolio_snapshots "
            "ORDER BY bucket_start"
        ).fetchall()


class TestSnapshots:
    def test_periodic_one_per_bucket(self, db):
        with db.transaction() as conn:
            assert repo.insert_periodic_snapshot(conn, 10000, recorded_at=T0) is True
            assert repo.insert_periodic_snapshot(conn, 99999, recorded_at=T0 + timedelta(seconds=10)) is False
            assert repo.insert_periodic_snapshot(conn, 10001, recorded_at=T0 + timedelta(seconds=30)) is True
        rows = _snaps(db)
        assert [(r[0], r[1]) for r in rows] == [
            (10000.0, "2026-11-24T10:00:00Z"),
            (10001.0, "2026-11-24T10:00:30Z"),
        ]

    def test_periodic_then_trade_replaces(self, db):
        t_trade = T0 + timedelta(seconds=7)
        with db.transaction() as conn:
            repo.insert_periodic_snapshot(conn, 10000, recorded_at=T0)
            repo.upsert_trade_snapshot(conn, 10050.5, recorded_at=t_trade)
        rows = _snaps(db)
        assert len(rows) == 1
        assert rows[0][0] == 10050.5 and rows[0][2] == to_iso(t_trade)

    def test_trade_then_periodic_kept(self, db):
        with db.transaction() as conn:
            repo.upsert_trade_snapshot(conn, 10050, recorded_at=T0)
            assert repo.insert_periodic_snapshot(conn, 1, recorded_at=T0 + timedelta(seconds=5)) is False
        rows = _snaps(db)
        assert len(rows) == 1 and rows[0][0] == 10050.0 and rows[0][2] == to_iso(T0)

    def test_trade_then_trade_latest_wins(self, db):
        with db.transaction() as conn:
            repo.upsert_trade_snapshot(conn, 1, recorded_at=T0)
            repo.upsert_trade_snapshot(conn, 2, recorded_at=T0 + timedelta(seconds=1))
        rows = _snaps(db)
        assert len(rows) == 1 and rows[0][0] == 2.0

    def test_periodic_then_reset(self, db):
        with db.transaction() as conn:
            repo.insert_periodic_snapshot(conn, 12345, recorded_at=T0)
            repo.reset_portfolio(conn, now=T0 + timedelta(seconds=3))
        rows = _snaps(db)
        assert len(rows) == 1
        assert rows[0][0] == 10000.0 and rows[0][2] == to_iso(T0 + timedelta(seconds=3))

    def test_reset_then_periodic_kept(self, db):
        with db.transaction() as conn:
            repo.reset_portfolio(conn, now=T0)
            assert repo.insert_periodic_snapshot(conn, 777, recorded_at=T0 + timedelta(seconds=2)) is False
        rows = _snaps(db)
        assert len(rows) == 1 and rows[0][0] == 10000.0 and rows[0][2] == to_iso(T0)

    def test_reset_then_trade_replaces(self, db):
        t_trade = T0 + timedelta(seconds=4)
        with db.transaction() as conn:
            repo.reset_portfolio(conn, now=T0)
            repo.upsert_trade_snapshot(conn, 9999.99, recorded_at=t_trade)
        rows = _snaps(db)
        assert len(rows) == 1 and rows[0][0] == 9999.99 and rows[0][2] == to_iso(t_trade)

    def test_total_value_rounded_half_up(self, db):
        with db.transaction() as conn:
            repo.insert_periodic_snapshot(conn, Decimal("10.005"), recorded_at=T0)
        assert _snaps(db)[0][0] == 10.01

    def test_history_window_and_order(self, db):
        now = T0
        with db.transaction() as conn:
            repo.insert_periodic_snapshot(conn, 1, recorded_at=now - timedelta(hours=25))
            repo.insert_periodic_snapshot(conn, 2, recorded_at=now - timedelta(hours=23))
            repo.insert_periodic_snapshot(conn, 3, recorded_at=now - timedelta(minutes=1))
            repo.insert_periodic_snapshot(conn, 4, recorded_at=now)
            hist = repo.get_snapshot_history(conn, now=now)
        assert [s.total_value for s in hist] == [2.0, 3.0, 4.0]
        assert hist[0].recorded_at < hist[1].recorded_at < hist[2].recorded_at

    def test_history_ties_ordered_by_id(self, db):
        with db.transaction() as conn:
            repo.insert_periodic_snapshot(conn, 1, recorded_at=T0)
            # different bucket key forced via raw insert sharing the same recorded_at
            conn.execute(
                "INSERT INTO portfolio_snapshots VALUES "
                "('00000000-0000-0000-0000-000000000000', 'default', 5, 'x', ?)",
                (to_iso(T0),),
            )
            hist = repo.get_snapshot_history(conn, now=T0)
        assert [s.id for s in hist] == sorted(s.id for s in hist)

    def test_history_default_now(self, db):
        with db.transaction() as conn:
            repo.insert_periodic_snapshot(conn, 10000)
            assert len(repo.get_snapshot_history(conn)) == 1


# --------------------------------------------------------------------------- reset


class TestReset:
    def _populate(self, db):
        with db.transaction() as conn:
            repo.set_cash_balance(conn, 123.45)
            repo.upsert_position(conn, "AAPL", 3, "570")
            repo.upsert_position(conn, "PYPL", 1, "60")
            repo.insert_trade(conn, "AAPL", "buy", 3, 190)
            repo.insert_periodic_snapshot(conn, 9000, recorded_at=T0 - timedelta(minutes=5))
            repo.save_chat_exchange(conn, "hi", "hello", [])
            repo.add_watchlist_ticker(conn, "SPY")

    def test_restores_starting_state(self, db):
        self._populate(db)
        with db.transaction() as conn:
            repo.reset_portfolio(conn, now=T0)
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 10000.0
            assert repo.list_positions(conn) == []
            assert repo.list_trades(conn) == []
            assert repo.get_recent_chat_messages(conn) == []
            hist = repo.get_snapshot_history(conn, now=T0)
            assert [(s.total_value, s.recorded_at) for s in hist] == [(10000.0, to_iso(T0))]
            # watchlist kept, including the user's addition
            assert repo.list_watchlist_tickers(conn) == [*DEFAULT_WATCHLIST, "SPY"]
            assert "PYPL" not in repo.get_tracked_tickers(conn)

    def test_idempotent(self, db):
        self._populate(db)
        for i in range(3):
            with db.transaction() as conn:
                repo.reset_portfolio(conn, now=T0 + timedelta(minutes=i))
        with db.read() as conn:
            assert conn.execute("SELECT COUNT(*) FROM portfolio_snapshots").fetchone()[0] == 1
            assert repo.get_cash_balance(conn) == 10000.0

    def test_atomic_on_failure(self, db):
        self._populate(db)
        with pytest.raises(BoomError):
            with db.transaction() as conn:
                repo.reset_portfolio(conn, now=T0)
                raise BoomError
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 123.45
            assert len(repo.list_positions(conn)) == 2
            assert len(repo.list_trades(conn)) == 1
            assert len(repo.get_recent_chat_messages(conn)) == 2


# --------------------------------------------------------------------------- chat


class TestChat:
    def test_exchange_roundtrip(self, db):
        actions = [
            {"index": 0, "type": "trade", "ticker": "NVDA", "side": "buy", "quantity": 5,
             "price": 875.2, "status": "executed", "error": None},
            {"index": 1, "type": "watchlist_add", "ticker": "PYPL", "status": "failed",
             "error": {"code": "already_exists", "message": "PYPL is already on the watchlist"}},
        ]
        with db.transaction() as conn:
            u, a = repo.save_chat_exchange(conn, "Buy 5 NVDA", "Done.", actions, created_at=T0)
        assert a.created_at > u.created_at
        with db.read() as conn:
            msgs = repo.get_recent_chat_messages(conn)
        assert [(m.role, m.content) for m in msgs] == [("user", "Buy 5 NVDA"), ("assistant", "Done.")]
        assert msgs[0].actions is None
        assert msgs[1].actions == actions

    def test_empty_actions_list_preserved(self, db):
        with db.transaction() as conn:
            repo.save_chat_exchange(conn, "hi", "hello", [])
            msgs = repo.get_recent_chat_messages(conn)
        assert msgs[1].actions == []

    def test_user_only_message(self, db):
        with db.transaction() as conn:
            repo.insert_chat_message(conn, "user", "failed request")
            msgs = repo.get_recent_chat_messages(conn)
        assert len(msgs) == 1 and msgs[0].role == "user" and msgs[0].actions is None

    def test_last_20_oldest_first(self, db):
        with db.transaction() as conn:
            for i in range(15):
                repo.save_chat_exchange(conn, f"u{i}", f"a{i}", [],
                                        created_at=T0 + timedelta(seconds=i))
            msgs = repo.get_recent_chat_messages(conn)
        assert len(msgs) == 20
        assert msgs[0].content == "u5" and msgs[-1].content == "a14"
        assert [m.role for m in msgs[:2]] == ["user", "assistant"]

    def test_same_timestamp_ordered_by_insertion(self, db):
        with db.transaction() as conn:
            for i in range(5):
                repo.insert_chat_message(conn, "user", f"m{i}", created_at=T0)
            msgs = repo.get_recent_chat_messages(conn, limit=3)
        assert [m.content for m in msgs] == ["m2", "m3", "m4"]

    def test_exchange_atomic(self, db):
        with pytest.raises(BoomError):
            with db.transaction() as conn:
                repo.save_chat_exchange(conn, "u", "a", [])
                raise BoomError
        with db.read() as conn:
            assert repo.get_recent_chat_messages(conn) == []

    def test_invalid_role(self, db):
        with db.transaction() as conn, pytest.raises(ValueError):
            repo.insert_chat_message(conn, "system", "x")

    def test_non_serializable_actions_rolls_back(self, db):
        with pytest.raises(TypeError):
            with db.transaction() as conn:
                repo.save_chat_exchange(conn, "u", "a", [object()])
        with db.read() as conn:
            assert repo.get_recent_chat_messages(conn) == []


# --------------------------------------------------------------------------- full trade pattern


class TestTradeTransactionPattern:
    def test_buy_then_full_sell(self, db):
        with db.transaction() as conn:
            cash = Decimal(str(repo.get_cash_balance(conn)))
            repo.set_cash_balance(conn, cash - Decimal("1905.00"))
            repo.upsert_position(conn, "AAPL", 10, Decimal("1905.00"))
            repo.insert_trade(conn, "AAPL", "buy", 10, 190.5, executed_at=T0)
            repo.upsert_trade_snapshot(conn, Decimal("10000.00"), recorded_at=T0)
        with db.transaction() as conn:
            cash = Decimal(str(repo.get_cash_balance(conn)))
            assert cash == Decimal("8095.00")
            repo.set_cash_balance(conn, cash + Decimal("1920.00"))
            repo.delete_position(conn, "AAPL")
            repo.insert_trade(conn, "AAPL", "sell", 10, 192, executed_at=T0 + timedelta(seconds=40))
        with db.read() as conn:
            assert repo.get_cash_balance(conn) == 10015.0
            assert repo.get_position(conn, "AAPL") is None
            assert len(repo.list_trades(conn)) == 2
            assert len(repo.get_snapshot_history(conn, now=T0)) == 1


class TestIsoStringTimestamps:
    def test_snapshot_accepts_iso_strings(self, db):
        with db.transaction() as conn:
            assert repo.insert_periodic_snapshot(conn, 1, recorded_at="2026-11-24T10:00:31Z")
            repo.upsert_trade_snapshot(conn, 2, recorded_at="2026-11-24T10:00:45Z")
            hist = repo.get_snapshot_history(conn, now="2026-11-24T10:01:00Z")
        assert [(s.total_value, s.bucket_start, s.recorded_at) for s in hist] == [
            (2.0, "2026-11-24T10:00:30Z", "2026-11-24T10:00:45.000000Z"),
        ]

    def test_reset_and_trade_accept_iso_strings(self, db):
        with db.transaction() as conn:
            repo.reset_portfolio(conn, now="2026-11-24T10:00:00+00:00")
            t = repo.insert_trade(conn, "AAPL", "buy", 1, 1, executed_at="2026-11-24T10:00:01.5Z")
            hist = repo.get_snapshot_history(conn, now="2026-11-24T10:00:02Z")
        assert t.executed_at == "2026-11-24T10:00:01.500000Z"
        assert hist[0].bucket_start == "2026-11-24T10:00:00Z"

    def test_naive_iso_string_is_utc(self):
        assert to_iso(parse_iso("2026-01-01T00:00:00")) == "2026-01-01T00:00:00.000000Z"
