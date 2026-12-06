"""Massive (Polygon.io) REST polling provider -- paid plans only.

Kept with minimal shared-contract adaptations: previous close (``prevDay.c``),
``source_timestamp``, provider status, pending entries (via reconciliation) and
a SymbolLookup that checks reference metadata and fetches a provisional
snapshot. No new Massive features.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import replace

from massive import RESTClient
from massive.rest.models import SnapshotMarketType

from . import market_hours
from .cache import PriceCache
from .interface import MarketDataSource, ProviderUnavailableError, SymbolLookup
from .models import LookupResult

logger = logging.getLogger(__name__)

MASSIVE_TIMEOUT = 5.0
SUPPORTED_TYPES = {"CS", "ETF", "ADRC", "PFD"}  # common stock, ETFs, ADRs, preferreds


def _snapshot_fields(snap) -> tuple[str, float, float | None, float | None]:
    """(ticker, price, source_timestamp seconds, previous close) from a snapshot object."""
    ticker = snap.ticker
    price = float(snap.last_trade.price)
    ts_raw = getattr(snap.last_trade, "timestamp", None)
    ts = None
    if isinstance(ts_raw, (int, float)) and ts_raw > 0:
        # Massive trade timestamps may be ms or ns; normalize to seconds.
        ts = ts_raw / 1e9 if ts_raw > 1e14 else ts_raw / 1000.0
    prev_close = None
    prev_day = getattr(snap, "prev_day", None)
    c = getattr(prev_day, "close", None) if prev_day is not None else None
    if isinstance(c, (int, float)) and c > 0:
        prev_close = float(c)
    return ticker, price, ts, prev_close


class MassiveDataSource(MarketDataSource):
    """Polls the all-tickers snapshot endpoint for every tracked ticker in one call."""

    name = "massive"

    def __init__(
        self,
        api_key: str,
        price_cache: PriceCache,
        poll_interval: float = 15.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._api_key = api_key
        self._cache = price_cache
        self._interval = poll_interval
        self._clock = clock
        self._tickers: list[str] = []
        self._task: asyncio.Task | None = None
        self._client: RESTClient | None = None
        self._ever_connected = False

    async def start(self, tickers: list[str]) -> None:
        self._client = RESTClient(api_key=self._api_key)
        self._tickers = list(tickers)
        await self._poll_once()
        self._task = asyncio.create_task(self._poll_loop(), name="massive-poller")
        logger.info("Massive poller started: %d tickers, %.1fs interval",
                    len(tickers), self._interval)

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._client = None
        logger.info("Massive poller stopped")

    async def add_ticker(self, ticker: str, lookup: LookupResult | None = None) -> None:
        if ticker not in self._tickers:
            self._tickers.append(ticker)

    async def remove_ticker(self, ticker: str) -> None:
        self._tickers = [t for t in self._tickers if t != ticker]

    def get_tickers(self) -> list[str]:
        return list(self._tickers)

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self._poll_once()

    async def _poll_once(self) -> None:
        if not self._tickers or not self._client:
            return
        try:
            snapshots = await asyncio.to_thread(self._fetch_snapshots)
        except Exception as e:
            logger.error("Massive poll failed: %s", e)
            self._cache.set_provider_status(
                "reconnecting" if self._ever_connected else "disconnected")
            return
        self._ever_connected = True
        self._cache.set_provider_status("connected")
        now = self._clock()
        baseline_date = market_hours.expected_baseline_date(now)
        for snap in snapshots:
            try:
                ticker, price, ts, prev_close = _snapshot_fields(snap)
            except (AttributeError, TypeError, ValueError) as e:
                logger.warning("Skipping snapshot for %s: %s", getattr(snap, "ticker", "???"), e)
                continue
            self._cache.update(
                ticker,
                price,
                source_timestamp=ts,
                received_at=now,
                previous_close=prev_close,
                previous_close_date=baseline_date if prev_close else None,
                source="massive",
            )

    def _fetch_snapshots(self) -> list:
        return self._client.get_snapshot_all(
            market_type=SnapshotMarketType.STOCKS,
            tickers=self._tickers,
        )


class MassiveSymbolLookup(SymbolLookup):
    """Reference-metadata validation plus a provisional snapshot per symbol."""

    def __init__(self, api_key: str, price_cache: PriceCache, client: RESTClient | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._client = client or RESTClient(api_key=api_key)
        self._cache = price_cache
        self._clock = clock

    def _lookup_one(self, ticker: str) -> LookupResult:
        now = self._clock()
        try:
            details = self._client.get_ticker_details(ticker)
        except Exception as exc:
            status = getattr(exc, "status", None) or getattr(
                getattr(exc, "response", None), "status_code", None)
            if status == 404 or "NOT_FOUND" in str(exc).upper():
                return LookupResult(ticker=ticker, supported=False, source="massive",
                                    fetched_at=now)
            raise
        supported = (
            str(getattr(details, "market", "")).lower() == "stocks"
            and str(getattr(details, "locale", "")).lower() == "us"
            and str(getattr(details, "type", "")).upper() in SUPPORTED_TYPES
        )
        if not supported:
            return LookupResult(ticker=ticker, supported=False, source="massive",
                                quote_type=getattr(details, "type", None), fetched_at=now)
        price = ts = prev_close = None
        try:
            snap = self._client.get_snapshot_ticker(SnapshotMarketType.STOCKS, ticker)
            _, price, ts, prev_close = _snapshot_fields(snap)
        except Exception as exc:  # supported, but no eligible price
            logger.info("Massive snapshot unavailable for %s: %s", ticker, exc)
        return LookupResult(
            ticker=ticker,
            supported=True,
            price=price,
            source_timestamp=ts,
            previous_close=prev_close,
            previous_close_date=market_hours.expected_baseline_date(now) if prev_close else None,
            quote_type=getattr(details, "type", None),
            exchange=getattr(details, "primary_exchange", None),
            source="massive",
            session_date=market_hours.et_date(ts) if ts else None,
            fetched_at=now,
        )

    async def lookup(self, tickers: list[str]) -> dict[str, LookupResult]:
        gen = self._cache.generation
        out: dict[str, LookupResult] = {}
        for t in tickers:
            try:
                r = await asyncio.wait_for(asyncio.to_thread(self._lookup_one, t),
                                           timeout=MASSIVE_TIMEOUT)
            except Exception as exc:
                raise ProviderUnavailableError(str(exc) or type(exc).__name__) from exc
            out[t] = replace(r, generation=gen)
        return out
