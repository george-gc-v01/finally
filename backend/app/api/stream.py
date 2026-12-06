"""GET /api/stream/prices (SSE)."""

from app.market.stream import create_stream_router

router = create_stream_router()
