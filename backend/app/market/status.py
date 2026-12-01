"""Status, daily change and output rounding. Pure: no I/O, no clock reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .market_hours import SessionTimes
from .models import (
    BaselineStatus,
    Direction,
    MarketState,
    PriceStatus,
    ProviderStatus,
    Quote,
    QuoteView,
)

_Q4 = Decimal("0.0001")


def round_pct(x: float | None) -> float | None:
    """Half-up to 4 dp, on output only (PLAN §8)."""
    if x is None:
        return None
    return float(Decimal(repr(x)).quantize(_Q4, rounding=ROUND_HALF_UP))


def exact_change(price: float, previous: float) -> float:
    """price − previous without binary noise (190.52 − 190.41 → 0.11)."""
    return float(Decimal(repr(price)) - Decimal(repr(previous)))


@dataclass(frozen=True, slots=True)
class StatusContext:
    """Everything compute_status needs besides the quote. Built once per snapshot."""

    provider_name: str
    provider_status: ProviderStatus  # degraded already applied
    generation: int
    market: MarketState
    last_session: SessionTimes  # latest completed extended session
    expected_trading_date: date
    now: float


def compute_status(q: Quote, ctx: StatusContext) -> PriceStatus:
    if q.price is None:
        return PriceStatus.PENDING
    if ctx.provider_name == "simulator":
        return PriceStatus.LIVE  # always open, never stale
    if q.verified_generation != ctx.generation:
        return PriceStatus.STALE  # retained across a coverage gap
    if ctx.market.state == "open":
        return (
            PriceStatus.LIVE
            if ctx.provider_status is ProviderStatus.CONNECTED
            else PriceStatus.STALE
        )
    # Market closed: need evidence covering the latest completed extended session.
    close_ts = ctx.last_session.post_close.timestamp()
    continuous = q.verified_since is not None and q.verified_since <= close_ts
    proven = q.session_evidence is not None and q.session_evidence >= ctx.last_session.trading_date
    return PriceStatus.LIVE if (continuous or proven) else PriceStatus.STALE


def daily_change(q: Quote, expected: date) -> tuple[float | None, BaselineStatus]:
    if (
        q.price is None
        or q.previous_close is None
        or q.previous_close <= 0
        or q.previous_close_for_trading_date != expected
    ):
        return None, BaselineStatus.PENDING
    return (q.price / q.previous_close - 1.0) * 100.0, BaselineStatus.READY


def build_view(q: Quote, ctx: StatusContext) -> QuoteView:
    status = compute_status(q, ctx)
    dcp, baseline = daily_change(q, ctx.expected_trading_date)
    change = change_pct = None
    direction: Direction | None = None
    if q.price is not None and q.previous_price is not None:
        change = exact_change(q.price, q.previous_price)
        change_pct = round_pct(change / q.previous_price * 100.0) if q.previous_price else None
        direction = "up" if change > 0 else "down" if change < 0 else "flat"
    age = (
        round(max(0.0, ctx.now - q.source_timestamp), 1) if q.source_timestamp is not None else None
    )
    return QuoteView(
        ticker=q.ticker,
        price=q.price,
        previous_price=q.previous_price,
        change=change,
        change_percent=change_pct,
        direction=direction,
        previous_close=q.previous_close if baseline is BaselineStatus.READY else None,
        daily_change_percent=round_pct(dcp),
        baseline_status=baseline,
        source=q.source,
        source_timestamp=q.source_timestamp,
        received_at=q.received_at,
        age_seconds=age,
        status=status,
    )
