"""Tracking coordinator (PLAN.md §6 Tracked Tickers and Coordination).

The database is authoritative: tracked tickers = watchlist ∪ open positions.
Every mutation that can change the tracked set (watchlist add/remove, trades,
reset) and the periodic snapshot run under one ``asyncio.Lock``. Mutations
commit to the database first and then reconcile; reconciliation is the only
caller of ``PriceCache.track/untrack`` and of the provider's
``add_ticker/remove_ticker``.

``portfolio_epoch`` is bumped by a committed reset and invalidates in-flight
chat requests (PLAN.md §9).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Mapping
from typing import TypeVar

from app.db import Database, get_tracked_tickers
from app.errors import ChatInvalidatedError
from app.market import LookupResult, MarketDataSource, PriceCache

logger = logging.getLogger(__name__)

MAX_TRACKED = 50

T = TypeVar("T")


async def run_to_completion(aw: Awaitable[T]) -> T:
    """Await ``aw`` even if the current task is cancelled meanwhile; re-raise the
    cancellation only after it has finished (used for post-commit reconciliation)."""
    task = asyncio.ensure_future(aw)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.done():
                if task.cancelled():
                    raise
                result = task.result()
                cancelled = True
                break
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


class TrackingCoordinator:
    def __init__(
        self,
        db: Database,
        cache: PriceCache,
        source: MarketDataSource,
        max_tracked: int = MAX_TRACKED,
    ) -> None:
        self.db = db
        self.cache = cache
        self.source = source
        self.max_tracked = max_tracked
        self.lock = asyncio.Lock()
        self.portfolio_epoch = 0

    # ----------------------------------------------------------------- epoch

    async def capture_epoch(self) -> int:
        async with self.lock:
            return self.portfolio_epoch

    def check_epoch(self, expected_epoch: int | None) -> None:
        """Caller must hold the lock."""
        if expected_epoch is not None and expected_epoch != self.portfolio_epoch:
            raise ChatInvalidatedError()

    @contextlib.asynccontextmanager
    async def locked(self, expected_epoch: int | None = None) -> AsyncIterator[None]:
        async with self.lock:
            self.check_epoch(expected_epoch)
            yield

    def bump_epoch(self) -> int:
        """Caller must hold the lock (reset commit)."""
        self.portfolio_epoch += 1
        return self.portfolio_epoch

    # --------------------------------------------------------------- tracking

    def desired_tickers(self) -> list[str]:
        with self.db.read() as conn:
            return get_tracked_tickers(conn)

    async def startup(self) -> list[str]:
        """Reconcile from the database and start the provider."""
        async with self.lock:
            desired = self.desired_tickers()
            for t in desired:
                self.cache.track(t)
            await self.source.start(list(desired))
            logger.info("Tracking %d tickers: %s", len(desired), ", ".join(desired))
            return desired

    async def reconcile(self, lookups: Mapping[str, LookupResult | None] | None = None) -> None:
        """Bring the cache and provider in line with the committed tracked set.

        Caller must hold the lock. Runs to completion even if the caller is
        cancelled. ``lookups`` are successful pre-lock lookups to install
        (provisional quotes) and to hand to the provider.
        """
        await run_to_completion(self._reconcile(dict(lookups or {})))

    async def _reconcile(self, lookups: dict[str, LookupResult | None]) -> None:
        desired = set(self.desired_tickers())
        current = set(self.cache.tracked())
        provider_set = set(self.source.get_tickers())
        for t in sorted(desired - current):
            self.cache.track(t)
        for t in sorted(desired):
            lk = lookups.get(t)
            if t not in current and lk is not None and lk.supported:
                # Install the provisional quote; never overwrites a newer quote.
                self.cache.apply_refresh(lk)
            if t not in provider_set:
                try:
                    await self.source.add_ticker(t, lk)
                except Exception:
                    logger.exception("Provider add_ticker(%s) failed; kept in desired set", t)
        for t in sorted((current | provider_set) - desired):
            if t in provider_set:
                try:
                    await self.source.remove_ticker(t)
                except Exception:
                    logger.exception("Provider remove_ticker(%s) failed", t)
            self.cache.untrack(t)

    def tracked_count(self) -> int:
        return len(self.desired_tickers())
