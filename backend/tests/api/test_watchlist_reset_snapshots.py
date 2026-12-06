"""Watchlist services, reset, and snapshot bucket rules."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.db import repository as repo
from app.errors import ApiError
from app.portfolio.service import (
    add_to_watchlist,
    execute_trade,
    get_history,
    get_watchlist,
    record_periodic_snapshot,
    remove_from_watchlist,
    reset_portfolio,
)
from tests.api.conftest import build_ctx, started


async def err(coro) -> ApiError:
    with pytest.raises(ApiError) as e:
        await coro
    return e.value


@pytest.fixture
async def sim(tmp_path):
    return await started(build_ctx(tmp_path, watchlist=["AAPL", "MSFT"]),
                         {"AAPL": 190.0, "MSFT": 420.0})


def snaps(ctx):
    with ctx.db.read() as conn:
        return repo.get_snapshot_history(conn, now=datetime(2026, 11, 25, tzinfo=UTC))


class TestWatchlist:
    async def test_add_normalizes_and_returns_seeded_price(self, sim):
        sim.lookup.prices["PYPL"] = 61.0
        item = await add_to_watchlist(sim, " pypl ")
        assert item["ticker"] == "PYPL" and item["price"] == 61.0 and item["status"] == "live"
        assert [w["ticker"] for w in get_watchlist(sim)] == ["AAPL", "MSFT", "PYPL"]
        assert "PYPL" in sim.source.get_tickers()

    async def test_duplicate_after_normalization(self, sim):
        sim.lookup.prices["BRK.B"] = 500.0
        await add_to_watchlist(sim, "brk-b")
        e = await err(add_to_watchlist(sim, "BRK.B"))
        assert (e.status, e.code) == (409, "already_exists")
        assert e.message == "BRK.B is already on the watchlist"
        assert sim.lookup.calls == [["BRK.B"]]  # already_exists checked before lookup

    async def test_unknown_and_unavailable(self, sim):
        sim.lookup.unsupported.add("BTCX")
        assert (await err(add_to_watchlist(sim, "BTCX"))).code == "unknown_symbol"
        sim.lookup.fail = True
        assert (await err(add_to_watchlist(sim, "PYPL"))).code == "provider_unavailable"
        assert "PYPL" not in sim.cache

    async def test_cap(self, tmp_path):
        ctx = await started(build_ctx(tmp_path, watchlist=["AAPL"], max_tracked=1))
        ctx.lookup.prices["PYPL"] = 1.0
        e = await err(add_to_watchlist(ctx, "PYPL"))
        assert e.code == "tracking_limit_reached"
        assert ctx.lookup.calls == []  # cap checked before lookup

    async def test_add_held_ticker_needs_no_lookup_or_slot(self, tmp_path):
        ctx = await started(build_ctx(tmp_path, watchlist=["AAPL"], max_tracked=2),
                            {"AAPL": 10.0})
        ctx.lookup.prices["PYPL"] = 10.0
        await execute_trade(ctx, "PYPL", 1, "buy")
        await remove_from_watchlist(ctx, "AAPL")  # frees a slot (unheld)
        n = len(ctx.lookup.calls)
        await add_to_watchlist(ctx, "PYPL")
        assert len(ctx.lookup.calls) == n

    async def test_remove(self, sim):
        await remove_from_watchlist(sim, "msft")
        assert "MSFT" not in sim.cache and "MSFT" not in sim.source.get_tickers()
        e = await err(remove_from_watchlist(sim, "MSFT"))
        assert (e.status, e.code) == (404, "not_found")

    async def test_remove_held_ticker_stays_tracked(self, sim):
        await execute_trade(sim, "AAPL", 1, "buy")
        await remove_from_watchlist(sim, "AAPL")
        assert "AAPL" in sim.cache and "AAPL" in sim.source.get_tickers()
        await execute_trade(sim, "AAPL", 1, "sell")
        assert "AAPL" not in sim.cache  # sell-to-zero untracks when not watched


class TestReset:
    async def test_reset_restores_state_and_keeps_watchlist(self, sim):
        sim.lookup.prices["PYPL"] = 50.0
        await execute_trade(sim, "PYPL", 2, "buy")
        await execute_trade(sim, "AAPL", 1, "buy")
        with sim.db.transaction() as conn:
            repo.insert_chat_message(conn, "user", "hi")
        epoch = sim.coordinator.portfolio_epoch
        p = await reset_portfolio(sim)
        assert p["cash_balance"] == 10000.0 and p["positions"] == []
        assert sim.coordinator.portfolio_epoch == epoch + 1
        with sim.db.read() as conn:
            assert repo.list_trades(conn) == []
            assert repo.get_recent_chat_messages(conn) == []
            assert repo.list_watchlist_tickers(conn) == ["AAPL", "MSFT"]
        assert [s["total_value"] for s in get_history(sim)] == [10000.0]
        assert "PYPL" not in sim.cache and "PYPL" not in sim.source.get_tickers()
        assert "AAPL" in sim.cache

    async def test_reset_idempotent(self, sim):
        await reset_portfolio(sim)
        await reset_portfolio(sim)
        assert len(get_history(sim)) == 1


class TestSnapshots:
    async def test_periodic_requires_all_holdings_live(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=["AAPL"])
        await ctx.coordinator.startup()
        with ctx.db.transaction() as conn:
            repo.upsert_position(conn, "AAPL", 1, Decimal("100"))
        await ctx.coordinator.reconcile()
        assert await record_periodic_snapshot(ctx) is False  # pending -> skipped
        ctx.cache.set_provider_status("connected")
        ctx.cache.update("AAPL", 120.0)
        ctx.cache.set_provider_status("reconnecting")
        assert await record_periodic_snapshot(ctx) is False  # stale -> skipped
        ctx.cache.set_provider_status("connected")
        ctx.cache.update("AAPL", 121.0)
        assert await record_periodic_snapshot(ctx) is True
        assert get_history(ctx)[-1]["total_value"] == 10121.0

    async def test_one_per_bucket_periodic_then_trade(self, sim, frozen):
        assert await record_periodic_snapshot(sim) is True
        frozen.advance(5)
        assert await record_periodic_snapshot(sim) is False  # same bucket
        frozen.advance(5)
        sim.cache.update("AAPL", 200.0)
        await execute_trade(sim, "AAPL", 10, "buy")
        rows = snaps(sim)
        assert len(rows) == 1
        assert rows[0].total_value == 10000.0
        assert rows[0].recorded_at == "2026-11-24T16:00:11.000000Z"

    async def test_trade_then_periodic_keeps_trade_entry(self, sim, frozen):
        await execute_trade(sim, "AAPL", 10, "buy")  # 10000
        sim.cache.update("AAPL", 250.0)
        frozen.advance(10)
        assert await record_periodic_snapshot(sim) is False
        rows = snaps(sim)
        assert len(rows) == 1 and rows[0].total_value == 10000.0
        assert rows[0].recorded_at == "2026-11-24T16:00:01.000000Z"

    async def test_periodic_then_reset_and_reset_then_periodic(self, sim, frozen):
        await execute_trade(sim, "AAPL", 10, "buy")
        sim.cache.update("AAPL", 250.0)
        frozen.advance(30)
        await record_periodic_snapshot(sim)  # 10600 in bucket 2
        frozen.advance(2)
        await reset_portfolio(sim)
        rows = snaps(sim)
        assert [(r.total_value, r.recorded_at) for r in rows] == [
            (10000.0, "2026-11-24T16:00:33.000000Z")]
        frozen.advance(2)
        assert await record_periodic_snapshot(sim) is False  # cannot replace reset entry
        assert snaps(sim)[0].recorded_at == "2026-11-24T16:00:33.000000Z"

    async def test_reset_then_trade_replaces(self, sim, frozen):
        await reset_portfolio(sim)
        frozen.advance(3)
        sim.cache.update("AAPL", 100.0)
        await execute_trade(sim, "AAPL", 1, "buy")
        sim.cache.update("AAPL", 150.0)
        frozen.advance(3)
        await execute_trade(sim, "AAPL", 1, "buy")
        rows = snaps(sim)
        assert len(rows) == 1
        assert rows[0].total_value == 10050.0
        assert rows[0].recorded_at == "2026-11-24T16:00:07.000000Z"

    async def test_history_ordered(self, sim, frozen):
        for _ in range(3):
            await record_periodic_snapshot(sim)
            frozen.advance(30)
        times = [h["recorded_at"] for h in get_history(sim)]
        assert times == sorted(times) and len(times) == 3
