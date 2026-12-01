"""Provider selection (PLAN §5). No fallback between providers."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass

from .cache import PriceCache
from .errors import MarketConfigError
from .interface import MarketDataSource, SymbolLookup
from .market_hours import AlwaysOpenCalendar, MarketCalendar, NyseCalendar
from .yahoo_quotes import YahooQuoteClient

logger = logging.getLogger(__name__)

_FALSE = {"false", "0", "no", "off"}
PROVIDERS = ("simulator", "yahoo", "massive")


@dataclass
class MarketData:
    """Everything the rest of the backend needs from the market module."""

    cache: PriceCache
    source: MarketDataSource
    lookup: SymbolLookup
    calendar: MarketCalendar


def create_market_data(env: Mapping[str, str] | None = None) -> MarketData:
    """Build the configured provider. Raises MarketConfigError on bad configuration.

    - MARKET_DATA_PROVIDER unset/empty/simulator → simulator (SIMULATOR_LIVE_SEEDS, default true)
    - yahoo   → Yahoo WebSocket + REST
    - massive → Massive REST poller; requires MASSIVE_API_KEY
    A MASSIVE_API_KEY on its own never selects Massive. Returns an unstarted source.
    """
    env = os.environ if env is None else env
    provider = (env.get("MARKET_DATA_PROVIDER") or "simulator").strip().lower() or "simulator"

    if provider == "simulator":
        from .simulator import SimulatorDataSource, SimulatorLookup

        live = (env.get("SIMULATOR_LIVE_SEEDS") or "true").strip().lower() not in _FALSE
        cal = AlwaysOpenCalendar()
        cache = PriceCache("simulator", cal)
        source = SimulatorDataSource(
            cache, live_seeds=live, quote_client=YahooQuoteClient() if live else None
        )
        logger.info("Market data provider: simulator (live seeds: %s)", live)
        return MarketData(cache, source, SimulatorLookup(source, cache), cal)

    if provider == "yahoo":
        from .yahoo_client import YahooDataSource, YahooLookup

        cal, quotes = NyseCalendar(), YahooQuoteClient()
        cache = PriceCache("yahoo", cal)
        logger.info("Market data provider: yahoo")
        return MarketData(cache, YahooDataSource(cache, quotes), YahooLookup(quotes, cache), cal)

    if provider == "massive":
        key = (env.get("MASSIVE_API_KEY") or "").strip()
        if not key:
            raise MarketConfigError("MASSIVE_API_KEY is required for the massive provider")
        from massive import RESTClient

        from .massive_client import REST_TIMEOUT, MassiveDataSource, MassiveLookup

        cal = NyseCalendar()
        client = RESTClient(
            api_key=key, connect_timeout=REST_TIMEOUT, read_timeout=REST_TIMEOUT, retries=1
        )
        cache = PriceCache("massive", cal)
        logger.info("Market data provider: massive")
        return MarketData(
            cache, MassiveDataSource(key, cache, client=client), MassiveLookup(client, cache), cal
        )

    raise MarketConfigError(
        f"Unknown MARKET_DATA_PROVIDER {provider!r} (expected simulator, yahoo or massive)"
    )
