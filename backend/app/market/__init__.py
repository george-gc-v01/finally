"""Market data subsystem for FinAlly.

Public API:
    PriceCache            - Thread-safe price store with freshness/coverage tracking
    MarketDataSource      - Lifecycle/subscription interface for providers
    SymbolLookup          - Side-effect-free validation + provisional quote interface
    LookupResult          - Lookup result dataclass
    create_market_provider - Factory switching on MARKET_DATA_PROVIDER
    create_stream_router  - FastAPI router factory for the SSE endpoint
"""

from .cache import PriceCache
from .factory import MarketConfigError, create_market_data_source, create_market_provider
from .interface import MarketDataSource, ProviderUnavailableError, SymbolLookup
from .models import LookupResult, PriceUpdate
from .stream import create_stream_router

__all__ = [
    "LookupResult",
    "MarketConfigError",
    "MarketDataSource",
    "PriceCache",
    "PriceUpdate",
    "ProviderUnavailableError",
    "SymbolLookup",
    "create_market_data_source",
    "create_market_provider",
    "create_stream_router",
]
