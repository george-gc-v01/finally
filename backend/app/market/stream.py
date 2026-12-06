"""SSE streaming endpoint for live price snapshots (PLAN.md §6 SSE Streaming).

Every ``interval`` (500 ms) the server sends a **full snapshot** of the tracked
set if the cache version changed (prices, membership, provider status, market
state), and at least every ``heartbeat`` (5 s) regardless so time-derived
fields stay current. An empty tracked set still produces events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Callable

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .cache import PriceCache

logger = logging.getLogger(__name__)

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def format_event(payload: dict) -> str:
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


async def generate_events(
    price_cache: PriceCache,
    is_disconnected: Callable[[], object] | None = None,
    interval: float = 0.5,
    heartbeat: float = 5.0,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncGenerator[str, None]:
    """Yield SSE frames: ``retry: 1000`` first, then full snapshots."""
    yield "retry: 1000\n\n"
    last_version = -1
    last_sent = float("-inf")
    while True:
        if is_disconnected is not None:
            res = is_disconnected()
            if asyncio.iscoroutine(res):
                res = await res
            if res:
                break
        version = price_cache.version
        now = clock()
        if version != last_version or now - last_sent >= heartbeat:
            last_version = version
            last_sent = now
            yield format_event(price_cache.snapshot())
        await asyncio.sleep(interval)


def create_stream_router(price_cache: PriceCache | None = None, prefix: str = "") -> APIRouter:
    """Router with ``GET {prefix}/stream/prices``.

    If ``price_cache`` is None the cache is read from ``request.app.state.ctx``.
    """
    router = APIRouter(prefix=prefix)

    @router.get("/stream/prices")
    async def stream_prices(request: Request) -> StreamingResponse:
        cache = price_cache or request.app.state.ctx.cache
        return StreamingResponse(
            generate_events(cache, request.is_disconnected),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    return router
