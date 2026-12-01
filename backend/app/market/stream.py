"""GET /api/stream/prices: full snapshots, 500ms change check, 5s heartbeat."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .cache import PriceCache

logger = logging.getLogger(__name__)

TICK = 0.5
HEARTBEAT = 5.0


def create_stream_router(cache: PriceCache) -> APIRouter:
    """A NEW router per call, bound to `cache` (no shared module-level router)."""
    router = APIRouter(prefix="/api/stream", tags=["streaming"])

    @router.get("/prices")
    async def stream_prices(request: Request) -> StreamingResponse:
        """SSE stream of full price snapshots (PLAN §6). Use with EventSource."""
        return StreamingResponse(
            sse_events(cache, request.is_disconnected),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # disable nginx buffering if proxied
            },
        )

    return router


async def sse_events(
    cache: PriceCache,
    is_disconnected: Callable[[], Awaitable[bool]],
    *,
    tick: float = TICK,
    heartbeat: float = HEARTBEAT,
    clock: Callable[[], float] = time.time,
) -> AsyncGenerator[str, None]:
    """Yield `retry: 1000`, then a full snapshot whenever prices, membership, provider
    status or market state change (checked every `tick`), and at least every `heartbeat`
    seconds regardless, so age/stale/degraded/session stay current. An empty tracked
    set still produces events with "prices": {}."""
    yield "retry: 1000\n\n"
    last_key: tuple | None = None
    last_sent = float("-inf")
    try:
        while not await is_disconnected():
            now = clock()
            key = (cache.version, cache.provider_status(), cache.market_state(now))
            if key != last_key or now - last_sent >= heartbeat:
                last_key, last_sent = key, now
                payload = json.dumps(cache.snapshot(now), separators=(",", ":"), allow_nan=False)
                yield f"data: {payload}\n\n"
            await asyncio.sleep(tick)
    except asyncio.CancelledError:
        logger.debug("SSE stream cancelled")
        raise
