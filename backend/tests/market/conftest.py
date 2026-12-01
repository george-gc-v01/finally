"""Shared market-data fixtures: fake clock, ET timestamps, fake Yahoo socket."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.market.cache import PriceCache
from app.market.market_hours import AlwaysOpenCalendar, NyseCalendar

NY = ZoneInfo("America/New_York")


def et(y: int, mo: int, d: int, h: int = 12, mi: int = 0, s: int = 0) -> float:
    """Unix seconds for a wall-clock time in America/New_York."""
    return datetime(y, mo, d, h, mi, s, tzinfo=NY).timestamp()


class FakeClock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setenv("SIMULATOR_LIVE_SEEDS", "false")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(et(2026, 11, 25, 11, 0))  # Wednesday, regular session


@pytest.fixture
def yahoo_cache(clock) -> PriceCache:
    return PriceCache("yahoo", NyseCalendar(), clock)


@pytest.fixture
def sim_cache(clock) -> PriceCache:
    return PriceCache("simulator", AlwaysOpenCalendar(), clock)


class FakeSocket:
    """Async-iterable socket; tests push frames, errors, or close it."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self._q: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.fail_send = False

    async def send(self, text: str) -> None:
        if self.fail_send or self.closed:
            raise ConnectionError("send failed")
        self.sent.append(json.loads(text))

    def push(self, frame) -> None:
        self._q.put_nowait(frame)

    async def close(self) -> None:
        self.closed = True
        self._q.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._q.get()
        if item is None:
            raise StopAsyncIteration  # clean close
        if isinstance(item, Exception):
            raise item
        return item


class FakeConnector:
    """Replaces websockets' connect(); each call yields a NEW FakeSocket."""

    def __init__(self) -> None:
        self.sockets: list[FakeSocket] = []
        self.fail_next = 0
        self.attempts = 0

    def __call__(self, url, **kw):
        connector = self

        class _Ctx:
            async def __aenter__(self):
                connector.attempts += 1
                if connector.fail_next:
                    connector.fail_next -= 1
                    raise OSError("connect failed")
                s = FakeSocket()
                connector.sockets.append(s)
                return s

            async def __aexit__(self, *a):
                return False

        return _Ctx()


async def wait_for(predicate, timeout: float = 1.0) -> None:
    """Poll the event loop until predicate() is true."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.005)
