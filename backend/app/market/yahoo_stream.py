"""Decode Yahoo streamer frames. Pure functions, unit-testable without a socket.

Frames are JSON text {"type": "pricing", "message": "<base64 PricingData protobuf>"}.
proto3 omits fields equal to their default, so 0 / "" means unknown, never zero.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from yfinance.pricing_pb2 import PricingData

from .models import Session
from .symbols import from_yahoo

# market_hours enum: 0 pre (indistinguishable from absent), 1 regular, 2 post, 3 extended.
_MARKET_HOURS: dict[int, Session] = {1: "regular", 2: "post"}  # others → derive from clock


@dataclass(frozen=True, slots=True)
class StreamTick:
    ticker: str  # canonical
    price: float
    source_timestamp: float  # Unix seconds
    session: Session | None  # None → derive from the clock
    previous_close: float | None  # None when absent or 0


def _num(v) -> float:
    try:
        x = float(v) if v not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0
    return x if x == x and x not in (float("inf"), float("-inf")) else 0.0


def _round_price(p: float, hint: int) -> float:
    """float32 wire prices carry noise (190.52 → 190.52000427); round by price_hint."""
    digits = hint if 2 <= hint <= 6 else (4 if p < 1 else 2)
    return round(p, digits)


def tick_from_fields(
    *, id: str, price, time, market_hours=0, previous_close=0, price_hint=0
) -> StreamTick | None:
    """Shared by the protobuf path and dict-shaped fixtures (string int64s accepted)."""
    p, t_ms = _num(price), _num(time)
    if not id or p <= 0 or t_ms <= 0:
        return None  # missing price/time = unusable frame
    hint = int(_num(price_hint))
    ts = t_ms / 1000.0 if t_ms > 1e11 else t_ms  # epoch ms; defensive: seconds if ever sent
    pc = _num(previous_close)
    return StreamTick(
        ticker=from_yahoo(id),
        price=_round_price(p, hint),
        source_timestamp=ts,
        session=_MARKET_HOURS.get(int(_num(market_hours))),
        previous_close=_round_price(pc, hint) if pc > 0 else None,
    )


def decode_frame(raw: str | bytes) -> StreamTick | None:
    """Raw socket frame → StreamTick, or None for non-pricing / undecodable frames."""
    try:
        envelope = json.loads(raw)
        b64 = envelope.get("message") if isinstance(envelope, dict) else None
        if not b64:
            return None
        pd = PricingData()
        pd.ParseFromString(base64.b64decode(b64))
    except Exception:
        return None
    return tick_from_fields(
        id=pd.id,
        price=pd.price,
        time=pd.time,
        market_hours=pd.market_hours,
        previous_close=pd.previous_close,
        price_hint=pd.price_hint,
    )


def encode_frame(**fields) -> str:
    """Test helper: build a frame exactly as Yahoo sends it."""
    pd = PricingData(**fields)
    return json.dumps(
        {"type": "pricing", "message": base64.b64encode(pd.SerializeToString()).decode()}
    )
