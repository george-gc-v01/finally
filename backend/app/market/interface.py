"""Abstract interfaces for market data providers and symbol lookup."""

from __future__ import annotations

from abc import ABC, abstractmethod

from .models import LookupResult


class ProviderUnavailableError(Exception):
    """The provider's symbol lookup itself failed (timeout, network, rate limit)."""


class MarketDataSource(ABC):
    """Lifecycle/subscription contract for market data providers.

    Providers write prices into the shared PriceCache for tracked tickers only.
    They never call ``PriceCache.track``/``untrack`` -- reconciliation owns
    membership -- and ``remove_ticker`` does not delete from the cache.
    All methods are idempotent.
    """

    name: str = "unknown"

    @abstractmethod
    async def start(self, tickers: list[str]) -> None:
        """Begin producing price updates for the given (already tracked) tickers."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop background tasks. Safe to call multiple times."""

    @abstractmethod
    async def add_ticker(self, ticker: str, lookup: LookupResult | None = None) -> None:
        """Add a ticker to the desired set. ``lookup`` is a successful pre-lock lookup
        that the provider may reuse instead of fetching the symbol again."""

    @abstractmethod
    async def remove_ticker(self, ticker: str) -> None:
        """Remove a ticker from the desired set (best-effort unsubscribe)."""

    @abstractmethod
    def get_tickers(self) -> list[str]:
        """Return the desired set of tickers."""


class SymbolLookup(ABC):
    """Side-effect-free batched validation and provisional quote retrieval.

    ``lookup`` returns one result per requested canonical ticker. Unsupported
    symbols come back with ``supported=False``. If the lookup itself fails it
    raises :class:`ProviderUnavailableError`. It never touches the cache or
    the provider's subscriptions.
    """

    @abstractmethod
    async def lookup(self, tickers: list[str]) -> dict[str, LookupResult]: ...
