"""SimulatorDataSource and SimulatorLookup against a real cache."""

import asyncio
from datetime import date

import numpy as np
import pytest

from app.market.cache import PriceCache
from app.market.live_seeds import Seed, fetch_live_seeds
from app.market.market_hours import AlwaysOpenCalendar
from app.market.models import BaselineStatus, PriceStatus, ProviderStatus
from app.market.seed_prices import SEED_PRICES
from app.market.simulator import SimulatorDataSource, SimulatorLookup
from app.market.yahoo_quotes import YahooQuoteClient

from .conftest import FakeClock, et


def make(clock=None, **kw):
    clock = clock or FakeClock(et(2026, 11, 25, 11))
    cache = PriceCache("simulator", AlwaysOpenCalendar(), clock)
    kw.setdefault("live_seeds", False)
    src = SimulatorDataSource(
        cache, rng=np.random.default_rng(0), clock=clock, update_interval=0.01, **kw
    )
    return cache, src, clock


async def start(cache, src, tickers):
    for t in tickers:
        cache.track(t)
    await src.start(tickers)


async def test_start_seeds_cache_live_and_connected():
    cache, src, _ = make()
    await start(cache, src, ["AAPL", "GOOGL"])
    try:
        assert cache.provider_status() is ProviderStatus.CONNECTED
        v = cache.view("AAPL")
        assert v.price == SEED_PRICES["AAPL"] and v.status is PriceStatus.LIVE
        assert v.baseline_status is BaselineStatus.READY and v.daily_change_percent == 0.0
        assert v.source == "simulator"
    finally:
        await src.stop()
    assert cache.provider_status() is ProviderStatus.DISCONNECTED


async def test_loop_updates_prices_with_increasing_timestamps():
    cache, src, clock = make()
    await start(cache, src, ["AAPL"])
    try:
        ts0 = cache.get("AAPL").source_timestamp
        await asyncio.sleep(0.05)  # clock frozen: timestamps still strictly increase
        assert cache.get("AAPL").source_timestamp > ts0
        assert cache.get("AAPL").price != SEED_PRICES["AAPL"]
    finally:
        await src.stop()


async def test_stop_is_idempotent_and_halts_writes():
    cache, src, _ = make()
    await start(cache, src, ["AAPL"])
    await src.stop()
    await src.stop()
    v = cache.version
    await asyncio.sleep(0.03)
    assert cache.version == v


async def test_double_start_raises():
    cache, src, _ = make()
    await start(cache, src, ["AAPL"])
    try:
        with pytest.raises(RuntimeError):
            await src.start(["AAPL"])
    finally:
        await src.stop()


async def test_add_before_start_is_kept():
    """Review §4.7: add_ticker before start() used to be silently dropped."""
    cache, src, _ = make()
    cache.track("PYPL")
    await src.add_ticker("PYPL")
    await start(cache, src, ["AAPL"])
    try:
        assert set(src.get_tickers()) == {"AAPL", "PYPL"}
        assert cache.view("PYPL").status is PriceStatus.LIVE
    finally:
        await src.stop()


async def test_add_unknown_gets_random_price_and_remove_leaves_cache_alone():
    cache, src, _ = make()
    await start(cache, src, [])
    try:
        cache.track("ZZZZ")
        await src.add_ticker("ZZZZ")
        await src.add_ticker("ZZZZ")  # idempotent
        assert 50 <= cache.get("ZZZZ").price <= 300
        await src.remove_ticker("ZZZZ")
        assert "ZZZZ" not in src.get_tickers()
        assert cache.get("ZZZZ") is not None  # reconciliation untracks, not the provider
        cache.untrack("ZZZZ")
        await asyncio.sleep(0.03)
        assert cache.get("ZZZZ") is None  # and the loop never resurrects it
    finally:
        await src.stop()


async def test_seed_from_lookup_is_the_starting_price():
    cache, src, _ = make()
    lookup = SimulatorLookup(src, cache, clock=src._clock)
    await start(cache, src, [])
    try:
        batch = await lookup.lookup(["pypl"])
        res = batch.found["PYPL"]
        assert cache.get("PYPL") is None  # lookup has no side effects
        assert src.get_tickers() == []
        cache.track("PYPL")
        await src.add_ticker("PYPL", seed=res)
        assert cache.get("PYPL").price == res.price
    finally:
        await src.stop()


async def test_lookup_tracked_returns_current_price():
    cache, src, _ = make()
    await start(cache, src, ["AAPL"])
    try:
        batch = await SimulatorLookup(src, cache, clock=src._clock).lookup(["AAPL", "BRK-B"])
        assert batch.unknown == frozenset()
        assert batch.found["AAPL"].price == src.current_price("AAPL")
        assert "BRK.B" in batch.found
        assert cache.evaluate(batch.found["BRK.B"].as_quote()) is PriceStatus.LIVE
    finally:
        await src.stop()


async def test_rollover_at_4am_resets_baseline():
    clock = FakeClock(et(2026, 11, 25, 3, 59, 59))
    cache, src, _ = make(clock=clock)
    cache.track("AAPL")
    await src.start(["AAPL"])
    await src.stop()  # drive steps manually
    for _ in range(50):
        src.step_once()
    clock.t = et(2026, 11, 25, 4, 0, 1)
    src.step_once()
    q = cache.get("AAPL")
    assert q.previous_close_for_trading_date == date(2026, 11, 25)
    assert q.previous_close != SEED_PRICES["AAPL"]
    assert cache.view("AAPL").baseline_status is BaselineStatus.READY


# ── live seeds ────────────────────────────────────────────────────────────────
def _yahoo_json(rows):
    return lambda url, params, timeout: {"quoteResponse": {"result": rows}}


ROW = {
    "symbol": "AAPL",
    "quoteType": "EQUITY",
    "market": "us_market",
    "priceHint": 2,
    "regularMarketPrice": 231.5,
    "regularMarketTime": et(2026, 11, 25, 10),
    "regularMarketPreviousClose": 229.0,
}


async def test_live_seeds_used_when_enabled():
    client = YahooQuoteClient(fetch_json=_yahoo_json([ROW]))
    cache, src, _ = make(live_seeds=True, quote_client=client)
    await start(cache, src, ["AAPL", "MSFT"])
    try:
        assert cache.get("AAPL").price == 231.5
        assert cache.get("AAPL").previous_close == 229.0
        assert cache.get("MSFT").price == SEED_PRICES["MSFT"]  # not returned → static
    finally:
        await src.stop()


async def test_live_seeds_fall_back_on_failure():
    def boom(*a):
        raise TimeoutError

    client = YahooQuoteClient(fetch_json=boom)
    cache, src, _ = make(live_seeds=True, quote_client=client)
    await start(cache, src, ["AAPL"])
    try:
        assert cache.get("AAPL").price == SEED_PRICES["AAPL"]
    finally:
        await src.stop()


async def test_live_seeds_disabled_never_calls_network():
    calls = []
    client = YahooQuoteClient(fetch_json=lambda *a: calls.append(a) or {})
    cache, src, _ = make(live_seeds=False, quote_client=client)
    await start(cache, src, ["AAPL"])
    await src.stop()
    assert calls == []


async def test_fetch_live_seeds_shapes():
    client = YahooQuoteClient(fetch_json=_yahoo_json([ROW]))
    assert await fetch_live_seeds(client, ["AAPL"]) == {"AAPL": Seed(231.5, 229.0)}
    assert await fetch_live_seeds(client, []) == {}
