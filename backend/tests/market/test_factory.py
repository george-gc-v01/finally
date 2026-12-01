import pytest

from app.market.errors import MarketConfigError
from app.market.factory import create_market_data
from app.market.massive_client import MassiveDataSource, MassiveLookup
from app.market.simulator import SimulatorDataSource, SimulatorLookup
from app.market.yahoo_client import YahooDataSource, YahooLookup


@pytest.mark.parametrize(
    "env", [{}, {"MARKET_DATA_PROVIDER": ""}, {"MARKET_DATA_PROVIDER": " Simulator "}]
)
def test_simulator_default(env):
    md = create_market_data(env)
    assert isinstance(md.source, SimulatorDataSource) and isinstance(md.lookup, SimulatorLookup)
    assert md.cache.provider_name == "simulator"
    assert md.source._live_seeds is True  # default on


def test_massive_key_alone_never_selects_massive():
    md = create_market_data({"MASSIVE_API_KEY": "abc"})
    assert isinstance(md.source, SimulatorDataSource)


@pytest.mark.parametrize("flag", ["false", "0", "no", "OFF"])
def test_live_seeds_flag(flag):
    md = create_market_data({"SIMULATOR_LIVE_SEEDS": flag})
    assert md.source._live_seeds is False and md.source._quotes is None


def test_yahoo():
    md = create_market_data({"MARKET_DATA_PROVIDER": "Yahoo "})
    assert isinstance(md.source, YahooDataSource) and isinstance(md.lookup, YahooLookup)
    assert md.cache.provider_name == "yahoo"


def test_massive_requires_key():
    with pytest.raises(
        MarketConfigError, match="MASSIVE_API_KEY is required for the massive provider"
    ):
        create_market_data({"MARKET_DATA_PROVIDER": "massive", "MASSIVE_API_KEY": "  "})


def test_massive_with_key():
    md = create_market_data({"MARKET_DATA_PROVIDER": "massive", "MASSIVE_API_KEY": "k"})
    assert isinstance(md.source, MassiveDataSource) and isinstance(md.lookup, MassiveLookup)


def test_unknown_provider_fails():
    with pytest.raises(MarketConfigError, match="Unknown MARKET_DATA_PROVIDER 'polygon'"):
        create_market_data({"MARKET_DATA_PROVIDER": "polygon"})


def test_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "yahoo")
    assert isinstance(create_market_data().source, YahooDataSource)
