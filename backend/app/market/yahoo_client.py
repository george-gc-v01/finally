"""Yahoo real-data provider: one shared WebSocket (owned loop) + batched REST.

The provider owns reconnects (a new socket per connect, its own 15s re-subscribe
heartbeat) instead of yfinance's AsyncWebSocket.listen(), which keeps dead sockets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date

from websockets.asyncio.client import connect as ws_connect

from . import market_hours as mh
from .cache import PriceCache
from .errors import ProviderUnavailableError
from .interface import MarketDataSource, SymbolLookup, cancel_tasks, install_lookup
from .models import (
    BaselineStatus,
    LookupBatch,
    LookupResult,
    PriceStatus,
    ProviderStatus,
    UpdateResult,
)
from .symbols import normalize_ticker, to_yahoo
from .yahoo_quotes import YahooQuoteClient, YahooRestQuote
from .yahoo_stream import decode_frame

logger = logging.getLogger(__name__)

YAHOO_WS_URL = "wss://streamer.finance.yahoo.com/?version=2"
HEARTBEAT_EVERY = 15.0
WATCHDOG_EVERY = 1.0
REPAIR_EVERY = 60.0
SUSPEND_GAP = 30.0  # wall-clock jump between watchdog ticks that counts as a coverage gap
STABLE_AFTER = 30.0  # a connection must live this long before backoff resets


class YahooDataSource(MarketDataSource):
    name = "yahoo"

    def __init__(
        self,
        cache: PriceCache,
        quotes: YahooQuoteClient,
        *,
        connect: Callable = ws_connect,
        url: str = YAHOO_WS_URL,
        backoff_initial: float = 1.0,
        backoff_max: float = 60.0,
        heartbeat_every: float = HEARTBEAT_EVERY,
        watchdog_every: float = WATCHDOG_EVERY,
        repair_every: float = REPAIR_EVERY,
        clock: Callable[[], float] = time.time,
        jitter: Callable[[], float] = lambda: random.uniform(0.8, 1.2),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._cache, self._quotes = cache, quotes
        self._connect, self._url = connect, url
        self._backoff_initial, self._backoff_max = backoff_initial, backoff_max
        self._heartbeat_every = heartbeat_every
        self._watchdog_every = watchdog_every
        self._repair_every = repair_every
        self._clock, self._jitter, self._sleep = clock, jitter, sleep
        self._desired: dict[str, None] = {}
        self._ws = None
        self._conn_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._hb_task: asyncio.Task | None = None
        self._refreshing: set[str] = set()
        self._bg: set[asyncio.Task] = set()
        self._last_expected: date | None = None
        self._stopping = False
        self._started = False

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(
        self, tickers: Sequence[str], seeds: Mapping[str, LookupResult] | None = None
    ) -> None:
        if self._started:
            raise RuntimeError("YahooDataSource already started")
        self._started = True
        self._desired.update(dict.fromkeys(tickers))
        seeds = seeds or {}
        for s in seeds.values():
            install_lookup(self._cache, s)
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)
        self._last_expected = mh.current_trading_date(self._clock())
        self._conn_task = asyncio.create_task(self._connection_loop(), name="yahoo-connection")
        self._watchdog_task = asyncio.create_task(self._watchdog(), name="yahoo-watchdog")
        self._spawn_refresh([t for t in self._desired if t not in seeds], reason="startup")
        logger.info("Yahoo provider started with %d tickers", len(self._desired))

    async def stop(self) -> None:
        self._stopping = True
        await cancel_tasks(self._conn_task, self._watchdog_task, self._hb_task, *self._bg)
        if self._ws is not None:
            await _quiet_close(self._ws)
        self._ws = None
        self._conn_task = self._watchdog_task = self._hb_task = None
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)

    async def add_ticker(self, ticker: str, seed: LookupResult | None = None) -> None:
        if ticker in self._desired:
            return
        self._desired[ticker] = None
        installed = (
            seed is not None and install_lookup(self._cache, seed) is not UpdateResult.REJECTED
        )
        await self._send({"subscribe": [to_yahoo(t) for t in self._desired]})
        view = self._cache.view(ticker)
        if self._started and (not installed or view is None or view.status is not PriceStatus.LIVE):
            self._spawn_refresh([ticker], reason="add")

    async def remove_ticker(self, ticker: str) -> None:
        if ticker not in self._desired:
            return
        del self._desired[ticker]
        await self._send({"unsubscribe": [to_yahoo(ticker)]})

    def get_tickers(self) -> list[str]:
        return list(self._desired)

    # ── connection loop (owns reconnects) ────────────────────────────────────
    async def _connection_loop(self) -> None:
        backoff = self._backoff_initial
        while not self._stopping:
            opened_at = None
            try:
                async with self._connect(
                    self._url, open_timeout=10, ping_interval=20, ping_timeout=20
                ) as ws:
                    self._ws, opened_at = ws, self._clock()
                    await ws.send(json.dumps({"subscribe": [to_yahoo(t) for t in self._desired]}))
                    self._on_connected()
                    self._hb_task = asyncio.create_task(self._heartbeat(ws), name="yahoo-heartbeat")
                    async for raw in ws:  # ends on a clean server close
                        self._on_frame(raw)
                logger.warning("Yahoo closed the stream")  # clean close == disconnect
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Yahoo stream error: %s", e)
            finally:
                await cancel_tasks(self._hb_task)
                self._hb_task, self._ws = None, None
            if self._stopping:
                break
            self._on_disconnected()
            if opened_at is not None and self._clock() - opened_at >= STABLE_AFTER:
                backoff = self._backoff_initial  # only after a stable connection
            delay = min(backoff, self._backoff_max) * self._jitter()
            logger.info("Reconnecting to Yahoo in %.1fs", delay)
            await self._sleep(delay)
            backoff = min(backoff * 2, self._backoff_max)

    async def _heartbeat(self, ws) -> None:
        """Re-send the full desired set every 15s. A failed send closes the socket,
        which ends `async for` and triggers a normal reconnect."""
        try:
            while True:
                await asyncio.sleep(self._heartbeat_every)
                await ws.send(json.dumps({"subscribe": [to_yahoo(t) for t in self._desired]}))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Yahoo heartbeat failed (%s); forcing reconnect", e)
            await _quiet_close(ws)

    async def _send(self, msg: dict) -> None:
        """Best effort. While down, the desired set is resubscribed on reconnect."""
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(json.dumps(msg))
        except Exception as e:
            logger.info("Yahoo send failed (%s); will resubscribe on reconnect", e)

    def _on_connected(self) -> None:
        # A gap was already opened by _on_disconnected (or this is the first connect,
        # where nothing is verified yet). Verify everything again in this generation.
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._cache.mark_activity(self._clock())
        self._spawn_refresh(list(self._desired), reason="connect")

    def _on_disconnected(self) -> None:
        self._cache.begin_coverage_gap("disconnect")
        self._cache.set_provider_status(ProviderStatus.RECONNECTING)

    # ── frames ───────────────────────────────────────────────────────────────
    def _on_frame(self, raw) -> None:
        now = self._clock()
        if self._cache.mark_activity(now):  # leaving degraded → coverage recovery
            self._spawn_refresh(list(self._desired), reason="degraded-recovery")
        tick = decode_frame(raw)
        if tick is None or tick.ticker not in self._desired:
            return
        baseline_pc = baseline_date = None
        session = tick.session or self._cache.market_state(now).session
        if tick.previous_close and session in ("regular", "post"):
            # Pre-market frames may still carry the older close; trust regular/post only.
            baseline_pc = tick.previous_close
            baseline_date = mh.session_for_timestamp(tick.source_timestamp)
        self._cache.update(
            tick.ticker,
            tick.price,
            source_timestamp=tick.source_timestamp,
            received_at=now,
            previous_close=baseline_pc,
            baseline_date=baseline_date,
            session_evidence=mh.session_for_timestamp(tick.source_timestamp),
        )

    # ── REST refresh (coverage recovery, baselines, seeding) ─────────────────
    def _spawn_refresh(self, tickers: Sequence[str], *, reason: str) -> None:
        todo = [t for t in tickers if t in self._desired and t not in self._refreshing]
        if not todo or self._stopping:
            return
        self._refreshing.update(todo)
        task = asyncio.create_task(self._refresh(todo, reason), name=f"yahoo-refresh-{reason}")
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _refresh(self, tickers: list[str], reason: str) -> None:
        gen = self._cache.coverage_generation  # captured BEFORE the call
        try:
            quotes = await self._quotes.fetch(tickers)
        except ProviderUnavailableError as e:
            logger.info("Yahoo refresh (%s) failed: %s; minute repair will retry", reason, e.cause)
            return
        finally:
            self._refreshing.difference_update(tickers)
        now = self._clock()
        expected = mh.current_trading_date(now)
        for t, q in quotes.items():
            if q.supported and t in self._desired:
                self._apply_rest(q, gen, now, expected)

    def _apply_rest(self, q: YahooRestQuote, gen: int, now: float, expected: date) -> UpdateResult:
        pc, pdate = q.baseline_for(expected)
        if q.price is None:
            self._cache.set_baseline(q.ticker, pc, pdate)
            return UpdateResult.REJECTED
        return self._cache.update(
            q.ticker,
            q.price,
            source_timestamp=q.price_time,
            received_at=now,
            generation=gen,
            previous_close=pc,
            baseline_date=pdate,
            session_evidence=q.session_evidence,
        )

    # ── watchdog: degraded, suspension, rollover, minute repair ──────────────
    async def _watchdog(self) -> None:
        last_tick = self._clock()
        next_repair = last_tick + self._repair_every
        while True:
            await asyncio.sleep(self._watchdog_every)
            try:
                now = self._clock()
                next_repair, last_tick = self.watchdog_tick(now, last_tick, next_repair)
            except Exception:
                logger.exception("Yahoo watchdog error")

    def watchdog_tick(
        self, now: float, last_tick: float, next_repair: float
    ) -> tuple[float, float]:
        """One watchdog pass. Returns (next_repair, last_tick). Testable without sleeping."""
        if now - last_tick > SUSPEND_GAP:
            self._on_suspend(now - last_tick)
            next_repair = now  # repair immediately
        self._cache.check_degraded(now)  # flips flag + bumps generation once per episode
        expected = mh.current_trading_date(now)
        if expected != self._last_expected:  # 04:00 ET rollover (or catch-up)
            logger.info("Trading date %s → %s: refreshing baselines", self._last_expected, expected)
            self._last_expected = expected
            next_repair = now
        if now >= next_repair:
            next_repair = now + self._repair_every
            self._repair(now)
        return next_repair, now

    def _on_suspend(self, gap: float) -> None:
        logger.warning("Clock jumped %.0fs (suspend?): treating as a coverage gap", gap)
        self._cache.begin_coverage_gap("suspend")
        if self._ws is not None:  # the socket is probably dead
            task = asyncio.create_task(_quiet_close(self._ws))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)

    def _repair(self, now: float) -> None:
        """One batched refresh for every symbol that isn't fully healthy:
        pending, stale/unverified, or a baseline not dated for today."""
        views = self._cache.views(now)
        need = [
            t
            for t, v in views.items()
            if t in self._desired
            and (v.status is not PriceStatus.LIVE or v.baseline_status is BaselineStatus.PENDING)
        ]
        if need:
            self._spawn_refresh(need, reason="repair")


async def _quiet_close(ws) -> None:
    try:
        await ws.close()
    except Exception:
        pass


class YahooLookup(SymbolLookup):
    """Validation (quoteType EQUITY/ETF on a US market) + provisional quotes. No side effects."""

    def __init__(
        self,
        quotes: YahooQuoteClient,
        cache: PriceCache,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._quotes, self._cache, self._clock = quotes, cache, clock

    async def lookup(self, symbols: Sequence[str]) -> LookupBatch:
        symbols = list(dict.fromkeys(normalize_ticker(s) for s in symbols))
        gen = self._cache.coverage_generation  # BEFORE the call
        quotes = await self._quotes.fetch(symbols)  # may raise ProviderUnavailableError → 503
        now = self._clock()
        expected = mh.current_trading_date(now)
        found: dict[str, LookupResult] = {}
        unknown: set[str] = set()
        for s in symbols:
            q = quotes.get(s)
            if q is None or not q.supported:
                unknown.add(s)
                continue
            pc, pdate = q.baseline_for(expected)
            found[s] = LookupResult(
                symbol=s,
                instrument_type=q.quote_type or "EQUITY",
                exchange=q.exchange,
                price=q.price,
                source="yahoo",
                source_timestamp=q.price_time,
                previous_close=pc,
                previous_close_for_trading_date=pdate,
                fetched_at=now,
                generation=gen,
                session_evidence=q.session_evidence,
            )
        return LookupBatch(found=found, unknown=frozenset(unknown))
