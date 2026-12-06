"""Yahoo Finance streaming provider (PLAN.md §6 Yahoo Provider).

The provider owns its connection loop instead of relying on
``yfinance.AsyncWebSocket.listen()``: every (re)connect opens a **new**
websocket, subscribes the full desired set, and runs the provider's own 15 s
re-subscribe heartbeat. Disconnects (errors, clean server closes, heartbeat
send failures) are retried with exponential backoff (1 s doubling to 60 s,
with jitter). Messages are decoded with yfinance's ``PricingData`` protobuf.

A clock task (every few seconds) detects ``degraded`` (no received frames for
60 s in the regular session, 10 min in pre/post) and runs a REST refresh, at
most once a minute, for tracked symbols that are not ``live`` or whose daily
baseline is not for the expected trading date (04:00 ET rollover, missed
rollovers after suspension/startup, failed-symbol retries).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from . import market_hours
from .cache import PriceCache
from .interface import MarketDataSource, ProviderUnavailableError
from .models import LookupResult
from .symbols import from_yahoo, to_yahoo
from .yahoo_rest import YahooRestClient

logger = logging.getLogger(__name__)

YAHOO_WS_URL = "wss://streamer.finance.yahoo.com/?version=2"
HEARTBEAT_INTERVAL = 15.0
BACKOFF_INITIAL = 1.0
BACKOFF_MAX = 60.0
REGULAR_QUIET_THRESHOLD = 60.0
EXTENDED_QUIET_THRESHOLD = 600.0
REFRESH_INTERVAL = 60.0
CHECK_INTERVAL = 5.0
CONNECT_TIMEOUT = 10.0

MARKET_HOURS_MAP = {0: "pre", 1: "regular", 2: "post"}

Connector = Callable[[], Awaitable[Any]]


async def _default_connect() -> Any:
    from websockets.asyncio.client import connect

    return await connect(YAHOO_WS_URL)


def decode_frame(raw: str | bytes) -> dict | None:
    """Decode one websocket frame into a PricingData dict (None if not pricing data)."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    try:
        envelope = json.loads(raw)
    except ValueError:
        return None
    encoded = envelope.get("message") if isinstance(envelope, dict) else None
    if not encoded:
        return None
    from google.protobuf.json_format import MessageToDict
    from yfinance.pricing_pb2 import PricingData

    try:
        msg = PricingData()
        msg.ParseFromString(base64.b64decode(encoded))
        return MessageToDict(msg, preserving_proto_field_name=True)
    except Exception:
        logger.debug("Undecodable Yahoo frame")
        return None


def parse_time_ms(value: Any) -> float | None:
    """Yahoo ``time`` is epoch milliseconds as a string or int -> float seconds."""
    if value is None:
        return None
    try:
        ms = int(value)
    except (TypeError, ValueError):
        try:
            ms = int(float(value))
        except (TypeError, ValueError):
            return None
    return ms / 1000.0 if ms > 0 else None


def quiet_threshold(session: str | None) -> float:
    return REGULAR_QUIET_THRESHOLD if session == "regular" else EXTENDED_QUIET_THRESHOLD


class YahooDataSource(MarketDataSource):
    name = "yahoo"

    def __init__(
        self,
        price_cache: PriceCache,
        rest: YahooRestClient | None = None,
        connect: Connector | None = None,
        clock: Callable[[], float] = time.time,
        heartbeat_interval: float = HEARTBEAT_INTERVAL,
        check_interval: float = CHECK_INTERVAL,
        refresh_interval: float = REFRESH_INTERVAL,
        backoff_initial: float = BACKOFF_INITIAL,
        backoff_max: float = BACKOFF_MAX,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._cache = price_cache
        self._rest = rest or YahooRestClient(clock=clock)
        self._connect = connect or _default_connect
        self._clock = clock
        self._heartbeat_interval = heartbeat_interval
        self._check_interval = check_interval
        self._refresh_interval = refresh_interval
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._sleep = sleep
        self._desired: set[str] = set()
        self._ws: Any = None
        self._run_task: asyncio.Task | None = None
        self._clock_task: asyncio.Task | None = None
        self._bg: set[asyncio.Task] = set()
        self._stopping = False
        self._ever_connected = False
        self._last_rx: float = 0.0
        self._connected_at: float = 0.0
        self._last_periodic_refresh: float = 0.0
        self._last_session: str | None = None
        self.connect_attempts = 0
        self.backoff_delays: list[float] = []

    # ---------------------------------------------------------------- lifecycle

    async def start(self, tickers: list[str]) -> None:
        self._desired = set(tickers)
        self._stopping = False
        # Seed immediately so tickers have a price even overnight/at weekends.
        await self.refresh(sorted(self._desired))
        self._last_periodic_refresh = self._clock()
        self._run_task = asyncio.create_task(self._run_loop(), name="yahoo-ws-loop")
        self._clock_task = asyncio.create_task(self._clock_loop(), name="yahoo-clock")
        logger.info("Yahoo provider started with %d tickers", len(tickers))

    async def stop(self) -> None:
        self._stopping = True
        for task in (self._run_task, self._clock_task, *self._bg):
            if task and not task.done():
                task.cancel()
        for task in (self._run_task, self._clock_task, *self._bg):
            if task:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._run_task = self._clock_task = None
        self._bg.clear()
        await self._close_ws()
        logger.info("Yahoo provider stopped")

    async def add_ticker(self, ticker: str, lookup: LookupResult | None = None) -> None:
        if ticker in self._desired:
            return
        self._desired.add(ticker)
        await self._send({"subscribe": [to_yahoo(ticker)]})
        # Reuse an applied pre-lock lookup; otherwise seed the new symbol now.
        if lookup is None or self._cache.status(ticker) != "live":
            self._spawn(self.refresh([ticker]))

    async def remove_ticker(self, ticker: str) -> None:
        if ticker not in self._desired:
            return
        self._desired.discard(ticker)
        await self._send({"unsubscribe": [to_yahoo(ticker)]})

    def get_tickers(self) -> list[str]:
        return sorted(self._desired)

    # ------------------------------------------------------------------- REST

    async def refresh(self, tickers: list[str]) -> list[str]:
        """Batched REST refresh in the current generation. Returns failed symbols."""
        tickers = [t for t in tickers if t in self._desired]
        if not tickers:
            return []
        gen = self._cache.generation
        try:
            results = await self._rest.fetch_quotes(tickers)
        except ProviderUnavailableError as exc:
            logger.warning("Yahoo REST refresh failed for %d symbols: %s", len(tickers), exc)
            return tickers
        failed = []
        for t in tickers:
            r = results.get(t)
            if r is None or not r.supported:
                failed.append(t)
                continue
            if r.previous_close and r.previous_close_date:
                self._cache.set_baseline(t, r.previous_close, r.previous_close_date)
            self._cache.apply_refresh(replace(r, generation=gen))
        return failed

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    # ------------------------------------------------------------ connection

    async def _send(self, message: dict) -> bool:
        """Best-effort send; the desired set is resubscribed on every reconnect anyway."""
        ws = self._ws
        if ws is None:
            return False
        try:
            await ws.send(json.dumps(message))
            return True
        except Exception as exc:
            logger.debug("Yahoo send failed: %s", exc)
            return False

    async def _close_ws(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    def _set_status(self, status: str) -> int:
        return self._cache.set_provider_status(status, now=self._clock())

    async def _run_loop(self) -> None:
        backoff = self._backoff_initial
        while not self._stopping:
            self.connect_attempts += 1
            connected = False
            try:
                ws = await asyncio.wait_for(self._connect(), timeout=CONNECT_TIMEOUT)
                self._ws = ws
                if self._desired:
                    await ws.send(json.dumps({"subscribe": [to_yahoo(t) for t in
                                                            sorted(self._desired)]}))
                now = self._clock()
                self._last_rx = now
                self._connected_at = now
                connected = True
                self._ever_connected = True
                backoff = self._backoff_initial
                self._set_status("connected")
                logger.info("Yahoo websocket connected (%d symbols)", len(self._desired))
                self._spawn(self.refresh(sorted(self._desired)))
                await self._listen(ws)
                logger.warning("Yahoo websocket closed by server")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Yahoo websocket error: %s", exc or type(exc).__name__)
            finally:
                await self._close_ws()
            if self._stopping:
                break
            self._set_status("reconnecting" if self._ever_connected else "disconnected")
            if connected:
                backoff = self._backoff_initial
            delay = min(backoff, self._backoff_max) * random.uniform(0.8, 1.2)
            delay = min(delay, self._backoff_max)
            self.backoff_delays.append(delay)
            await self._sleep(delay)
            backoff = min(backoff * 2, self._backoff_max)

    async def _listen(self, ws: Any) -> None:
        heartbeat = asyncio.create_task(self._heartbeat(ws), name="yahoo-heartbeat")
        try:
            async for raw in ws:
                self._on_frame(raw)
                if heartbeat.done():
                    break
            if heartbeat.done() and not heartbeat.cancelled():
                exc = heartbeat.exception()
                if exc:
                    raise exc
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await heartbeat

    async def _heartbeat(self, ws: Any) -> None:
        """Re-subscribe the desired set every 15 s; a send failure ends the connection."""
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            if self._desired:
                try:
                    await ws.send(json.dumps({"subscribe": [to_yahoo(t) for t in
                                                            sorted(self._desired)]}))
                except Exception:
                    with contextlib.suppress(Exception):
                        await ws.close()
                    raise

    # ---------------------------------------------------------------- frames

    def _on_frame(self, raw: Any) -> None:
        now = self._clock()
        self._last_rx = now  # any received frame counts as activity
        if self._cache.provider_status == "degraded":
            self._set_status("connected")
            self._spawn(self.refresh(sorted(self._desired)))
        msg = decode_frame(raw)
        if msg:
            self.handle_message(msg, now)

    def handle_message(self, msg: dict, now: float | None = None) -> bool:
        """Apply one decoded PricingData dict. Missing fields mean unknown, never zero."""
        now = self._clock() if now is None else now
        symbol = msg.get("id")
        if not symbol:
            return False
        ticker = from_yahoo(str(symbol))
        if ticker not in self._desired:
            return False
        try:
            price = float(msg.get("price") or 0)
        except (TypeError, ValueError):
            return False
        if price <= 0:
            return False
        ts = parse_time_ms(msg.get("time")) or now
        session = MARKET_HOURS_MAP.get(msg["market_hours"]) if "market_hours" in msg else None
        if session is None:
            session = market_hours.session_for_timestamp(ts)
        prev_close = prev_date = None
        try:
            pc = float(msg.get("previous_close") or 0)
        except (TypeError, ValueError):
            pc = 0.0
        if pc > 0 and session == "regular":
            d = market_hours.et_date(ts)
            if d == market_hours.expected_baseline_date(now):
                prev_close, prev_date = pc, d
        return self._cache.update(
            ticker,
            price,
            source_timestamp=ts,
            received_at=now,
            previous_close=prev_close,
            previous_close_date=prev_date,
            source="yahoo",
        )

    # ----------------------------------------------------------------- clock

    async def _clock_loop(self) -> None:
        while not self._stopping:
            try:
                await self.check(self._clock())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Yahoo clock check failed")
            await asyncio.sleep(self._check_interval)

    async def check(self, now: float) -> None:
        """Degraded detection, session-change bump, and periodic catch-up refresh."""
        market = market_hours.market_status(now)
        if market.session != self._last_session:
            self._last_session = market.session
            self._cache.touch()
        if self._cache.provider_status == "connected" and market.state == "open":
            ref = max(self._last_rx, self._connected_at, market_hours.session_start(now) or 0)
            if now - ref > quiet_threshold(market.session):
                logger.warning("Yahoo feed degraded: no frames for %.0fs", now - ref)
                self._set_status("degraded")
        if now - self._last_periodic_refresh >= self._refresh_interval:
            needs = self._needs_refresh(now)
            if needs:
                self._last_periodic_refresh = now
                await self.refresh(needs)

    def _needs_refresh(self, now: float) -> list[str]:
        out = []
        for t in sorted(self._desired):
            d = self._cache.serialize(t, now)
            if d is None:
                continue
            if d["baseline_status"] != "ready":
                out.append(t)
            elif d["status"] != "live" and self._cache.provider_status == "connected":
                out.append(t)
            elif d["status"] != "live" and market_hours.market_status(now).state == "closed":
                out.append(t)
        return out
