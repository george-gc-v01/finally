"""YahooDataSource with a fake websocket and fake REST (no network)."""

import asyncio
import base64
import json
from datetime import date

import pytest
from yfinance.pricing_pb2 import PricingData

from app.market.cache import PriceCache
from app.market.interface import ProviderUnavailableError
from app.market.models import LookupResult
from app.market.yahoo import (
    YahooDataSource,
    decode_frame,
    parse_time_ms,
    quiet_threshold,
)
from tests.helpers import Clock, et

TUE = date(2026, 11, 24)
MON = date(2026, 11, 23)


def frame(symbol, price=None, time_ms=None, market_hours=None, previous_close=None) -> str:
    m = PricingData()
    m.id = symbol
    if price is not None:
        m.price = price
    if time_ms is not None:
        m.time = int(time_ms)
    if market_hours is not None:
        m.market_hours = market_hours
    if previous_close is not None:
        m.previous_close = previous_close
    return json.dumps({"type": "pricing",
                       "message": base64.b64encode(m.SerializeToString()).decode()})


class FakeWS:
    def __init__(self):
        self.sent: list[dict] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.fail_send = False

    async def send(self, data):
        if self.fail_send or self.closed:
            raise ConnectionError("send failed")
        self.sent.append(json.loads(data))

    async def close(self):
        self.closed = True
        self.queue.put_nowait(StopAsyncIteration)

    def push(self, item):
        self.queue.put_nowait(item)

    def server_close(self):
        self.queue.put_nowait(StopAsyncIteration)

    def error(self, exc=ConnectionError("reset")):
        self.queue.put_nowait(exc)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.queue.get()
        if item is StopAsyncIteration:
            raise StopAsyncIteration
        if isinstance(item, BaseException):
            raise item
        return item


class FakeConnector:
    def __init__(self, fail_first=0):
        self.sockets: list[FakeWS] = []
        self.fail_first = fail_first
        self.attempts = 0
        self.connected = asyncio.Event()

    async def __call__(self):
        self.attempts += 1
        if self.attempts <= self.fail_first:
            raise OSError("unreachable")
        ws = FakeWS()
        self.sockets.append(ws)
        self.connected.set()
        return ws

    async def wait_for(self, n, timeout=2.0):
        async def _w():
            while len(self.sockets) < n:
                await asyncio.sleep(0.005)
        await asyncio.wait_for(_w(), timeout)
        await asyncio.sleep(0.01)
        return self.sockets[n - 1]


class FakeRest:
    def __init__(self, results=None):
        self.results = results or {}
        self.calls: list[list[str]] = []
        self.fail = False

    async def fetch_quotes(self, tickers):
        self.calls.append(list(tickers))
        if self.fail:
            raise ProviderUnavailableError("down")
        return {t: self.results.get(t, LookupResult(t, False)) for t in tickers}


async def instant_sleep(_d):
    await asyncio.sleep(0)


def make(t0=None, tickers=("AAPL",), fail_first=0, rest=None):
    clock = Clock(t0 or et(2026, 11, 24, 11))
    cache = PriceCache(provider_name="yahoo", always_live=False, clock=clock)
    for t in tickers:
        cache.track(t)
    conn = FakeConnector(fail_first=fail_first)
    rest = rest or FakeRest()
    src = YahooDataSource(cache, rest=rest, connect=conn, clock=clock,
                          heartbeat_interval=3600, sleep=instant_sleep)
    src._desired = set(tickers)
    return src, cache, conn, rest, clock


async def run(src):
    task = asyncio.create_task(src._run_loop())
    return task


async def stop(src, task):
    src._stopping = True
    task.cancel()
    with pytest.raises((asyncio.CancelledError, Exception)):
        await task
    await src.stop()


class TestParsing:
    def test_parse_time_ms(self):
        assert parse_time_ms("1764000000123") == 1764000000.123
        assert parse_time_ms(1764000000000) == 1764000000.0
        assert parse_time_ms(None) is None
        assert parse_time_ms("junk") is None

    def test_decode_frame_omits_default_fields(self):
        d = decode_frame(frame("AAPL", 190.5, 1764000000000))
        assert d["id"] == "AAPL" and d["price"] == pytest.approx(190.5)
        assert "market_hours" not in d and "previous_close" not in d
        assert decode_frame("not json") is None
        assert decode_frame(json.dumps({"type": "heartbeat"})) is None

    def test_handle_message_time_ms_and_missing_fields(self):
        src, cache, *_ = make()
        cache.set_provider_status("connected")
        ts_ms = et(2026, 11, 24, 10, 59) * 1000
        assert src.handle_message(decode_frame(frame("AAPL", 190.25, ts_ms)))
        d = cache.serialize("AAPL")
        assert d["price"] == pytest.approx(190.25)
        assert d["source_timestamp"] == pytest.approx(ts_ms / 1000)
        assert d["status"] == "live"
        assert d["previous_close"] is None  # missing -> unknown, never zero

    def test_previous_close_from_stream_only_when_present(self):
        src, cache, *_ = make()
        cache.set_provider_status("connected")
        cache.set_baseline("AAPL", 188.0, TUE)
        ts_ms = et(2026, 11, 24, 10, 59) * 1000
        src.handle_message(decode_frame(frame("AAPL", 190.0, ts_ms, previous_close=0)))
        assert cache.serialize("AAPL")["previous_close"] == 188.0  # 0 keeps REST seed
        src.handle_message(decode_frame(frame("AAPL", 190.1, ts_ms + 1, market_hours=1,
                                              previous_close=189.0)))
        assert cache.serialize("AAPL")["previous_close"] == pytest.approx(189.0)

    def test_hyphen_symbol_and_untracked_ignored(self):
        src, cache, *_ = make(tickers=("BRK.B",))
        assert src.handle_message({"id": "BRK-B", "price": 500.0, "time": "1764000000000"})
        assert cache.get_price("BRK.B") == 500.0
        assert not src.handle_message({"id": "MSFT", "price": 1.0})
        assert "MSFT" not in cache
        assert not src.handle_message({"id": "BRK-B"})  # missing price

    def test_quiet_thresholds(self):
        assert quiet_threshold("regular") == 60
        assert quiet_threshold("pre") == 600
        assert quiet_threshold("post") == 600


class TestConnectionLoop:
    async def test_connect_subscribes_desired_set_and_streams(self):
        src, cache, conn, rest, clock = make(tickers=("AAPL", "BRK.B"))
        task = await run(src)
        ws = await conn.wait_for(1)
        assert ws.sent[0] == {"subscribe": ["AAPL", "BRK-B"]}
        assert cache.provider_status == "connected"
        ws.push(frame("AAPL", 191.0, clock.t * 1000))
        await asyncio.sleep(0.02)
        assert cache.status("AAPL") == "live"
        assert ["AAPL", "BRK.B"] in rest.calls  # recovery refresh on connect
        await stop(src, task)

    async def test_clean_server_close_reconnects_and_resubscribes_current_set(self):
        src, cache, conn, rest, clock = make()
        task = await run(src)
        ws1 = await conn.wait_for(1)
        ws1.fail_send = True
        await src.add_ticker("MSFT")  # send fails while socket is dying: no error
        ws1.server_close()
        ws2 = await conn.wait_for(2)
        assert ws2 is not ws1
        assert ws2.sent[0] == {"subscribe": ["AAPL", "MSFT"]}
        await stop(src, task)

    async def test_error_reconnects_with_exponential_backoff(self):
        src, cache, conn, rest, clock = make(fail_first=4)
        task = await run(src)
        await conn.wait_for(1)
        delays = src.backoff_delays[:4]
        assert len(delays) == 4
        for got, base in zip(delays, [1, 2, 4, 8]):
            assert base * 0.8 <= got <= base * 1.2
        assert cache.provider_status == "connected"
        ws = conn.sockets[0]
        ws.error()
        await conn.wait_for(2)
        # A successful connection resets the backoff to 1s.
        assert 0.8 <= src.backoff_delays[4] <= 1.2
        await stop(src, task)

    async def test_backoff_capped_at_60s(self):
        src, cache, conn, rest, clock = make(fail_first=10)
        task = await run(src)
        await conn.wait_for(1)
        assert max(src.backoff_delays) <= 60
        assert src.backoff_delays[-1] >= 48
        await stop(src, task)

    async def test_unreachable_at_startup_reports_disconnected(self):
        src, cache, conn, rest, clock = make(fail_first=1000)
        src._sleep = lambda d: asyncio.sleep(10)
        task = await run(src)
        await asyncio.sleep(0.05)
        assert cache.provider_status == "disconnected"
        await stop(src, task)

    async def test_disconnect_status_reconnecting_and_quotes_stale(self):
        src, cache, conn, rest, clock = make()
        src._sleep = lambda d: asyncio.sleep(10)  # stay in backoff
        task = await run(src)
        ws = await conn.wait_for(1)
        ws.push(frame("AAPL", 191.0, clock.t * 1000))
        await asyncio.sleep(0.02)
        assert cache.status("AAPL") == "live"
        ws.error()
        await asyncio.sleep(0.02)
        assert cache.provider_status == "reconnecting"
        assert cache.status("AAPL") == "stale"
        assert cache.get_price("AAPL") == pytest.approx(191.0)  # retained
        await stop(src, task)

    async def test_heartbeat_failure_reconnects(self):
        src, cache, conn, rest, clock = make()
        src._heartbeat_interval = 0.01
        task = await run(src)
        ws1 = await conn.wait_for(1)
        await asyncio.sleep(0.05)
        assert ws1.sent.count({"subscribe": ["AAPL"]}) >= 2  # own 15s heartbeat
        ws1.fail_send = True
        ws2 = await conn.wait_for(2)
        assert ws2.sent[0] == {"subscribe": ["AAPL"]}
        await stop(src, task)

    async def test_remove_ticker_unsubscribes(self):
        src, cache, conn, rest, clock = make(tickers=("AAPL", "MSFT"))
        task = await run(src)
        ws = await conn.wait_for(1)
        await src.remove_ticker("MSFT")
        assert {"unsubscribe": ["MSFT"]} in ws.sent
        assert src.get_tickers() == ["AAPL"]
        assert "MSFT" in cache  # cache untrack is reconciliation's job
        await stop(src, task)


class TestDegradedAndClock:
    async def _connected(self, t0):
        src, cache, conn, rest, clock = make(t0=t0)
        cache.set_provider_status("connected")
        src._last_rx = src._connected_at = clock.t
        src._last_periodic_refresh = clock.t
        return src, cache, clock, rest

    async def test_degraded_after_60s_in_regular(self):
        src, cache, clock, _ = await self._connected(et(2026, 11, 24, 11))
        clock.advance(59)
        await src.check(clock.t)
        assert cache.provider_status == "connected"
        clock.advance(2)
        await src.check(clock.t)
        assert cache.provider_status == "degraded"

    async def test_not_degraded_before_10_minutes_in_pre_or_post(self):
        for t0 in (et(2026, 11, 24, 5), et(2026, 11, 24, 17)):
            src, cache, clock, _ = await self._connected(t0)
            clock.advance(9 * 60)
            await src.check(clock.t)
            assert cache.provider_status == "connected"
            clock.advance(61)
            await src.check(clock.t)
            assert cache.provider_status == "degraded"

    async def test_any_received_frame_counts_and_recovers(self):
        src, cache, clock, rest = await self._connected(et(2026, 11, 24, 11))
        cache.update("AAPL", 190.0)
        clock.advance(61)
        await src.check(clock.t)
        assert cache.provider_status == "degraded"
        assert cache.status("AAPL") == "stale"
        src._on_frame(json.dumps({"type": "heartbeat"}))  # non-price frame
        await asyncio.sleep(0.01)
        assert cache.provider_status == "connected"
        assert cache.status("AAPL") == "stale"  # needs a qualifying refresh or frame
        assert rest.calls and rest.calls[-1] == ["AAPL"]  # recovery refresh started

    async def test_closed_market_never_degraded(self):
        src, cache, clock, _ = await self._connected(et(2026, 11, 24, 21))
        clock.advance(3600)
        await src.check(clock.t)
        assert cache.provider_status == "connected"


class TestSeedingAndRollover:
    async def test_start_seeds_via_rest(self):
        rest = FakeRest({"AAPL": LookupResult("AAPL", True, price=190.0, previous_close=188.0,
                                              previous_close_date=TUE, source="yahoo",
                                              source_timestamp=et(2026, 11, 24, 10),
                                              fetched_at=et(2026, 11, 24, 11))})
        src, cache, conn, _, clock = make(rest=rest)
        await src.refresh(["AAPL"])
        d = cache.serialize("AAPL")
        assert d["price"] == 190.0 and d["previous_close"] == 188.0
        assert d["baseline_status"] == "ready"

    async def test_rest_failure_keeps_going(self):
        rest = FakeRest()
        rest.fail = True
        src, cache, *_ = make(rest=rest)
        assert await src.refresh(["AAPL"]) == ["AAPL"]
        assert cache.serialize("AAPL")["status"] == "pending"

    async def test_0400_reseed_refreshes_previous_close_and_retries(self):
        rest = FakeRest()
        src, cache, conn, _, clock = make(t0=et(2026, 11, 24, 3, 30), rest=rest)
        cache.set_provider_status("connected")
        cache.update("AAPL", 190.0, previous_close=185.0, previous_close_date=MON)
        src._last_periodic_refresh = clock.t
        src._last_rx = src._connected_at = clock.t
        assert cache.serialize("AAPL")["baseline_status"] == "ready"
        clock.set(et(2026, 11, 24, 4, 0, 30))
        rest.fail = True
        await src.check(clock.t)
        assert rest.calls == [["AAPL"]]
        d = cache.serialize("AAPL")
        assert d["baseline_status"] == "pending" and d["daily_change_percent"] is None
        assert d["previous_close"] == 185.0  # old value kept
        clock.advance(30)
        await src.check(clock.t)
        assert len(rest.calls) == 1  # retried at most once a minute
        clock.set(et(2026, 11, 24, 9, 45))  # still retrying after the open
        rest.fail = False
        rest.results["AAPL"] = LookupResult(
            "AAPL", True, price=189.0, previous_close=190.0, previous_close_date=TUE,
            source_timestamp=clock.t - 600, fetched_at=clock.t, source="yahoo")
        src._last_rx = clock.t
        cache.update("AAPL", 191.0, source_timestamp=clock.t - 1)
        await src.check(clock.t)
        d = cache.serialize("AAPL")
        assert d["baseline_status"] == "ready" and d["previous_close"] == 190.0
        assert d["price"] == 191.0  # REST never replaced the newer stream price

    async def test_missed_rollover_caught_up_at_startup(self):
        # Process resumes Wednesday 10:00 with a Monday-dated baseline.
        rest = FakeRest({"AAPL": LookupResult(
            "AAPL", True, price=190.0, previous_close=189.0,
            previous_close_date=date(2026, 11, 25), source="yahoo",
            source_timestamp=et(2026, 11, 25, 9, 59), fetched_at=et(2026, 11, 25, 10))})
        src, cache, conn, _, clock = make(t0=et(2026, 11, 25, 10), rest=rest)
        cache.set_baseline("AAPL", 180.0, MON)
        await src.check(clock.t)
        assert cache.serialize("AAPL")["baseline_status"] == "ready"
        assert cache.serialize("AAPL")["previous_close"] == 189.0

    async def test_add_ticker_reuses_applied_lookup(self):
        rest = FakeRest()
        src, cache, conn, _, clock = make(rest=rest)
        cache.set_provider_status("connected")
        lk = LookupResult("PYPL", True, price=60.0, generation=cache.generation,
                          fetched_at=clock.t, source="yahoo")
        cache.track("PYPL")
        cache.apply_refresh(lk)
        await src.add_ticker("PYPL", lk)
        await asyncio.sleep(0.01)
        assert rest.calls == []  # no redundant lookup
        assert "PYPL" in src.get_tickers()

    async def test_add_ticker_without_lookup_seeds(self):
        rest = FakeRest()
        src, cache, conn, _, clock = make(rest=rest)
        cache.track("PYPL")
        await src.add_ticker("PYPL")
        await asyncio.sleep(0.01)
        assert rest.calls == [["PYPL"]]
