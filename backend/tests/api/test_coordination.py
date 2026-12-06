"""Tracking coordinator: serialization, cancellation, epoch, reconnect resubscription."""

import asyncio

import pytest

from app.coordinator import run_to_completion
from app.errors import ApiError, ChatInvalidatedError
from app.portfolio.service import (
    add_to_watchlist,
    execute_trade,
    record_periodic_snapshot,
    remove_from_watchlist,
    reset_portfolio,
)
from tests.api.conftest import build_ctx, started


@pytest.fixture
async def sim(tmp_path):
    return await started(build_ctx(tmp_path, watchlist=["AAPL", "MSFT"]),
                         {"AAPL": 100.0, "MSFT": 400.0})


async def test_startup_tracks_watchlist_and_positions(tmp_path):
    from decimal import Decimal

    from app.db import repository as repo

    ctx = build_ctx(tmp_path, watchlist=["AAPL"])
    with ctx.db.transaction() as conn:
        repo.upsert_position(conn, "TSLA", 1, Decimal("250"))
    await ctx.coordinator.startup()
    assert sorted(ctx.cache.tracked()) == ["AAPL", "TSLA"]
    assert ctx.source.started and ctx.source.get_tickers() == ["AAPL", "TSLA"]


async def test_overlapping_mutations_never_untrack_held_ticker(sim):
    sim.lookup.prices["PYPL"] = 20.0
    await execute_trade(sim, "AAPL", 5, "buy")
    results = await asyncio.gather(
        execute_trade(sim, "AAPL", 2, "sell"),
        remove_from_watchlist(sim, "AAPL"),
        execute_trade(sim, "PYPL", 1, "buy"),
        record_periodic_snapshot(sim),
        execute_trade(sim, "AAPL", 1, "buy"),
        return_exceptions=True,
    )
    assert not [r for r in results if isinstance(r, Exception)]
    assert "AAPL" in sim.cache  # still held (4 shares)
    assert "PYPL" in sim.cache
    await asyncio.gather(execute_trade(sim, "AAPL", 4, "sell"), reset_portfolio(sim))
    assert "AAPL" not in sim.cache  # neither held nor watched
    assert "PYPL" not in sim.cache
    assert sorted(sim.cache.tracked()) == ["MSFT"]


async def test_snapshot_cannot_interleave_with_reset(sim):
    await execute_trade(sim, "AAPL", 10, "buy")
    sim.cache.update("AAPL", 500.0)
    await asyncio.gather(record_periodic_snapshot(sim), reset_portfolio(sim),
                         record_periodic_snapshot(sim))
    from app.portfolio.service import get_history

    hist = get_history(sim)
    # Whatever ran first, the reset leaves only its $10,000 entry (or a later
    # post-reset periodic one, which is also $10,000).
    assert hist and all(h["total_value"] == 10000.0 for h in hist)


async def test_cancelled_untracked_buy_before_commit_leaves_nothing(sim):
    sim.lookup.prices["PYPL"] = 20.0
    sim.lookup.gate = asyncio.Event()
    task = asyncio.create_task(execute_trade(sim, "PYPL", 1, "buy"))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "PYPL" not in sim.cache and sim.source.calls == []
    from app.portfolio.service import get_portfolio

    assert get_portfolio(sim)["positions"] == []


async def test_cancellation_after_commit_still_reconciles(sim):
    sim.lookup.prices["PYPL"] = 20.0
    gate = asyncio.Event()
    orig = sim.source.add_ticker

    async def slow_add(t, lookup=None):
        await gate.wait()
        await orig(t, lookup)

    sim.source.add_ticker = slow_add
    task = asyncio.create_task(execute_trade(sim, "PYPL", 1, "buy"))
    await asyncio.sleep(0.02)  # committed, reconciling
    task.cancel()
    await asyncio.sleep(0.01)
    assert not task.done()  # holds coordinator ownership until reconciliation finishes
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "PYPL" in sim.cache and "PYPL" in sim.source.get_tickers()
    assert not sim.coordinator.lock.locked()


async def test_concurrent_tracking_prefers_cache_quote(sim):
    from app.db import repository as repo

    sim.lookup.prices["PYPL"] = 20.0
    sim.lookup.gate = asyncio.Event()
    buy = asyncio.create_task(execute_trade(sim, "PYPL", 1, "buy"))
    await asyncio.sleep(0.01)  # buy is in its pre-lock lookup
    # Meanwhile PYPL becomes tracked (committed watchlist add) with an eligible cache quote.
    with sim.db.transaction() as conn:
        repo.add_watchlist_ticker(conn, "PYPL")
    async with sim.coordinator.lock:
        await sim.coordinator.reconcile()
    sim.cache.update("PYPL", 21.5)
    sim.lookup.gate.set()
    res = await buy
    assert res["trade"]["price"] == 21.5
    assert sim.cache.get_price("PYPL") == 21.5  # provisional quote did not overwrite


async def test_run_to_completion_reraises_cancel_after_finishing():
    done = []

    async def work():
        await asyncio.sleep(0.02)
        done.append(1)
        return 5

    async def caller():
        return await run_to_completion(work())

    t = asyncio.create_task(caller())
    await asyncio.sleep(0.005)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert done == [1]


class TestEpoch:
    async def test_locked_checks_epoch(self, sim):
        epoch = await sim.coordinator.capture_epoch()
        async with sim.coordinator.locked(expected_epoch=epoch):
            pass
        await reset_portfolio(sim)
        with pytest.raises(ChatInvalidatedError):
            async with sim.coordinator.locked(expected_epoch=epoch):
                pass

    async def test_mutations_with_stale_epoch_rejected(self, sim):
        epoch = await sim.coordinator.capture_epoch()
        await reset_portfolio(sim)
        sim.lookup.prices["NFLX"] = 600.0
        for coro in (execute_trade(sim, "AAPL", 1, "buy", expected_epoch=epoch),
                     add_to_watchlist(sim, "NFLX", expected_epoch=epoch),
                     remove_from_watchlist(sim, "AAPL", expected_epoch=epoch)):
            with pytest.raises(ChatInvalidatedError) as e:
                await coro
            assert e.value.code == "chat_invalidated_by_reset" and e.value.status == 409
        from app.portfolio.service import get_portfolio

        assert get_portfolio(sim)["positions"] == []

    async def test_current_epoch_allows_mutations(self, sim):
        epoch = await sim.coordinator.capture_epoch()
        res = await execute_trade(sim, "AAPL", 1, "buy", expected_epoch=epoch)
        assert res["trade"]["quantity"] == 1.0


class TestCapOrdering:
    async def test_unheld_removal_frees_slot_held_removal_does_not(self, tmp_path):
        ctx = await started(build_ctx(tmp_path, watchlist=["AAPL", "MSFT"], max_tracked=2),
                            {"AAPL": 10.0, "MSFT": 10.0})
        ctx.lookup.prices.update({"PYPL": 10.0, "NFLX": 10.0})
        await execute_trade(ctx, "MSFT", 1, "buy")
        await remove_from_watchlist(ctx, "MSFT")  # held: no slot freed
        with pytest.raises(ApiError) as e:
            await execute_trade(ctx, "PYPL", 1, "buy")
        assert e.value.code == "tracking_limit_reached"
        await remove_from_watchlist(ctx, "AAPL")  # unheld: frees a slot
        res = await execute_trade(ctx, "PYPL", 1, "buy")
        assert res["trade"]["ticker"] == "PYPL"
