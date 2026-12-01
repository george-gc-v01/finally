"""SSE generator and router (review §4.2 / §4.4, PLAN §6 SSE)."""

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.market.cache import PriceCache
from app.market.market_hours import NyseCalendar
from app.market.models import ProviderStatus
from app.market.stream import create_stream_router, sse_events

from .conftest import et


def never():
    async def f():
        return False

    return f


async def events(gen, n):
    out = []
    for _ in range(n):
        out.append(await gen.__anext__())
    return out


def data(ev: str) -> dict:
    assert ev.startswith("data: ") and ev.endswith("\n\n")
    return json.loads(ev[6:])


async def test_retry_then_snapshot_with_pending(yahoo_cache, clock):
    yahoo_cache.track("PYPL")
    gen = sse_events(yahoo_cache, never(), tick=0, clock=clock)
    retry, first = await events(gen, 2)
    assert retry == "retry: 1000\n\n"
    d = data(first)
    assert d["provider"] == {"name": "yahoo", "status": "disconnected"}
    assert d["market"] == {"state": "open", "session": "regular"}
    assert d["prices"]["PYPL"]["status"] == "pending"
    await gen.aclose()


async def test_empty_tracked_set_still_sends_events(yahoo_cache, clock):
    gen = sse_events(yahoo_cache, never(), tick=0, clock=clock)
    _, first = await events(gen, 2)
    assert data(first)["prices"] == {}
    await gen.aclose()


async def test_heartbeat_resends_after_interval_and_shows_stale(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    gen = sse_events(yahoo_cache, never(), tick=0, heartbeat=5.0, clock=clock)
    _, first = await events(gen, 2)
    assert data(first)["prices"]["AAPL"]["status"] == "live"
    nxt = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.02)
    assert not nxt.done()  # nothing changed, heartbeat not due
    # A disconnect that bumps the version → an immediate event showing stale.
    yahoo_cache.begin_coverage_gap("disconnect")
    yahoo_cache.set_provider_status(ProviderStatus.RECONNECTING)
    d = data(await asyncio.wait_for(nxt, 1))
    assert d["provider"]["status"] == "reconnecting" and d["prices"]["AAPL"]["status"] == "stale"
    # No further changes: the next event is the 5s heartbeat with an updated age.
    nxt = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.02)
    assert not nxt.done()
    clock.advance(5)
    d = data(await asyncio.wait_for(nxt, 1))
    assert d["prices"]["AAPL"]["age_seconds"] == 5.0
    await gen.aclose()


async def test_market_state_change_triggers_event(clock):
    clock.t = et(2026, 11, 25, 15, 59, 59)
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    gen = sse_events(cache, never(), tick=0, heartbeat=60, clock=clock)
    _, first = await events(gen, 2)
    assert data(first)["market"]["session"] == "regular"
    clock.advance(1)
    d = data(await asyncio.wait_for(gen.__anext__(), 1))
    assert d["market"]["session"] == "post"
    await gen.aclose()


async def test_removal_is_sent_promptly(yahoo_cache, clock):
    for t in ("AAPL", "MSFT"):
        yahoo_cache.track(t)
    gen = sse_events(yahoo_cache, never(), tick=0, heartbeat=60, clock=clock)
    await events(gen, 2)
    yahoo_cache.untrack("MSFT")
    d = data(await asyncio.wait_for(gen.__anext__(), 1))
    assert list(d["prices"]) == ["AAPL"]
    await gen.aclose()


async def test_stops_on_disconnect(yahoo_cache, clock):
    flags = iter([False, True])

    async def disc():
        return next(flags)

    gen = sse_events(yahoo_cache, disc, tick=0, clock=clock)
    got = [ev async for ev in gen]
    assert len(got) == 2  # retry + one snapshot


def test_router_is_created_per_call():
    """Review §4.2: a shared module-level router served the first app's cache."""
    c1 = PriceCache("yahoo", NyseCalendar())
    c2 = PriceCache("massive", NyseCalendar())
    r1, r2 = create_stream_router(c1), create_stream_router(c2)
    assert r1 is not r2
    assert [r.path for r in r2.routes] == ["/api/stream/prices"]


def test_endpoint_streams_from_its_own_cache(monkeypatch):
    """Two apps with separate caches each stream their own provider's snapshot."""
    import app.market.stream as stream_mod

    orig = stream_mod.sse_events

    def one_shot(cache, is_disconnected, **kw):
        flags = iter([False, True])

        async def disc():
            return next(flags)

        return orig(cache, disc, tick=0)

    monkeypatch.setattr(stream_mod, "sse_events", one_shot)
    for name in ("yahoo", "massive"):
        app = FastAPI()
        app.include_router(create_stream_router(PriceCache(name, NyseCalendar())))
        with TestClient(app) as client:
            r = client.get("/api/stream/prices")
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-cache"
        body = r.text.split("\n\n")
        assert body[0] == "retry: 1000"
        assert json.loads(body[1][6:])["provider"]["name"] == name
