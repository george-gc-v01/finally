"""Integration tests for SimulatorDataSource, live seeds and SimulatorSymbolLookup."""

import asyncio

from app.market.cache import PriceCache
from app.market.interface import ProviderUnavailableError
from app.market.models import LookupResult
from app.market.seed_prices import SEED_PRICES
from app.market.simulator import SimulatorDataSource, SimulatorSymbolLookup


def _cache(*tickers: str) -> PriceCache:
    cache = PriceCache()
    for t in tickers:
        cache.track(t)
    return cache


class FakeRest:
    def __init__(self, results=None, fail=False):
        self.results = results or {}
        self.fail = fail
        self.calls = []

    async def fetch_quotes(self, tickers):
        self.calls.append(list(tickers))
        if self.fail:
            raise ProviderUnavailableError("down")
        return {t: self.results[t] for t in tickers if t in self.results}


class TestSimulatorDataSource:
    async def test_start_populates_cache_live(self):
        cache = _cache("AAPL", "GOOGL")
        source = SimulatorDataSource(price_cache=cache, update_interval=0.1)
        await source.start(["AAPL", "GOOGL"])
        try:
            d = cache.serialize("AAPL")
            assert d["price"] == SEED_PRICES["AAPL"]
            assert d["status"] == "live"
            assert d["baseline_status"] == "ready"
            assert d["previous_close"] == SEED_PRICES["AAPL"]
            assert cache.provider_status == "connected"
        finally:
            await source.stop()

    async def test_prices_update_over_time(self):
        cache = _cache("AAPL")
        source = SimulatorDataSource(price_cache=cache, update_interval=0.02)
        await source.start(["AAPL"])
        v = cache.version
        await asyncio.sleep(0.15)
        assert cache.version > v
        await source.stop()

    async def test_stop_is_idempotent(self):
        cache = _cache("AAPL")
        source = SimulatorDataSource(price_cache=cache, update_interval=0.1)
        await source.start(["AAPL"])
        await source.stop()
        await source.stop()

    async def test_untracked_ticker_never_enters_cache(self):
        cache = _cache("AAPL")
        source = SimulatorDataSource(price_cache=cache, update_interval=0.1)
        await source.start(["AAPL", "TSLA"])
        assert "TSLA" not in cache
        await source.stop()

    async def test_add_ticker_uses_lookup_price(self):
        cache = _cache("AAPL")
        source = SimulatorDataSource(price_cache=cache, update_interval=10)
        await source.start(["AAPL"])
        cache.track("ZZZ")
        await source.add_ticker("ZZZ", LookupResult("ZZZ", True, price=123.45))
        assert "ZZZ" in source.get_tickers()
        assert cache.get_price("ZZZ") == 123.45
        await source.stop()

    async def test_remove_ticker_does_not_touch_cache(self):
        cache = _cache("AAPL", "TSLA")
        source = SimulatorDataSource(price_cache=cache, update_interval=10)
        await source.start(["AAPL", "TSLA"])
        await source.remove_ticker("TSLA")
        assert "TSLA" not in source.get_tickers()
        assert "TSLA" in cache  # untracking is reconciliation's job
        await source.stop()

    async def test_unknown_ticker_random_seed_in_range(self):
        cache = _cache("QQQQ")
        source = SimulatorDataSource(price_cache=cache, update_interval=10)
        await source.start(["QQQQ"])
        assert 50 <= cache.get_price("QQQQ") <= 300
        await source.stop()


class TestLiveSeeds:
    async def test_live_seeds_used(self):
        rest = FakeRest({"AAPL": LookupResult("AAPL", True, price=201.5, previous_close=199.0)})
        cache = _cache("AAPL", "MSFT")
        source = SimulatorDataSource(cache, update_interval=10, live_seeds=True, rest=rest)
        await source.start(["AAPL", "MSFT"])
        assert cache.get_price("AAPL") == 201.5
        assert cache.serialize("AAPL")["previous_close"] == 199.0
        assert cache.get_price("MSFT") == SEED_PRICES["MSFT"]  # not returned -> static
        assert rest.calls == [["AAPL", "MSFT"]]  # one batched call
        await source.stop()

    async def test_falls_back_to_static_when_unreachable(self):
        rest = FakeRest(fail=True)
        cache = _cache("AAPL")
        source = SimulatorDataSource(cache, update_interval=10, live_seeds=True, rest=rest)
        await source.start(["AAPL"])
        assert cache.get_price("AAPL") == SEED_PRICES["AAPL"]
        await source.stop()

    async def test_disabled_never_calls_rest(self):
        rest = FakeRest(fail=True)
        cache = _cache("AAPL")
        source = SimulatorDataSource(cache, update_interval=10, live_seeds=False, rest=rest)
        await source.start(["AAPL"])
        assert rest.calls == []
        await source.stop()

    async def test_dynamic_add_seeded_from_yahoo(self):
        rest = FakeRest({"PYPL": LookupResult("PYPL", True, price=61.0, previous_close=60.0)})
        cache = _cache()
        source = SimulatorDataSource(cache, update_interval=10, live_seeds=True, rest=rest)
        await source.start([])
        cache.track("PYPL")
        await source.add_ticker("PYPL")
        assert cache.get_price("PYPL") == 61.0
        await source.stop()


class TestSimulatorLookup:
    async def test_accepts_any_wellformed_ticker(self):
        cache = _cache()
        source = SimulatorDataSource(cache, update_interval=10)
        await source.start([])
        lookup = SimulatorSymbolLookup(source)
        res = await lookup.lookup(["AAPL", "WXYZ"])
        assert res["AAPL"].supported and res["AAPL"].price == SEED_PRICES["AAPL"]
        assert res["WXYZ"].supported and 50 <= res["WXYZ"].price <= 300
        assert len(cache) == 0  # no side effects
        assert source.get_tickers() == []
        await source.stop()

    async def test_uses_current_price_for_tracked(self):
        cache = _cache("AAPL")
        source = SimulatorDataSource(cache, update_interval=10)
        await source.start(["AAPL"])
        res = await SimulatorSymbolLookup(source).lookup(["AAPL"])
        assert res["AAPL"].price == cache.get_price("AAPL")
        await source.stop()
