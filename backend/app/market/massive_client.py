"""Massive (Polygon.io) provider: REST snapshot poller (paid plans only) + lookup.

Minimal shared-contract adaptation (PLAN §6): previous close, source timestamps,
provider status, pending entries, SymbolLookup. No new features.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from massive import RESTClient

from . import market_hours as mh
from .cache import PriceCache
from .errors import ProviderUnavailableError
from .interface import MarketDataSource, SymbolLookup, cancel_tasks, install_lookup
from .models import LookupBatch, LookupResult, ProviderStatus
from .symbols import normalize_ticker

logger = logging.getLogger(__name__)

REST_TIMEOUT = 5.0


def to_unix_seconds(ts: int | float | None) -> float | None:
    """Massive epoch → seconds; detects ns / µs / ms / s by magnitude."""
    if not ts:
        return None
    ts = float(ts)
    if ts > 1e17:
        return ts / 1e9
    if ts > 1e14:
        return ts / 1e6
    if ts > 1e11:
        return ts / 1e3
    return ts


@dataclass(frozen=True, slots=True)
class MassiveQuote:
    ticker: str
    price: float
    source_timestamp: float | None
    previous_close: float | None
    day_populated: bool  # False right after the ~03:30 ET reset


def quote_from_snapshot(s) -> MassiveQuote | None:
    """Best price across plans: lastTrade (Developer+) → minute bar (Starter) → day bar.

    lastTrade.sip_timestamp and `updated` are nanoseconds; min.timestamp is ms.
    """
    ticker = getattr(s, "ticker", None)
    if not ticker:
        return None
    last_trade, minute, day, prev_day = (
        getattr(s, "last_trade", None),
        getattr(s, "min", None),
        getattr(s, "day", None),
        getattr(s, "prev_day", None),
    )
    price = ts = None
    if last_trade is not None and getattr(last_trade, "price", None):
        price, ts = last_trade.price, to_unix_seconds(getattr(last_trade, "sip_timestamp", None))
    elif minute is not None and getattr(minute, "close", None):
        price, ts = minute.close, to_unix_seconds(getattr(minute, "timestamp", None))
    elif day is not None and getattr(day, "close", None):
        price, ts = day.close, to_unix_seconds(getattr(s, "updated", None))
    if not price or price <= 0:
        return None
    prev = prev_day.close if prev_day is not None and getattr(prev_day, "close", None) else None
    return MassiveQuote(
        ticker=ticker,
        price=float(price),
        source_timestamp=ts,
        previous_close=float(prev) if prev else None,
        day_populated=bool(day is not None and getattr(day, "close", None)),
    )


def _classify(e: Exception) -> str | None:
    """'auth' | 'not_found' | None. massive's BadResponse message is the response body
    (e.g. {"status":"NOT_AUTHORIZED",...}), so match status words as well as codes."""
    text = str(e)
    if type(e).__name__ == "AuthError" or re.search(
        r"\b(401|403)\b|NOT_AUTHORIZED|not entitled", text, re.IGNORECASE
    ):
        return "auth"
    if re.search(r"\b404\b|NOT_FOUND", text):
        return "not_found"
    return None


class MassiveDataSource(MarketDataSource):
    """Polls the all-tickers snapshot endpoint for the desired set (one request per poll)."""

    name = "massive"

    def __init__(
        self,
        api_key: str,
        cache: PriceCache,
        *,
        poll_interval: float = 15.0,
        client: RESTClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client or RESTClient(
            api_key=api_key, connect_timeout=REST_TIMEOUT, read_timeout=REST_TIMEOUT, retries=1
        )
        self._cache, self._interval, self._clock = cache, poll_interval, clock
        self._tickers: dict[str, None] = {}
        self._task: asyncio.Task | None = None
        self._failing = False

    async def start(
        self, tickers: Sequence[str], seeds: Mapping[str, LookupResult] | None = None
    ) -> None:
        if self._task is not None:
            raise RuntimeError("MassiveDataSource already started")
        self._tickers.update(dict.fromkeys(tickers))
        for s in (seeds or {}).values():
            install_lookup(self._cache, s)
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)
        # The first poll runs inside the task: startup never blocks on the network.
        self._task = asyncio.create_task(self._loop(), name="massive-poller")
        logger.info(
            "Massive poller started: %d tickers, %.1fs interval", len(tickers), self._interval
        )

    async def stop(self) -> None:
        # Cancelling the task abandons any in-flight poll before its results are applied.
        await cancel_tasks(self._task)
        self._task = None
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)

    async def add_ticker(self, ticker: str, seed: LookupResult | None = None) -> None:
        self._tickers.setdefault(ticker, None)
        if seed is not None:
            install_lookup(self._cache, seed)  # otherwise it appears on the next poll

    async def remove_ticker(self, ticker: str) -> None:
        self._tickers.pop(ticker, None)  # the cache is reconciliation's job

    def get_tickers(self) -> list[str]:
        return list(self._tickers)

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception:
                logger.exception("Massive poll crashed")  # the loop never dies
            await asyncio.sleep(self._interval)

    async def poll_once(self) -> None:
        tickers = list(self._tickers)  # a copy: the worker thread never sees mutations
        if not tickers:
            return
        gen = self._cache.coverage_generation  # BEFORE the call
        try:
            snaps = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_snapshot_all, "stocks", tickers=tickers),
                timeout=REST_TIMEOUT + 1,
            )
        except Exception as e:
            self._on_failure(e)
            return
        now = self._clock()
        if self._failing:  # first success after a failure streak
            self._failing = False
            gen = self._cache.coverage_generation  # gap already opened; verify in the new one
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._cache.mark_activity(now)
        applied = 0
        for s in snaps or []:
            q = quote_from_snapshot(s)
            if q is None or q.ticker not in self._tickers:
                continue  # absent / empty / removed meanwhile: leave as is
            session = mh.session_for_timestamp(q.source_timestamp)
            bdate = session if q.day_populated else None  # prevDay applies to the day bar's session
            self._cache.update(
                q.ticker,
                q.price,
                source_timestamp=q.source_timestamp,
                received_at=now,
                generation=gen,
                previous_close=q.previous_close,
                baseline_date=bdate,
                session_evidence=session,
            )
            applied += 1
        logger.debug("Massive poll: %d/%d tickers", applied, len(tickers))

    def _on_failure(self, e: Exception) -> None:
        auth = _classify(e) == "auth"
        if not self._failing:
            self._failing = True
            self._cache.begin_coverage_gap("massive poll failed")
        self._cache.set_provider_status(
            ProviderStatus.DISCONNECTED if auth else ProviderStatus.RECONNECTING
        )
        if auth:
            logger.error(
                "Massive rejected the request (%s). The Basic plan has no snapshot access; "
                "the massive provider needs a paid plan.",
                e,
            )
        else:
            logger.warning("Massive poll failed: %s (retrying in %.0fs)", e, self._interval)


class MassiveLookup(SymbolLookup):
    """US stock/ETF check via ticker reference data, then a provisional snapshot."""

    SUPPORTED = frozenset({"CS", "ETF", "ADRC"})

    def __init__(
        self, client: RESTClient, cache: PriceCache, clock: Callable[[], float] = time.time
    ) -> None:
        self._client, self._cache, self._clock = client, cache, clock

    async def lookup(self, symbols: Sequence[str]) -> LookupBatch:
        symbols = list(dict.fromkeys(normalize_ticker(s) for s in symbols))
        gen = self._cache.coverage_generation
        details = await asyncio.gather(*(self._details(s) for s in symbols))
        supported = [s for s, d in zip(symbols, details, strict=True) if d is not None]
        unknown = frozenset(s for s, d in zip(symbols, details, strict=True) if d is None)
        quotes = await self._snapshots(supported)
        now = self._clock()
        found: dict[str, LookupResult] = {}
        for s, d in zip(symbols, details, strict=True):
            if d is None:
                continue
            q = quotes.get(s)
            session = mh.session_for_timestamp(q.source_timestamp) if q else None
            found[s] = LookupResult(
                symbol=s,
                instrument_type="ETF" if d.type == "ETF" else "EQUITY",
                exchange=d.primary_exchange,
                price=q.price if q else None,
                source="massive",
                source_timestamp=q.source_timestamp if q else None,
                previous_close=q.previous_close if q else None,
                previous_close_for_trading_date=session if q and q.day_populated else None,
                fetched_at=now,
                generation=gen,
                session_evidence=session,
            )
        return LookupBatch(found=found, unknown=unknown)

    async def _details(self, s: str):
        """Supported details, None if confirmed unsupported; raises 503 on transport failure."""
        try:
            d = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_ticker_details, s), REST_TIMEOUT
            )
        except Exception as e:
            if _classify(e) == "not_found":
                return None
            raise ProviderUnavailableError(type(e).__name__) from e
        ok = (
            getattr(d, "market", None) == "stocks"
            and getattr(d, "locale", None) == "us"
            and getattr(d, "active", None)
            and getattr(d, "type", None) in self.SUPPORTED
        )
        return d if ok else None

    async def _snapshots(self, symbols: list[str]) -> dict[str, MassiveQuote]:
        if not symbols:
            return {}
        try:
            snaps = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_snapshot_all, "stocks", tickers=symbols),
                REST_TIMEOUT,
            )
        except Exception as e:
            if _classify(e) == "auth":
                return {}  # plan lacks snapshots: supported, no price → trade 409
            raise ProviderUnavailableError(type(e).__name__) from e
        return {q.ticker: q for s in snaps or [] if (q := quote_from_snapshot(s))}
