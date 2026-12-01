"""Value types for the market module. All immutable."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum
from typing import Literal

MAX_TRACKED_TICKERS = 50

Session = Literal["pre", "regular", "post"]
Direction = Literal["up", "down", "flat"]


class PriceStatus(StrEnum):
    PENDING = "pending"  # tracked, no price yet
    LIVE = "live"  # usable for display, valuation and trading
    STALE = "stale"  # retained price without established coverage


class ProviderStatus(StrEnum):
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    DEGRADED = "degraded"  # derived; never passed to set_provider_status()


class BaselineStatus(StrEnum):
    READY = "ready"
    PENDING = "pending"


class UpdateResult(StrEnum):
    APPLIED = "applied"  # new price stored
    CONFIRMED = "confirmed"  # price kept (ours is newer or equal); quote re-verified
    REJECTED = "rejected"  # untracked, invalid price or obsolete generation


@dataclass(frozen=True, slots=True)
class MarketState:
    state: Literal["open", "closed"]
    session: Session | None  # None while closed

    def to_dict(self) -> dict:
        return {"state": self.state, "session": self.session}


OPEN_REGULAR = MarketState("open", "regular")
CLOSED = MarketState("closed", None)


@dataclass(frozen=True, slots=True)
class Quote:
    """Raw facts about one tracked ticker. The cache swaps whole objects."""

    ticker: str
    price: float | None = None  # None = pending
    previous_price: float | None = None  # previous tick (change / direction)
    source: str | None = None  # "simulator" | "yahoo" | "massive"
    source_timestamp: float | None = None  # market time of the price, Unix seconds
    received_at: float | None = None  # when we stored it, Unix seconds
    # daily baseline
    previous_close: float | None = None
    previous_close_for_trading_date: date | None = None
    # coverage evidence (PLAN §6 "Coverage recovery")
    verified_generation: int | None = None  # generation in which this quote was verified
    verified_since: float | None = None  # first verification time within that generation
    session_evidence: date | None = None  # latest trading session this price is proven for

    def with_(self, **changes) -> Quote:
        return replace(self, **changes)


@dataclass(frozen=True, slots=True)
class QuoteView:
    """A Quote evaluated against the clock: what APIs and SSE serialize."""

    ticker: str
    price: float | None
    previous_price: float | None
    change: float | None
    change_percent: float | None  # rounded half-up, 4 dp
    direction: Direction | None
    previous_close: float | None  # None unless the baseline is ready
    daily_change_percent: float | None  # rounded half-up, 4 dp
    baseline_status: BaselineStatus
    source: str | None
    source_timestamp: float | None
    received_at: float | None
    age_seconds: float | None
    status: PriceStatus

    def to_sse_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "price": self.price,
            "previous_price": self.previous_price,
            "change": self.change,
            "change_percent": self.change_percent,
            "direction": self.direction,
            "previous_close": self.previous_close,
            "daily_change_percent": self.daily_change_percent,
            "baseline_status": self.baseline_status.value,
            "source": self.source,
            "source_timestamp": self.source_timestamp,
            "received_at": self.received_at,
            "age_seconds": self.age_seconds,
            "status": self.status.value,
        }

    def to_watchlist_dict(self) -> dict:
        """PLAN §8 GET /api/watchlist item shape."""
        return {
            "ticker": self.ticker,
            "price": self.price,
            "previous_price": self.previous_price,
            "previous_close": self.previous_close,
            "daily_change_percent": self.daily_change_percent,
            "direction": self.direction,
            "status": self.status.value,
            "age_seconds": self.age_seconds,
        }


@dataclass(frozen=True, slots=True)
class LookupResult:
    """SymbolLookup output: validation plus a provisional quote. No side effects."""

    symbol: str  # canonical (dot form)
    instrument_type: str  # "EQUITY" | "ETF"
    exchange: str | None
    price: float | None  # None = supported, but no eligible price now
    source: str
    source_timestamp: float | None
    previous_close: float | None
    previous_close_for_trading_date: date | None
    fetched_at: float  # wall time the lookup completed
    generation: int  # coverage generation when the lookup STARTED
    session_evidence: date | None  # trading session the price belongs to

    def as_quote(self) -> Quote:
        """The provisional quote, judged by exactly the same rules as cached quotes."""
        has_price = self.price is not None
        return Quote(
            ticker=self.symbol,
            price=self.price,
            previous_price=self.price,
            source=self.source,
            source_timestamp=self.source_timestamp,
            received_at=self.fetched_at,
            previous_close=self.previous_close,
            previous_close_for_trading_date=self.previous_close_for_trading_date,
            verified_generation=self.generation if has_price else None,
            verified_since=self.fetched_at if has_price else None,
            session_evidence=self.session_evidence,
        )


@dataclass(frozen=True, slots=True)
class LookupBatch:
    found: dict[str, LookupResult] = field(default_factory=dict)  # supported (price may be None)
    unknown: frozenset[str] = frozenset()  # confirmed unsupported
