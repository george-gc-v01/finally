"""Market data subsystem for FinAlly. Import from here, not from submodules.

md = create_market_data()          # reads MARKET_DATA_PROVIDER etc.; MarketConfigError
for t in tickers: md.cache.track(t)
await md.source.start(tickers)
md.cache.view("AAPL")              # QuoteView with status / age / daily change
md.cache.snapshot()                # SSE payload
await md.lookup.lookup(["PYPL"])   # side-effect-free validation + provisional quote
await md.source.stop()
"""

from . import market_hours
from .cache import PriceCache
from .errors import (
    InvalidTickerError,
    MarketConfigError,
    MarketError,
    ProviderUnavailableError,
    UnknownSymbolError,
)
from .factory import MarketData, create_market_data
from .interface import MarketDataSource, SymbolLookup, install_lookup
from .models import (
    MAX_TRACKED_TICKERS,
    BaselineStatus,
    LookupBatch,
    LookupResult,
    MarketState,
    PriceStatus,
    ProviderStatus,
    Quote,
    QuoteView,
    UpdateResult,
)
from .stream import create_stream_router
from .symbols import normalize_ticker

__all__ = [
    "market_hours",
    "PriceCache",
    "MarketData",
    "create_market_data",
    "MarketDataSource",
    "SymbolLookup",
    "install_lookup",
    "create_stream_router",
    "normalize_ticker",
    "InvalidTickerError",
    "MarketConfigError",
    "MarketError",
    "ProviderUnavailableError",
    "UnknownSymbolError",
    "MAX_TRACKED_TICKERS",
    "BaselineStatus",
    "LookupBatch",
    "LookupResult",
    "MarketState",
    "PriceStatus",
    "ProviderStatus",
    "Quote",
    "QuoteView",
    "UpdateResult",
]
