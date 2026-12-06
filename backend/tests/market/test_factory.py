"""Tests for the MARKET_DATA_PROVIDER factory."""

import os
from unittest.mock import patch

import pytest

from app.market.cache import PriceCache
from app.market.factory import MarketConfigError, create_market_provider
from app.market.massive_client import MassiveDataSource, MassiveSymbolLookup
from app.market.simulator import SimulatorDataSource, SimulatorSymbolLookup
from app.market.yahoo import YahooDataSource
from app.market.yahoo_rest import YahooSymbolLookup

BASE = {"SIMULATOR_LIVE_SEEDS": "false"}


def _make(env):
    cache = PriceCache()
    with patch.dict(os.environ, {**BASE, **env}, clear=True):
        return cache, create_market_provider(cache)


class TestFactory:
    @pytest.mark.parametrize("env", [{}, {"MARKET_DATA_PROVIDER": ""},
                                     {"MARKET_DATA_PROVIDER": "  "},
                                     {"MARKET_DATA_PROVIDER": "simulator"},
                                     {"MARKET_DATA_PROVIDER": "Simulator"}])
    def test_simulator_default(self, env):
        cache, p = _make(env)
        assert isinstance(p.source, SimulatorDataSource)
        assert isinstance(p.lookup, SimulatorSymbolLookup)
        assert cache.provider_name == "simulator"
        assert cache.always_live

    def test_massive_key_alone_never_selects_massive(self):
        _, p = _make({"MASSIVE_API_KEY": "abc"})
        assert isinstance(p.source, SimulatorDataSource)

    def test_yahoo(self):
        cache, p = _make({"MARKET_DATA_PROVIDER": "yahoo"})
        assert isinstance(p.source, YahooDataSource)
        assert isinstance(p.lookup, YahooSymbolLookup)
        assert cache.provider_name == "yahoo"
        assert not cache.always_live
        assert cache.provider_status == "disconnected"

    def test_massive_with_key(self):
        cache, p = _make({"MARKET_DATA_PROVIDER": "massive", "MASSIVE_API_KEY": "k-123"})
        assert isinstance(p.source, MassiveDataSource)
        assert isinstance(p.lookup, MassiveSymbolLookup)
        assert p.source._api_key == "k-123"
        assert cache.provider_name == "massive"

    def test_massive_without_key_stops_startup(self):
        with pytest.raises(MarketConfigError, match="MASSIVE_API_KEY is required"):
            _make({"MARKET_DATA_PROVIDER": "massive"})

    def test_unknown_provider_stops_startup(self):
        with pytest.raises(MarketConfigError, match="Unknown MARKET_DATA_PROVIDER"):
            _make({"MARKET_DATA_PROVIDER": "bloomberg"})

    def test_live_seeds_flag(self):
        _, p = _make({"SIMULATOR_LIVE_SEEDS": "true"})
        assert p.source._live_seeds is True
        _, p = _make({"SIMULATOR_LIVE_SEEDS": "false"})
        assert p.source._live_seeds is False
