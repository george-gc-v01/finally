"""Every provider honours the same MarketDataSource contract (review §4.7, §5.3)."""

import asyncio

import numpy as np
import pytest

from app.market.cache import PriceCache
from app.market.interface import MarketDataSource
from app.market.market_hours import AlwaysOpenCalendar, NyseCalendar
from app.market.massive_client import MassiveDataSource
from app.market.simulator import SimulatorDataSource
from app.market.yahoo_client import YahooDataSource
from app.market.yahoo_quotes import YahooQuoteClient

from .conftest import FakeConnector


class _NoSnapshots:
    def get_snapshot_all(self, market_type, tickers=None):
        return []


def build(kind, clock):
    if kind == "simulator":
        cache = PriceCache("simulator", AlwaysOpenCalendar(), clock)
        return cache, SimulatorDataSource(
            cache, live_seeds=False, rng=np.random.default_rng(0), clock=clock, update_interval=0.01
        )
    if kind == "yahoo":
        cache = PriceCache("yahoo", NyseCalendar(), clock)
        quotes = YahooQuoteClient(fetch_json=lambda *a: {"quoteResponse": {"result": []}})
        return cache, YahooDataSource(
            cache, quotes, connect=FakeConnector(), clock=clock, watchdog_every=3600
        )
    cache = PriceCache("massive", NyseCalendar(), clock)
    return cache, MassiveDataSource(
        "k", cache, client=_NoSnapshots(), clock=clock, poll_interval=0.01
    )


KINDS = ["simulator", "yahoo", "massive"]


@pytest.mark.parametrize("kind", KINDS)
async def test_contract(kind, clock):
    cache, src = build(kind, clock)
    assert isinstance(src, MarketDataSource) and src.name == kind

    await src.stop()  # stop before start is safe

    cache.track("PYPL")
    await src.add_ticker("PYPL")  # valid before start
    await src.add_ticker("PYPL")  # idempotent
    for t in ("AAPL", "MSFT"):
        cache.track(t)
    await src.start(["AAPL", "MSFT"])
    assert set(src.get_tickers()) == {"AAPL", "MSFT", "PYPL"}

    with pytest.raises(RuntimeError):
        await src.start(["AAPL"])

    await src.remove_ticker("NOPE")  # unknown: no-op
    await src.remove_ticker("MSFT")
    assert "MSFT" not in src.get_tickers()
    assert "MSFT" in cache.tracked()  # providers never untrack

    await asyncio.sleep(0.03)
    assert cache.update("GHOST", 1.0, source_timestamp=1.0).value == "rejected"
    assert "GHOST" not in cache.tracked()  # providers can't create membership

    await src.stop()
    await src.stop()
    v = cache.version
    await asyncio.sleep(0.03)
    assert cache.version == v  # no writes after stop()
    assert cache.provider_status().value == "disconnected"
