"""Fixtures for service/API tests: a real SQLite DB, a controllable price cache,
a recording fake provider and a scriptable SymbolLookup (no network)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.context import AppContext
from app.coordinator import TrackingCoordinator
from app.db import init_db
from app.market.cache import PriceCache
from app.market.interface import MarketDataSource, ProviderUnavailableError, SymbolLookup
from app.market.models import LookupResult
from tests.helpers import Clock, et


class FakeSource(MarketDataSource):
    name = "fake"

    def __init__(self):
        self.desired: set[str] = set()
        self.calls: list[tuple] = []
        self.started = False

    async def start(self, tickers):
        self.started = True
        self.desired = set(tickers)

    async def stop(self):
        pass

    async def add_ticker(self, ticker, lookup=None):
        self.calls.append(("add", ticker, lookup))
        self.desired.add(ticker)

    async def remove_ticker(self, ticker):
        self.calls.append(("remove", ticker))
        self.desired.discard(ticker)

    def get_tickers(self):
        return sorted(self.desired)


@dataclass
class FakeLookup(SymbolLookup):
    """prices: ticker -> price (supported); unsupported: set; fail: raise 503."""

    cache: PriceCache
    prices: dict = field(default_factory=dict)
    unsupported: set = field(default_factory=set)
    fail: bool = False
    calls: list = field(default_factory=list)
    gate: asyncio.Event | None = None
    session_date: object = None

    async def lookup(self, tickers):
        self.calls.append(list(tickers))
        gen = self.cache.generation
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise ProviderUnavailableError("timeout")
        now = self.cache.now()
        out = {}
        for t in tickers:
            if t in self.unsupported or t not in self.prices:
                out[t] = LookupResult(t, False, fetched_at=now)
            else:
                out[t] = LookupResult(t, True, price=self.prices[t], source_timestamp=now,
                                      generation=gen, fetched_at=now,
                                      session_date=self.session_date, source="fake")
        return out


def build_ctx(tmp_path, *, real=False, t0=None, max_tracked=50, watchlist=None) -> AppContext:
    db = init_db(tmp_path / "test.db")
    if watchlist is not None:
        with db.transaction() as conn:
            from app.db import repository as repo

            for t in repo.list_watchlist_tickers(conn):
                repo.remove_watchlist_ticker(conn, t)
            for t in watchlist:
                repo.add_watchlist_ticker(conn, t)
    clock = Clock(t0 or et(2026, 11, 24, 11))
    if real:
        cache = PriceCache(provider_name="yahoo", always_live=False, clock=clock)
    else:
        cache = PriceCache(provider_name="simulator", always_live=True, clock=clock)
    source = FakeSource()
    coord = TrackingCoordinator(db, cache, source, max_tracked=max_tracked)
    settings = Settings("simulator", False, "", True, "", db.path, tmp_path / "static")
    ctx = AppContext(settings=settings, db_path=db.path, db=db, cache=cache, source=source,
                     lookup=FakeLookup(cache), coordinator=coord)
    ctx.clock = clock  # type: ignore[attr-defined]
    return ctx


async def started(ctx: AppContext, prices: dict | None = None) -> AppContext:
    await ctx.coordinator.startup()
    for t, p in (prices or {}).items():
        ctx.cache.update(t, p)
    return ctx


@pytest.fixture
def ctx(tmp_path):
    return build_ctx(tmp_path, watchlist=["AAPL", "MSFT"])


@pytest.fixture
def api_client(ctx):
    """TestClient for the /api sub-application (routes without the /api prefix)."""
    from app.api import create_api_app

    api = create_api_app()
    api.state.ctx = ctx
    with TestClient(api, raise_server_exceptions=False) as client:
        client.portal.call(ctx.coordinator.startup)
        ctx.cache.update("AAPL", 190.0)
        ctx.cache.update("MSFT", 420.0)
        yield client


class FrozenTime:
    """Controls the repository's notion of 'now' (snapshot buckets, timestamps)."""

    def __init__(self, monkeypatch, start: datetime):
        self.now = start
        monkeypatch.setattr("app.db.repository.utc_now", lambda: self.now)

    def set(self, dt: datetime):
        self.now = dt

    def advance(self, seconds: float):
        self.now = self.now + timedelta(seconds=seconds)


@pytest.fixture
def frozen(monkeypatch):
    return FrozenTime(monkeypatch, datetime(2026, 11, 24, 16, 0, 1, tzinfo=UTC))
