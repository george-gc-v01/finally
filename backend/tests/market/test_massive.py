"""Massive provider and lookup, using REAL massive model objects (review §4.1, §5.1)."""

import asyncio
import threading
from datetime import date

import pytest
from massive.exceptions import BadResponse
from massive.rest.models import TickerDetails, TickerSnapshot

from app.market.cache import PriceCache
from app.market.errors import ProviderUnavailableError
from app.market.market_hours import NyseCalendar
from app.market.massive_client import (
    MassiveDataSource,
    MassiveLookup,
    quote_from_snapshot,
    to_unix_seconds,
)
from app.market.models import BaselineStatus, PriceStatus, ProviderStatus

from .conftest import wait_for

WED = date(2026, 11, 25)


def snap(
    ticker="AAPL",
    *,
    last=None,
    last_ns=None,
    minute=None,
    minute_ms=None,
    day=None,
    prev=189.1,
    updated_ns=None,
) -> TickerSnapshot:
    d: dict = {"ticker": ticker}
    if last is not None:
        d["lastTrade"] = {"p": last, "t": last_ns, "s": 100}
    if minute is not None:
        d["min"] = {"c": minute, "t": minute_ms}
    if day is not None:
        d["day"] = {"c": day}
    if prev is not None:
        d["prevDay"] = {"c": prev}
    if updated_ns is not None:
        d["updated"] = updated_ns
    return TickerSnapshot.from_dict(d)


def ns(ts: float) -> int:
    return int(ts * 1e9)


class FakeClient:
    """Stands in for massive.RESTClient (synchronous, called from a thread)."""

    def __init__(self):
        self.snapshots: list = []
        self.details: dict = {}
        self.exc: Exception | None = None
        self.calls: list = []
        self.block: threading.Event | None = None

    def get_snapshot_all(self, market_type, tickers=None):
        self.calls.append(list(tickers))
        if self.block is not None:
            self.block.wait(2)
        if self.exc:
            raise self.exc
        return list(self.snapshots)

    def get_ticker_details(self, ticker):
        v = self.details.get(ticker)
        if isinstance(v, Exception):
            raise v
        if v is None:
            raise BadResponse(
                '{"status":"NOT_FOUND","request_id":"x","message":"Ticker not found."}'
            )
        return v


def details(ticker, type_="CS", market="stocks", locale="us", active=True):
    return TickerDetails.from_dict(
        {
            "ticker": ticker,
            "type": type_,
            "market": market,
            "locale": locale,
            "active": active,
            "primary_exchange": "XNAS",
        }
    )


@pytest.fixture
def mclock(clock):
    return clock  # Wed 11:00 ET, regular session


@pytest.fixture
def menv(mclock):
    cache = PriceCache("massive", NyseCalendar(), mclock)
    client = FakeClient()
    src = MassiveDataSource("k", cache, client=client, clock=mclock, poll_interval=3600)
    return cache, src, client


# ── parsing ──────────────────────────────────────────────────────────────────
def test_regression_real_last_trade_is_parsed(mclock):
    """The old code read last_trade.timestamp (doesn't exist) and stored nothing."""
    q = quote_from_snapshot(snap(last=190.5, last_ns=ns(mclock() - 2)))
    assert q.price == 190.5 and q.source_timestamp == pytest.approx(mclock() - 2)
    assert q.previous_close == 189.1


def test_starter_plan_minute_bar(mclock):
    q = quote_from_snapshot(snap(minute=190.25, minute_ms=int((mclock() - 60) * 1000), day=190.0))
    assert q.price == 190.25 and q.source_timestamp == pytest.approx(mclock() - 60)
    assert q.day_populated


def test_day_bar_with_updated_ns(mclock):
    q = quote_from_snapshot(snap(day=189.9, updated_ns=ns(mclock())))
    assert q.price == 189.9 and q.source_timestamp == pytest.approx(mclock())


def test_zeroed_snapshot_after_reset():
    assert quote_from_snapshot(snap(day=0, prev=189.1)) is None
    assert quote_from_snapshot(snap(last=0.0, last_ns=1)) is None
    q = quote_from_snapshot(snap(last=1.0, last_ns=ns(1.7e9), day=0, prev=None))
    assert q.day_populated is False and q.previous_close is None


@pytest.mark.parametrize(
    "raw,sec",
    [(1.7e18, 1.7e9), (1.7e15, 1.7e9), (1.7e12, 1.7e9), (1.7e9, 1.7e9), (0, None), (None, None)],
)
def test_to_unix_seconds(raw, sec):
    assert to_unix_seconds(raw) == (pytest.approx(sec) if sec else None)


# ── poller ───────────────────────────────────────────────────────────────────
async def test_poll_writes_prices_baseline_and_status(menv, mclock):
    cache, src, client = menv
    for t in ("AAPL", "BRK.B"):
        cache.track(t)
    client.snapshots = [
        snap("AAPL", last=190.5, last_ns=ns(mclock() - 1), day=190.4),
        snap("BRK.B", minute=480.0, minute_ms=int((mclock() - 30) * 1000), day=480.0),
    ]
    await src.start(["AAPL", "BRK.B"])
    await wait_for(lambda: cache.get("BRK.B").price == 480.0)
    v = cache.view("AAPL")
    assert v.price == 190.5 and v.status is PriceStatus.LIVE and v.source == "massive"
    assert v.baseline_status is BaselineStatus.READY and v.previous_close == 189.1
    assert cache.provider_status() is ProviderStatus.CONNECTED
    await src.stop()


async def test_start_does_not_block_on_network(menv):
    cache, src, client = menv
    client.block = threading.Event()
    cache.track("AAPL")
    await asyncio.wait_for(src.start(["AAPL"]), 0.1)
    assert cache.provider_status() is ProviderStatus.DISCONNECTED
    client.block.set()
    await src.stop()


async def test_removed_during_poll_is_not_resurrected(menv, mclock):
    """Review §4.3: a ticker removed while a poll was in flight came back as a ghost."""
    cache, src, client = menv
    cache.track("AAPL")
    src._tickers = {"AAPL": None}
    client.snapshots = [snap("AAPL", last=190.0, last_ns=ns(mclock()))]
    client.block = threading.Event()
    poll = asyncio.create_task(src.poll_once())
    await wait_for(lambda: client.calls)
    await src.remove_ticker("AAPL")
    cache.untrack("AAPL")
    client.block.set()
    await poll
    assert cache.get("AAPL") is None


async def test_stop_during_poll_writes_nothing(menv, mclock):
    """Review §4.6: results of an in-flight poll were written after stop()."""
    cache, src, client = menv
    cache.track("AAPL")
    client.snapshots = [snap("AAPL", last=190.0, last_ns=ns(mclock()))]
    client.block = threading.Event()
    await src.start(["AAPL"])
    await wait_for(lambda: client.calls)
    await src.stop()
    client.block.set()
    await asyncio.sleep(0.05)
    assert cache.get("AAPL").price is None


async def test_worker_thread_gets_a_copy_of_tickers(menv, mclock):
    cache, src, client = menv
    src._tickers = {"AAPL": None}
    client.snapshots = []
    await src.poll_once()
    await src.add_ticker("MSFT")
    assert client.calls[0] == ["AAPL"]


async def test_auth_failure_is_disconnected_and_gap(menv, mclock):
    cache, src, client = menv
    cache.track("AAPL")
    src._tickers = {"AAPL": None}
    client.snapshots = [snap("AAPL", last=190.0, last_ns=ns(mclock()))]
    await src.poll_once()
    assert cache.view("AAPL").status is PriceStatus.LIVE
    client.exc = BadResponse(
        '{"status":"NOT_AUTHORIZED","message":"You are not entitled to this data."}'
    )
    g = cache.coverage_generation
    await src.poll_once()
    await src.poll_once()
    assert cache.provider_status() is ProviderStatus.DISCONNECTED
    assert cache.coverage_generation == g + 1  # one gap per failure streak
    assert cache.view("AAPL").status is PriceStatus.STALE


async def test_transient_failure_then_recovery_verifies_in_new_generation(menv, mclock):
    cache, src, client = menv
    cache.track("AAPL")
    src._tickers = {"AAPL": None}
    client.exc = ConnectionError("down")
    await src.poll_once()
    assert cache.provider_status() is ProviderStatus.RECONNECTING
    client.exc = None
    client.snapshots = [snap("AAPL", last=190.0, last_ns=ns(mclock()))]
    await src.poll_once()
    assert cache.provider_status() is ProviderStatus.CONNECTED
    assert cache.view("AAPL").status is PriceStatus.LIVE


async def test_remove_does_not_touch_cache(menv):
    cache, src, client = menv
    cache.track("AAPL")
    await src.add_ticker("AAPL")
    await src.remove_ticker("AAPL")
    await src.remove_ticker("AAPL")
    assert src.get_tickers() == [] and cache.get("AAPL") is not None


# ── lookup ───────────────────────────────────────────────────────────────────
async def test_lookup_classifies(menv, mclock):
    cache, _, client = menv
    client.details = {
        "AAPL": details("AAPL"),
        "SPY": details("SPY", "ETF"),
        "XYZW": details("XYZW", "WARRANT"),
        "BTC": details("BTC", market="crypto"),
    }
    client.snapshots = [snap("AAPL", last=190.0, last_ns=ns(mclock()), day=190.0)]
    batch = await MassiveLookup(client, cache, clock=mclock).lookup(
        ["aapl", "SPY", "XYZW", "BTC", "NOPE"]
    )
    assert batch.unknown == frozenset({"XYZW", "BTC", "NOPE"})
    assert (
        batch.found["AAPL"].price == 190.0
        and batch.found["AAPL"].previous_close_for_trading_date == WED
    )
    assert batch.found["SPY"].instrument_type == "ETF" and batch.found["SPY"].price is None
    assert cache.get("AAPL") is None  # no side effects


async def test_lookup_transport_failure_is_503(menv):
    cache, _, client = menv
    client.details = {"AAPL": ConnectionError("network")}
    with pytest.raises(ProviderUnavailableError):
        await MassiveLookup(client, cache).lookup(["AAPL"])


async def test_lookup_snapshot_not_entitled_gives_supported_without_price(menv):
    cache, _, client = menv
    client.details = {"AAPL": details("AAPL")}
    client.exc = BadResponse('{"status":"NOT_AUTHORIZED"}')
    batch = await MassiveLookup(client, cache).lookup(["AAPL"])
    assert batch.found["AAPL"].price is None


async def test_lookup_snapshot_transport_failure_is_503(menv):
    cache, _, client = menv
    client.details = {"AAPL": details("AAPL")}
    client.exc = TimeoutError()
    with pytest.raises(ProviderUnavailableError):
        await MassiveLookup(client, cache).lookup(["AAPL"])
