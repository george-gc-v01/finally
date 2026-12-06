"""SSE generator: retry directive, full snapshots, heartbeat, membership."""

import json

from app.market.cache import PriceCache
from app.market.stream import generate_events
from tests.helpers import Clock, et


def parse(frame: str) -> dict:
    assert frame.startswith("data: ") and frame.endswith("\n\n")
    return json.loads(frame[len("data: "):])


class Ticker:
    """Monotonic clock for the generator."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


async def collect(gen, n):
    out = []
    async for f in gen:
        out.append(f)
        if len(out) >= n:
            break
    return out


async def test_first_message_is_retry_then_full_snapshot():
    cache = PriceCache()
    cache.track("AAPL")
    cache.track("PYPL")
    cache.update("AAPL", 190.0)
    frames = await collect(generate_events(cache, interval=0), 2)
    assert frames[0] == "retry: 1000\n\n"
    payload = parse(frames[1])
    assert payload["provider"] == {"name": "simulator", "status": "connected"}
    assert payload["market"] == {"state": "open", "session": "regular"}
    assert set(payload["prices"]) == {"AAPL", "PYPL"}
    assert payload["prices"]["PYPL"]["status"] == "pending"
    assert payload["prices"]["PYPL"]["price"] is None
    a = payload["prices"]["AAPL"]
    for key in ("ticker", "price", "previous_price", "change", "change_percent", "direction",
                "previous_close", "daily_change_percent", "source", "source_timestamp",
                "received_at", "age_seconds", "status"):
        assert key in a


async def test_empty_tracked_set_still_sends_events():
    frames = await collect(generate_events(PriceCache(), interval=0), 2)
    assert parse(frames[1])["prices"] == {}


async def test_no_change_no_event_until_heartbeat():
    cache = PriceCache()
    mono = Ticker()
    gen = generate_events(cache, interval=0, heartbeat=5.0, clock=mono)
    assert await gen.__anext__() == "retry: 1000\n\n"
    await gen.__anext__()  # initial snapshot
    # Unchanged version and < 5 s: the generator keeps polling without yielding.
    import asyncio

    task = asyncio.ensure_future(gen.__anext__())
    await asyncio.sleep(0.02)
    assert not task.done()
    mono.t = 5.0  # heartbeat due
    frame = await asyncio.wait_for(task, 1)
    assert parse(frame)["prices"] == {}
    await gen.aclose()


async def test_change_triggers_event_and_removal_omits_ticker():
    import asyncio

    cache = PriceCache()
    cache.track("AAPL")
    gen = generate_events(cache, interval=0, heartbeat=1000)
    await gen.__anext__()
    first = parse(await gen.__anext__())
    assert "AAPL" in first["prices"]
    cache.track("MSFT")
    second = parse(await asyncio.wait_for(gen.__anext__(), 1))
    assert set(second["prices"]) == {"AAPL", "MSFT"}
    cache.untrack("AAPL")
    third = parse(await asyncio.wait_for(gen.__anext__(), 1))
    assert set(third["prices"]) == {"MSFT"}
    await gen.aclose()


async def test_heartbeat_shows_stale_after_disconnect_without_ticks():
    import asyncio

    clock = Clock(et(2026, 11, 24, 11))
    cache = PriceCache(provider_name="yahoo", always_live=False, clock=clock)
    cache.track("AAPL")
    cache.set_provider_status("connected")
    cache.update("AAPL", 190.0)
    mono = Ticker()
    gen = generate_events(cache, interval=0, heartbeat=5.0, clock=mono)
    await gen.__anext__()
    assert parse(await gen.__anext__())["prices"]["AAPL"]["status"] == "live"
    cache.set_provider_status("disconnected")
    later = parse(await asyncio.wait_for(gen.__anext__(), 1))
    assert later["provider"]["status"] == "disconnected"
    assert later["prices"]["AAPL"]["status"] == "stale"
    assert later["prices"]["AAPL"]["price"] == 190.0  # last-known price retained
    clock.advance(30)
    mono.t = 5.0
    hb = parse(await asyncio.wait_for(gen.__anext__(), 1))
    assert hb["prices"]["AAPL"]["age_seconds"] == 30
    await gen.aclose()


async def test_stops_when_client_disconnects():
    gen = generate_events(PriceCache(), is_disconnected=lambda: True, interval=0)
    frames = [f async for f in gen]
    assert frames == ["retry: 1000\n\n"]
