"""Factory for the market data provider selected by MARKET_DATA_PROVIDER."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from .cache import PriceCache
from .interface import MarketDataSource, SymbolLookup

logger = logging.getLogger(__name__)

PROVIDERS = ("simulator", "yahoo", "massive")


class MarketConfigError(RuntimeError):
    """Invalid provider configuration; stops startup."""


@dataclass
class MarketProvider:
    source: MarketDataSource
    lookup: SymbolLookup


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def selected_provider() -> str:
    name = os.environ.get("MARKET_DATA_PROVIDER", "").strip().lower()
    if not name:
        return "simulator"
    if name not in PROVIDERS:
        raise MarketConfigError(
            f"Unknown MARKET_DATA_PROVIDER={name!r}; expected one of: {', '.join(PROVIDERS)}"
        )
    return name


def create_market_provider(price_cache: PriceCache) -> MarketProvider:
    """Build the (unstarted) source and its SymbolLookup. No silent fallback.

    The presence of MASSIVE_API_KEY alone never selects Massive.
    """
    name = selected_provider()
    if name == "massive":
        api_key = os.environ.get("MASSIVE_API_KEY", "").strip()
        if not api_key:
            raise MarketConfigError("MASSIVE_API_KEY is required for the massive provider")
        from .massive_client import MassiveDataSource, MassiveSymbolLookup

        price_cache.configure("massive", always_live=False)
        logger.info("Market data provider: Massive")
        return MarketProvider(
            MassiveDataSource(api_key=api_key, price_cache=price_cache),
            MassiveSymbolLookup(api_key=api_key, price_cache=price_cache),
        )
    if name == "yahoo":
        from .yahoo import YahooDataSource
        from .yahoo_rest import YahooRestClient, YahooSymbolLookup

        price_cache.configure("yahoo", always_live=False)
        rest = YahooRestClient()
        logger.info("Market data provider: Yahoo")
        return MarketProvider(
            YahooDataSource(price_cache, rest=rest),
            YahooSymbolLookup(rest, generation=lambda: price_cache.generation),
        )
    from .simulator import SimulatorDataSource, SimulatorSymbolLookup

    price_cache.configure("simulator", always_live=True)
    live_seeds = _env_bool("SIMULATOR_LIVE_SEEDS", True)
    source = SimulatorDataSource(price_cache, live_seeds=live_seeds)
    logger.info("Market data provider: Simulator (live seeds: %s)", live_seeds)
    return MarketProvider(source, SimulatorSymbolLookup(source))


def create_market_data_source(price_cache: PriceCache) -> MarketDataSource:
    """Backwards-compatible helper returning only the source."""
    return create_market_provider(price_cache).source
