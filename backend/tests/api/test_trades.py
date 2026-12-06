"""Trade rules (PLAN.md §8) through the service layer."""

from datetime import date
from decimal import Decimal

import pytest

from app.db import repository as repo
from app.errors import ApiError
from app.portfolio.service import execute_trade, get_portfolio
from tests.api.conftest import build_ctx, started
from tests.helpers import et


def set_cash(ctx, cash):
    with ctx.db.transaction() as conn:
        repo.set_cash_balance(conn, cash)


def position(ctx, t):
    with ctx.db.read() as conn:
        return repo.get_position(conn, t)


async def err(coro) -> ApiError:
    with pytest.raises(ApiError) as e:
        await coro
    return e.value


@pytest.fixture
async def sim(tmp_path):
    return await started(build_ctx(tmp_path, watchlist=["AAPL", "MSFT"]),
                         {"AAPL": 190.5, "MSFT": 420.0})


class TestBuySell:
    async def test_buy_updates_cash_position_and_returns_portfolio(self, sim):
        res = await execute_trade(sim, "aapl", 10, "buy")
        assert res["trade"]["ticker"] == "AAPL" and res["trade"]["side"] == "buy"
        assert res["trade"]["quantity"] == 10.0 and res["trade"]["price"] == 190.5
        assert res["trade"]["executed_at"].endswith("Z")
        p = res["portfolio"]
        assert p["cash_balance"] == 8095.0
        assert p["positions"][0]["cost_basis"] == "1905.00"
        assert p["positions"][0]["avg_cost"] == "190.500000000000"
        assert p["total_value"] == 10000.0 and p["valuation_complete"] is True

    async def test_sell_at_loss_and_partial_basis(self, sim):
        await execute_trade(sim, "AAPL", 3, "buy")  # basis 571.50
        sim.cache.update("AAPL", 150.0)
        res = await execute_trade(sim, "AAPL", 1, "sell")
        assert res["portfolio"]["cash_balance"] == round(10000 - 571.5 + 150, 2)
        pos = position(sim, "AAPL")
        assert pos.quantity == 2.0
        assert pos.cost_basis == "381.000000000000"
        pv = res["portfolio"]["positions"][0]
        assert pv["unrealized_pnl"] == -81.0
        assert pv["avg_cost"] == "190.500000000000"

    async def test_full_liquidation_removes_row_and_basis(self, sim):
        await execute_trade(sim, "AAPL", 3, "buy")
        await execute_trade(sim, "AAPL", 1, "sell")
        await execute_trade(sim, "AAPL", 1, "buy")
        await execute_trade(sim, "AAPL", 3, "sell")
        assert position(sim, "AAPL") is None
        assert get_portfolio(sim)["positions"] == []

    async def test_insufficient_cash(self, sim):
        e = await err(execute_trade(sim, "MSFT", 100, "buy"))
        assert (e.status, e.code) == (409, "insufficient_cash")
        assert e.message == "Insufficient cash: need $42,000.00, have $10,000.00"

    async def test_insufficient_shares(self, sim):
        await execute_trade(sim, "AAPL", 1, "buy")
        e = await err(execute_trade(sim, "AAPL", 2, "sell"))
        assert e.code == "insufficient_shares"
        e = await err(execute_trade(sim, "NFLX", 1, "sell"))
        assert e.code == "insufficient_shares"
        assert "NFLX" not in sim.cache

    async def test_float_safe_comparison(self, sim):
        await execute_trade(sim, "AAPL", 0.1, "buy")
        await execute_trade(sim, "AAPL", 0.2, "buy")
        await execute_trade(sim, "AAPL", 0.3, "sell")
        assert position(sim, "AAPL") is None


class TestMinimumAndRounding:
    async def test_below_one_dollar_rejected(self, sim):
        e = await err(execute_trade(sim, "AAPL", 0.001, "buy"))
        assert e.code == "below_minimum_trade_value"
        assert e.message.startswith("Minimum trade value is $1")

    async def test_exact_notional_below_one_rejected_even_if_settlement_is_one(self, sim):
        sim.cache.update("AAPL", 0.99999)
        e = await err(execute_trade(sim, "AAPL", 1, "buy"))  # settlement rounds to $1.00
        assert e.code == "below_minimum_trade_value"

    async def test_full_position_sale_below_one_allowed(self, sim):
        await execute_trade(sim, "AAPL", 0.01, "buy")  # $1.905
        sim.cache.update("AAPL", 50.0)  # now worth $0.50
        res = await execute_trade(sim, "AAPL", 0.01, "sell")
        assert res["trade"]["quantity"] == 0.01
        assert position(sim, "AAPL") is None

    async def test_partial_sale_below_one_rejected(self, sim):
        await execute_trade(sim, "AAPL", 1, "buy")
        e = await err(execute_trade(sim, "AAPL", 0.001, "sell"))
        assert e.code == "below_minimum_trade_value"

    async def test_quantity_rounded_half_up_to_5dp(self, sim):
        res = await execute_trade(sim, "AAPL", 0.123455, "buy")
        assert res["trade"]["quantity"] == 0.12346

    @pytest.mark.parametrize("q", [0, -1, 0.000004, float("nan"), float("inf"), "5", True, None])
    async def test_invalid_quantity(self, sim, q):
        e = await err(execute_trade(sim, "AAPL", q, "buy"))
        assert (e.status, e.code) == (422, "validation_error")
        assert e.details[0]["field"] == "quantity"

    @pytest.mark.parametrize("side", ["BUY", "hold", "", None])
    async def test_invalid_side(self, sim, side):
        e = await err(execute_trade(sim, "AAPL", 1, side))
        assert e.code == "validation_error" and e.details[0]["field"] == "side"

    async def test_invalid_ticker(self, sim):
        e = await err(execute_trade(sim, "BTC-USD!", 1, "buy"))
        assert e.code == "validation_error"


class TestFractionalExample:
    async def test_plan_example(self, tmp_path):
        ctx = await started(build_ctx(tmp_path, watchlist=["XYZ"]), {"XYZ": 3.01})
        set_cash(ctx, 10.0)
        res = await execute_trade(ctx, "XYZ", 0.33333, "buy")
        p = res["portfolio"]
        assert p["cash_balance"] == 9.0
        pos = p["positions"][0]
        assert pos["cost_basis"] == "1.00"
        assert pos["avg_cost"] == "3.000030000300"
        assert pos["market_value"] == 1.0
        assert pos["unrealized_pnl"] == 0.0
        assert pos["unrealized_pnl_pct"] == 0.3323
        assert p["total_value"] == 10.0

    async def test_exactly_one_dollar_cash_funds_one_dollar_settlement(self, tmp_path):
        ctx = await started(build_ctx(tmp_path, watchlist=["XYZ"]), {"XYZ": 3.01})
        set_cash(ctx, 1.0)
        res = await execute_trade(ctx, "XYZ", 0.33333, "buy")
        assert res["portfolio"]["cash_balance"] == 0.0


class TestUntrackedBuys:
    async def test_untracked_buy_joins_tracking_after_commit(self, sim):
        sim.lookup.prices["PYPL"] = 61.25
        res = await execute_trade(sim, "pypl", 2, "buy")
        assert res["trade"]["price"] == 61.25
        assert "PYPL" in sim.cache and sim.cache.get_price("PYPL") == 61.25
        assert "PYPL" in sim.source.get_tickers()
        add_call = [c for c in sim.source.calls if c[:2] == ("add", "PYPL")][0]
        assert add_call[2] is not None  # pre-lock lookup handed to the provider
        assert sim.lookup.calls == [["PYPL"]]  # looked up exactly once

    async def test_unknown_symbol_no_side_effects(self, sim):
        sim.lookup.unsupported.add("BTCX")
        e = await err(execute_trade(sim, "BTCX", 1, "buy"))
        assert (e.status, e.code) == (404, "unknown_symbol")
        assert "BTCX" not in sim.cache and "BTCX" not in sim.source.get_tickers()

    async def test_provider_unavailable(self, sim):
        sim.lookup.fail = True
        e = await err(execute_trade(sim, "PYPL", 1, "buy"))
        assert (e.status, e.code) == (503, "provider_unavailable")
        assert e.message == "Couldn't reach the market data provider — try again"
        assert "PYPL" not in sim.cache

    async def test_rejected_buy_never_tracked(self, sim):
        sim.lookup.prices["BRK.A"] = 700000.0
        e = await err(execute_trade(sim, "BRK.A", 1, "buy"))
        assert e.code == "insufficient_cash"
        assert "BRK.A" not in sim.cache and sim.source.calls == []

    async def test_tracking_cap(self, tmp_path):
        ctx = await started(build_ctx(tmp_path, watchlist=["AAPL", "MSFT"], max_tracked=2),
                            {"AAPL": 1.0, "MSFT": 1.0})
        ctx.lookup.prices["PYPL"] = 10.0
        e = await err(execute_trade(ctx, "PYPL", 1, "buy"))
        assert (e.status, e.code) == (409, "tracking_limit_reached")
        assert "PYPL" not in ctx.cache
        await execute_trade(ctx, "AAPL", 5, "buy")  # tracked ticker still tradable


class TestRealProviderPrices:
    async def test_stale_price_rejected_while_open(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=["AAPL"])
        await ctx.coordinator.startup()
        ctx.cache.set_provider_status("connected")
        ctx.cache.update("AAPL", 190.0)
        ctx.cache.set_provider_status("reconnecting")
        e = await err(execute_trade(ctx, "AAPL", 1, "buy"))
        assert e.code == "price_unavailable_or_stale"
        assert e.message == "No fresh price for AAPL right now — try again in a moment"

    async def test_pending_price_rejected(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=["AAPL"])
        await ctx.coordinator.startup()
        ctx.cache.set_provider_status("connected")
        e = await err(execute_trade(ctx, "AAPL", 1, "buy"))
        assert e.code == "price_unavailable_or_stale"

    async def test_live_price_fills_while_open(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=["AAPL"])
        await ctx.coordinator.startup()
        ctx.cache.set_provider_status("connected")
        ctx.cache.update("AAPL", 190.123456)
        res = await execute_trade(ctx, "AAPL", 1, "buy")
        assert res["trade"]["price"] == 190.123456  # quote precision preserved

    async def test_closed_market_fills_at_verified_last_session_price(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, t0=et(2026, 11, 24, 21), watchlist=[])
        await ctx.coordinator.startup()
        ctx.lookup.prices["AAPL"] = 191.0
        ctx.lookup.session_date = date(2026, 11, 24)
        res = await execute_trade(ctx, "AAPL", 1, "buy")
        assert res["trade"]["price"] == 191.0
        assert ctx.cache.status("AAPL") == "live"

    async def test_closed_market_rejects_coverage_that_missed_close(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, t0=et(2026, 11, 24, 21), watchlist=[])
        await ctx.coordinator.startup()
        ctx.lookup.prices["AAPL"] = 191.0
        ctx.lookup.session_date = date(2026, 11, 23)  # older session
        e = await err(execute_trade(ctx, "AAPL", 1, "buy"))
        assert e.code == "price_unavailable_or_stale"
        assert "AAPL" not in ctx.cache

    async def test_open_market_untracked_buy_requires_connected_generation(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=[])
        await ctx.coordinator.startup()
        ctx.lookup.prices["AAPL"] = 191.0
        e = await err(execute_trade(ctx, "AAPL", 1, "buy"))  # provider disconnected
        assert e.code == "price_unavailable_or_stale"
        ctx.cache.set_provider_status("connected")
        res = await execute_trade(ctx, "AAPL", 1, "buy")
        assert res["trade"]["price"] == 191.0


class TestTradeSnapshots:
    async def test_trade_writes_snapshot(self, sim):
        await execute_trade(sim, "AAPL", 1, "buy")
        with sim.db.read() as conn:
            snaps = repo.get_snapshot_history(conn)
        assert [s.total_value for s in snaps] == [10000.0]

    async def test_trade_with_other_pending_holding_commits_without_snapshot(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=["AAPL", "MSFT"])
        await ctx.coordinator.startup()
        ctx.cache.set_provider_status("connected")
        ctx.cache.update("AAPL", 100.0)
        ctx.cache.update("MSFT", 400.0)
        await execute_trade(ctx, "MSFT", 1, "buy")
        with ctx.db.transaction() as conn:
            conn.execute("DELETE FROM portfolio_snapshots")
        ctx.cache.set_provider_status("reconnecting")
        ctx.cache.set_provider_status("connected")
        ctx.cache.update("AAPL", 101.0)  # MSFT now unverified
        res = await execute_trade(ctx, "AAPL", 1, "buy")
        assert res["trade"]["price"] == 101.0
        with ctx.db.read() as conn:
            assert repo.get_snapshot_history(conn) == []

    async def test_pending_holding_valued_as_null_never_zero(self, tmp_path):
        ctx = build_ctx(tmp_path, real=True, watchlist=["AAPL"])
        await ctx.coordinator.startup()
        with ctx.db.transaction() as conn:
            repo.upsert_position(conn, "AAPL", 1, Decimal("100"))
        await ctx.coordinator.reconcile()
        p = get_portfolio(ctx)
        assert p["valuation_complete"] is False
        assert p["total_value"] is None and p["market_value"] is None
        assert p["positions"][0]["current_price"] is None
        assert p["positions"][0]["price_status"] == "pending"
