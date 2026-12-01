"""YahooDataSource with a fake socket, fake REST client and fake clock."""

import asyncio
from datetime import date

import pytest

from app.market.cache import PriceCache
from app.market.errors import ProviderUnavailableError
from app.market.market_hours import NyseCalendar
from app.market.models import BaselineStatus, LookupResult, PriceStatus, ProviderStatus
from app.market.yahoo_client import YahooDataSource
from app.market.yahoo_quotes import YahooRestQuote
from app.market.yahoo_stream import encode_frame

from .conftest import FakeConnector, et, wait_for

WED = date(2026, 11, 25)


def rest(ticker, price, t, prev=189.0, qt="EQUITY"):
    return YahooRestQuote(
        ticker=ticker,
        quote_type=qt,
        market="us_market",
        exchange="NMS",
        price=price,
        price_time=t,
        regular_price=price,
        regular_time=t,
        regular_previous_close=prev,
    )


class FakeQuotes:
    """Counting REST fake. `prices` maps ticker → price; `fail` raises; `gate` delays."""

    def __init__(self, clock, prices=None):
        self.clock = clock
        self.prices = prices if prices is not None else {}
        self.calls: list[list[str]] = []
        self.fail = False
        self.gate: asyncio.Event | None = None

    async def fetch(self, tickers):
        self.calls.append(list(tickers))
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise ProviderUnavailableError("down")
        return {t: rest(t, self.prices[t], self.clock() - 1) for t in tickers if t in self.prices}


def frame(ticker, price, t, **kw):
    return encode_frame(
        id=ticker.replace(".", "-"), price=price, time=int(t * 1000), price_hint=2, **kw
    )


@pytest.fixture
def env(clock):
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    conn = FakeConnector()
    quotes = FakeQuotes(clock, {"AAPL": 190.0, "MSFT": 400.0, "BRK.B": 480.0})
    sleeps: list[float] = []

    async def fast_sleep(d):
        sleeps.append(d)
        await asyncio.sleep(0)

    src = YahooDataSource(
        cache,
        quotes,
        connect=conn,
        clock=clock,
        jitter=lambda: 1.0,
        sleep=fast_sleep,
        heartbeat_every=3600,
        watchdog_every=3600,
    )
    yield cache, src, conn, quotes, sleeps
    # Tests call src.stop() themselves; make sure nothing leaks.


async def started(env, tickers=("AAPL",)):
    cache, src, conn, quotes, _ = env
    for t in tickers:
        cache.track(t)
    await src.start(list(tickers))
    await wait_for(lambda: conn.sockets and cache.provider_status() is ProviderStatus.CONNECTED)
    await wait_for(lambda: not src._bg)
    return conn.sockets[-1]


# ── connect, subscribe, frames ───────────────────────────────────────────────
async def test_start_subscribes_and_rest_seeds_live(env):
    cache, src, conn, quotes, _ = env
    ws = await started(env, ("AAPL", "BRK.B", "PYPL"))
    assert ws.sent[0] == {"subscribe": ["AAPL", "BRK-B", "PYPL"]}
    v = cache.view("AAPL")
    assert v.price == 190.0 and v.status is PriceStatus.LIVE
    assert v.baseline_status is BaselineStatus.READY and v.previous_close == 189.0
    assert cache.view("PYPL").status is PriceStatus.PENDING  # REST returned nothing
    await src.stop()


async def test_start_returns_promptly_when_unreachable(env, clock):
    cache, src, conn, quotes, sleeps = env
    conn.fail_next = 1000
    quotes.fail = True
    cache.track("AAPL")
    await asyncio.wait_for(src.start(["AAPL"]), 0.1)
    await wait_for(lambda: len(sleeps) >= 3)
    assert cache.provider_status() is ProviderStatus.RECONNECTING
    assert cache.view("AAPL").status is PriceStatus.PENDING  # never simulated, never zero
    await src.stop()
    assert cache.provider_status() is ProviderStatus.DISCONNECTED


async def test_frames_update_cache_and_keep_rest_baseline(env, clock):
    cache, src, conn, quotes, _ = env
    ws = await started(env, ("AAPL", "BRK.B"))
    ws.push(frame("AAPL", 191.25, clock()))  # no previous_close, no market_hours
    ws.push(frame("BRK.B", 481.5, clock(), market_hours=1, previous_close=479.0))
    ws.push(frame("NFLX", 600.0, clock()))  # not subscribed → ignored
    ws.push('{"type":"heartbeat"}')  # activity only
    await wait_for(lambda: cache.get("BRK.B").price == 481.5)
    a = cache.view("AAPL")
    assert a.price == 191.25 and a.previous_close == 189.0 and a.status is PriceStatus.LIVE
    assert cache.get("BRK.B").previous_close == 479.0
    assert cache.get("NFLX") is None
    await src.stop()


async def test_premarket_frame_baseline_ignored(clock):
    clock.t = et(2026, 11, 25, 7)
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    conn, quotes = FakeConnector(), FakeQuotes(clock, {})
    src = YahooDataSource(cache, quotes, connect=conn, clock=clock, watchdog_every=3600)
    cache.track("AAPL")
    await src.start(["AAPL"])
    await wait_for(lambda: conn.sockets)
    conn.sockets[0].push(frame("AAPL", 190.0, clock(), previous_close=150.0))
    await wait_for(lambda: cache.get("AAPL").price == 190.0)
    assert cache.get("AAPL").previous_close is None
    await src.stop()


# ── subscribe / unsubscribe / reconnect ──────────────────────────────────────
async def test_add_and_remove_send_best_effort(env):
    cache, src, conn, quotes, _ = env
    ws = await started(env)
    cache.track("MSFT")
    await src.add_ticker("MSFT")
    await src.add_ticker("MSFT")  # idempotent
    assert ws.sent[-1] == {"subscribe": ["AAPL", "MSFT"]}
    await wait_for(lambda: cache.view("MSFT").status is PriceStatus.LIVE)
    await src.remove_ticker("MSFT")
    await src.remove_ticker("MSFT")
    assert ws.sent[-1] == {"unsubscribe": ["MSFT"]}
    assert src.get_tickers() == ["AAPL"]
    assert cache.get("MSFT") is not None  # cache untouched by the provider
    await src.stop()


async def test_reconnect_after_clean_close_resubscribes_current_set(env):
    cache, src, conn, quotes, _ = env
    ws = await started(env)
    cache.track("MSFT")
    await src.add_ticker("MSFT")
    await ws.close()  # clean server close counts as a disconnect
    await wait_for(lambda: len(conn.sockets) == 2 and conn.sockets[1].sent)
    assert conn.sockets[1].sent[0] == {"subscribe": ["AAPL", "MSFT"]}
    await src.stop()


async def test_reconnect_after_error(env):
    cache, src, conn, quotes, _ = env
    ws = await started(env)
    ws.push(ConnectionResetError("boom"))
    await wait_for(lambda: len(conn.sockets) == 2)
    await src.stop()


async def test_subscribe_while_down_applied_on_reconnect(env):
    cache, src, conn, quotes, sleeps = env
    ws = await started(env)
    gate = asyncio.Event()

    async def blocked_sleep(d):
        sleeps.append(d)
        await gate.wait()

    src._sleep = blocked_sleep
    await ws.close()
    await wait_for(lambda: src._ws is None and sleeps)
    cache.track("MSFT")
    await src.add_ticker("MSFT")  # socket down: nothing sent, no error
    gate.set()
    await wait_for(lambda: len(conn.sockets) == 2 and conn.sockets[1].sent)
    assert conn.sockets[1].sent[0] == {"subscribe": ["AAPL", "MSFT"]}
    await src.stop()


async def test_heartbeat_resubscribes_and_failure_forces_reconnect(clock):
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    conn, quotes = FakeConnector(), FakeQuotes(clock, {})
    src = YahooDataSource(
        cache,
        quotes,
        connect=conn,
        clock=clock,
        jitter=lambda: 1.0,
        heartbeat_every=0.01,
        watchdog_every=3600,
        backoff_initial=0.001,
    )
    cache.track("AAPL")
    await src.start(["AAPL"])
    await wait_for(lambda: conn.sockets and len(conn.sockets[0].sent) >= 3)
    assert conn.sockets[0].sent[-1] == {"subscribe": ["AAPL"]}
    conn.sockets[0].fail_send = True
    await wait_for(lambda: len(conn.sockets) == 2)
    assert conn.sockets[0].closed
    await src.stop()


async def test_backoff_doubles_to_cap(env):
    cache, src, conn, quotes, sleeps = env
    src._backoff_max = 8.0
    conn.fail_next = 6
    cache.track("AAPL")
    await src.start(["AAPL"])
    await wait_for(lambda: conn.sockets)
    assert sleeps[:6] == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]
    await src.stop()


# ── coverage ──────────────────────────────────────────────────────────────────
async def test_disconnect_stale_until_recovery_refresh(env, clock):
    cache, src, conn, quotes, sleeps = env
    ws = await started(env)
    assert cache.view("AAPL").status is PriceStatus.LIVE
    gate = asyncio.Event()

    async def blocked_sleep(d):
        await gate.wait()

    src._sleep = blocked_sleep
    quotes.fail = True
    await ws.close()
    await wait_for(lambda: cache.provider_status() is ProviderStatus.RECONNECTING)
    assert cache.view("AAPL").status is PriceStatus.STALE
    gate.set()
    await wait_for(
        lambda: len(conn.sockets) == 2 and cache.provider_status() is ProviderStatus.CONNECTED
    )
    await wait_for(lambda: not src._bg)
    assert cache.view("AAPL").status is PriceStatus.STALE  # connected, but REST failed
    quotes.fail = False
    src._repair(clock())
    await wait_for(lambda: cache.view("AAPL").status is PriceStatus.LIVE)
    await src.stop()


async def test_frame_after_reconnect_verifies_its_symbol(env, clock):
    cache, src, conn, quotes, _ = env
    ws = await started(env, ("AAPL", "MSFT"))
    quotes.fail = True
    await ws.close()
    await wait_for(
        lambda: len(conn.sockets) == 2 and cache.provider_status() is ProviderStatus.CONNECTED
    )
    clock.advance(1)
    conn.sockets[1].push(frame("AAPL", 190.5, clock()))
    await wait_for(lambda: cache.get("AAPL").price == 190.5)
    assert cache.view("AAPL").status is PriceStatus.LIVE
    assert cache.view("MSFT").status is PriceStatus.STALE
    await src.stop()


async def test_late_rest_from_old_generation_is_ignored(env, clock):
    cache, src, conn, quotes, _ = env
    ws = await started(env)
    clock.advance(1)
    ws.push(frame("AAPL", 191.0, clock()))
    await wait_for(lambda: cache.get("AAPL").price == 191.0)
    quotes.gate = asyncio.Event()
    quotes.prices["AAPL"] = 150.0
    n = len(quotes.calls)
    src._spawn_refresh(["AAPL"], reason="test")
    await wait_for(lambda: len(quotes.calls) > n)  # generation captured, request in flight
    cache.begin_coverage_gap("test gap")  # the slow refresh straddles a gap
    clock.advance(
        10
    )  # its quote is NEWER than the stream tick: only the generation rule protects us
    quotes.gate.set()
    await wait_for(lambda: not src._refreshing)
    assert cache.get("AAPL").price == 191.0
    await src.stop()


async def test_degraded_then_frame_triggers_recovery_refresh(env, clock):
    cache, src, conn, quotes, _ = env
    ws = await started(env, ("AAPL", "MSFT"))
    n = len(quotes.calls)
    clock.advance(61)
    src.watchdog_tick(clock(), clock() - 1, clock() + 60)
    assert cache.provider_status() is ProviderStatus.DEGRADED
    assert cache.view("AAPL").status is PriceStatus.STALE
    ws.push(frame("AAPL", 190.25, clock()))
    await wait_for(lambda: len(quotes.calls) > n and not src._bg)
    assert sorted(quotes.calls[-1]) == ["AAPL", "MSFT"]
    assert cache.provider_status() is ProviderStatus.CONNECTED
    assert cache.view("MSFT").status is PriceStatus.LIVE
    await src.stop()


async def test_suspend_gap_invalidates_and_closes_socket(env, clock):
    cache, src, conn, quotes, _ = env
    ws = await started(env)
    g = cache.coverage_generation
    clock.advance(3600)
    src.watchdog_tick(clock(), clock() - 3600, clock() + 60)
    assert cache.coverage_generation > g
    await wait_for(lambda: ws.closed)
    await src.stop()


# ── baselines: 04:00 rollover, failure, retry after open ─────────────────────
async def test_rollover_refreshes_baseline_and_retries_after_failure(clock):
    clock.t = et(2026, 11, 24, 21)  # Tue night
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    conn = FakeConnector()

    class DatedQuotes(FakeQuotes):
        async def fetch(self, tickers):
            self.calls.append(list(tickers))
            if self.fail:
                raise ProviderUnavailableError("down")
            # Regular session data from the previous trading day relative to 'now'.
            t = (
                et(2026, 11, 24, 15, 59)
                if self.clock() < et(2026, 11, 25, 9, 30)
                else self.clock() - 1
            )
            return {
                "AAPL": YahooRestQuote(
                    "AAPL", "EQUITY", "us_market", "NMS", 190.0, t, 190.0, t, 185.0
                )
            }

    quotes = DatedQuotes(clock)
    src = YahooDataSource(cache, quotes, connect=conn, clock=clock, watchdog_every=3600)
    cache.track("AAPL")
    await src.start(["AAPL"])
    await wait_for(lambda: not src._bg and quotes.calls)
    assert cache.get("AAPL").previous_close_for_trading_date == date(2026, 11, 24)

    clock.t = et(2026, 11, 25, 4, 0, 1)  # rollover; REST down
    quotes.fail = True
    nr, lt = src.watchdog_tick(clock(), clock() - 1, clock() + 999)
    await wait_for(lambda: not src._bg)
    v = cache.view("AAPL")
    assert v.baseline_status is BaselineStatus.PENDING and v.daily_change_percent is None
    assert cache.get("AAPL").previous_close == 185.0  # old value kept internally

    clock.t = et(2026, 11, 25, 9, 45)  # still failing after the open: keeps retrying
    n = len(quotes.calls)
    nr, lt = src.watchdog_tick(clock(), clock() - 1, nr)
    await wait_for(lambda: not src._bg)
    assert len(quotes.calls) == n + 1

    quotes.fail = False
    clock.advance(61)
    src.watchdog_tick(clock(), clock() - 1, nr)
    await wait_for(lambda: cache.view("AAPL").baseline_status is BaselineStatus.READY)
    assert cache.get("AAPL").previous_close_for_trading_date == WED
    await src.stop()


# ── seeds, stop ──────────────────────────────────────────────────────────────
async def test_add_with_seed_skips_second_lookup(env, clock):
    cache, src, conn, quotes, _ = env
    await started(env)
    seed = LookupResult(
        symbol="PYPL",
        instrument_type="EQUITY",
        exchange="NMS",
        price=60.0,
        source="yahoo",
        source_timestamp=clock() - 2,
        previous_close=59.0,
        previous_close_for_trading_date=WED,
        fetched_at=clock(),
        generation=cache.coverage_generation,
        session_evidence=WED,
    )
    n = len(quotes.calls)
    cache.track("PYPL")
    await src.add_ticker("PYPL", seed=seed)
    await asyncio.sleep(0.01)
    assert len(quotes.calls) == n
    assert cache.view("PYPL").price == 60.0 and cache.view("PYPL").status is PriceStatus.LIVE
    await src.stop()


async def test_stop_idempotent_and_no_writes_after(env, clock):
    cache, src, conn, quotes, _ = env
    ws = await started(env)
    await src.stop()
    await src.stop()
    assert cache.provider_status() is ProviderStatus.DISCONNECTED
    v = cache.version
    ws.push(frame("AAPL", 999.0, clock() + 5))
    await asyncio.sleep(0.02)
    assert cache.version == v
    with pytest.raises(RuntimeError):
        await src.start(["AAPL"])
