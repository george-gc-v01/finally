"""Data models for market data."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal


def round_pct(value: float | None) -> float | None:
    """Round a percentage half-up to 4 decimal places."""
    if value is None:
        return None
    return float(Decimal(repr(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class PriceUpdate:
    """Immutable snapshot of a single ticker's tick-to-tick price change."""

    ticker: str
    price: float
    previous_price: float
    timestamp: float = field(default_factory=time.time)  # Unix seconds

    @property
    def change(self) -> float:
        """Absolute price change from previous update."""
        return round(self.price - self.previous_price, 4)

    @property
    def change_percent(self) -> float:
        """Percentage change from previous update."""
        if self.previous_price == 0:
            return 0.0
        return round((self.price - self.previous_price) / self.previous_price * 100, 4)

    @property
    def direction(self) -> str:
        """'up', 'down', or 'flat'."""
        if self.price > self.previous_price:
            return "up"
        elif self.price < self.previous_price:
            return "down"
        return "flat"

    def to_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "price": self.price,
            "previous_price": self.previous_price,
            "timestamp": self.timestamp,
            "change": self.change,
            "change_percent": self.change_percent,
            "direction": self.direction,
        }


@dataclass(slots=True)
class QuoteEntry:
    """Mutable per-ticker cache entry. Only touched under the PriceCache lock."""

    ticker: str
    price: float | None = None
    previous_price: float | None = None
    previous_close: float | None = None
    previous_close_date: date | None = None  # trading date the previous close applies to
    source: str | None = None
    source_timestamp: float | None = None
    received_at: float | None = None
    verified_generation: int | None = None  # coverage generation that last verified the quote
    verified_at: float | None = None
    closed_evidence_date: date | None = None  # completed session this quote is proven to cover


@dataclass(frozen=True, slots=True)
class LookupResult:
    """Result of a side-effect-free symbol lookup (validation + provisional quote).

    ``generation`` is the provider coverage generation captured when the lookup
    started; ``session_date`` is the ET trading date the quoted price belongs to.
    """

    ticker: str
    supported: bool
    price: float | None = None
    source_timestamp: float | None = None
    previous_close: float | None = None
    previous_close_date: date | None = None
    quote_type: str | None = None
    exchange: str | None = None
    source: str = ""
    generation: int | None = None
    session_date: date | None = None
    fetched_at: float = 0.0
