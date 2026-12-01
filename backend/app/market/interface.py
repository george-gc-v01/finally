"""Provider contracts: lifecycle/subscriptions and side-effect-free lookup."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, ClassVar

from .models import LookupBatch, LookupResult, UpdateResult

if TYPE_CHECKING:
    from .cache import PriceCache


class MarketDataSource(ABC):
    """Owns background work and the desired subscription set.

    Writes to the cache ONLY via update / set_baseline / set_provider_status /
    mark_activity / check_degraded / begin_coverage_gap. Never track/untrack:
    membership belongs to reconciliation. Tickers passed in are canonical.

    Lifecycle:
        cache.track(t) for t in tickers      # reconciliation
        await source.start(tickers)
        await source.add_ticker("TSLA")      # after cache.track("TSLA")
        await source.remove_ticker("GOOGL")  # then cache.untrack("GOOGL")
        await source.stop()
    """

    name: ClassVar[str]

    @abstractmethod
    async def start(
        self, tickers: Sequence[str], seeds: Mapping[str, LookupResult] | None = None
    ) -> None:
        """Start for the initial desired set. Called once, after every ticker was
        cache.track()-ed. Returns promptly; a real provider that can't connect
        reports disconnected/reconnecting and keeps retrying. Never raises for
        network problems. Raises RuntimeError if already started."""

    @abstractmethod
    async def stop(self) -> None:
        """Cancel tasks, close connections. Idempotent. No cache writes afterwards."""

    @abstractmethod
    async def add_ticker(self, ticker: str, seed: LookupResult | None = None) -> None:
        """Add to the desired set and best-effort subscribe. If `seed` (a successful
        pre-lock lookup) is given, install it instead of looking the symbol up again.
        Idempotent. Valid before start()."""

    @abstractmethod
    async def remove_ticker(self, ticker: str) -> None:
        """Drop from the desired set; best-effort unsubscribe. Never touches the cache."""

    @abstractmethod
    def get_tickers(self) -> list[str]:
        """The desired set (what a reconnect resubscribes)."""


class SymbolLookup(ABC):
    @abstractmethod
    async def lookup(self, symbols: Sequence[str]) -> LookupBatch:
        """Batched validation + provisional quotes for canonical symbols.

        - supported               → .found (price may be None)
        - confirmed unsupported   → .unknown           (API: 404 unknown_symbol)
        - the lookup itself fails → raise ProviderUnavailableError (API: 503)
        No cache writes, no subscriptions. Every network call: 5s timeout."""


async def cancel_tasks(*tasks: asyncio.Task | None) -> None:
    """Cancel and await tasks, swallowing their outcomes."""
    live = [t for t in tasks if t is not None and not t.done()]
    for t in live:
        t.cancel()
    await asyncio.gather(*live, return_exceptions=True)


def install_lookup(cache: PriceCache, s: LookupResult) -> UpdateResult:
    """Install a pre-lock lookup result as the ticker's quote, under the generation the
    lookup STARTED in, so it is rejected if a coverage gap happened meanwhile and never
    overwrites a newer quote. A supported symbol without a price contributes only its
    baseline."""
    if s.price is None:
        cache.set_baseline(s.symbol, s.previous_close, s.previous_close_for_trading_date)
        return UpdateResult.REJECTED
    return cache.update(
        s.symbol,
        s.price,
        source_timestamp=s.source_timestamp,
        received_at=s.fetched_at,
        generation=s.generation,
        previous_close=s.previous_close,
        baseline_date=s.previous_close_for_trading_date,
        session_evidence=s.session_evidence,
    )
