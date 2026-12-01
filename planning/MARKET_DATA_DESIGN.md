# Market Data Backend: Detailed Design

Implementation-level design for everything in `backend/app/market/`: the unified API, the price cache and freshness rules, market hours, and the three providers (simulator, Yahoo, Massive), plus SSE and how the rest of the backend plugs in. Every module has code you can implement from directly.

| | |
|---|---|
| **Authority** | `PLAN.md` §5–§8 wins over this document. Where this document refines `MARKET_INTERFACE.md`, this document wins (see §0.2). |
| **Supersedes** | `planning/archive/MARKET_DATA_DESIGN.md` (simulator + Massive only, old SSE format). |
| **Companions** | `MARKET_INTERFACE.md` (contract), `MARKET_SIMULATOR.md` (GBM maths), `MASSIVE_API.md` (Massive endpoints). |
| **Verified against** | `yfinance` 1.8.0 source (`live.py`, `pricing.proto`, `data.py`, `scrapers/quote.py`), the `massive` client as documented in `MASSIVE_API.md`, and the current code in `backend/app/market/`. |

---

## Contents

0. [Scope, decisions and refinements](#0-scope-decisions-and-refinements)
1. [Architecture](#1-architecture)
2. [Module layout and dependencies](#2-module-layout-and-dependencies)
3. [Foundations: errors, symbols, models](#3-foundations-errors-symbols-models)
4. [Market hours and calendars](#4-market-hours-and-calendars)
5. [Freshness rules (`status.py`)](#5-freshness-rules-statuspy)
6. [The price cache (`cache.py`)](#6-the-price-cache-cachepy)
7. [The two contracts (`interface.py`)](#7-the-two-contracts-interfacepy)
8. [Simulator](#8-simulator)
9. [Yahoo provider](#9-yahoo-provider)
10. [Massive provider (minimal adaptation)](#10-massive-provider-minimal-adaptation)
11. [Factory](#11-factory)
12. [SSE endpoint (`stream.py`)](#12-sse-endpoint-streampy)
13. [Integration with the rest of the backend](#13-integration-with-the-rest-of-the-backend)
14. [Public API](#14-public-api)
15. [Testing](#15-testing)
16. [Implementation order and checklist](#16-implementation-order-and-checklist)
17. [Configuration reference](#17-configuration-reference)
18. [Risks and open points](#18-risks-and-open-points)

---

## 0. Scope, decisions and refinements

### 0.1 What this covers (PLAN.md §6 "Required Changes to the Market Module")

| # | PLAN item | Here |
|---|---|---|
| 1 | Yahoo provider | §9 |
| 2 | Provider factory on `MARKET_DATA_PROVIDER` | §11 |
| 3 | Simulator live seeds | §8.2 |
| 4 | Price model and cache | §3.3, §5, §6 |
| 5 | Market hours | §4 |
| 6 | SSE full snapshots + 5s heartbeat | §12 |
| 7 | Massive adaptation | §10 |
| 8 | Tests | §15 |

Out of scope (owned by the portfolio/API layer, shown only where they touch market data): the tracking coordinator, trade execution, valuation, the chat flow, HTTP error envelopes.

### 0.2 Refinements to `MARKET_INTERFACE.md`

All of these stay inside PLAN.md's rules; they make the interface implementable without ambiguity.

| Topic | `MARKET_INTERFACE.md` | This design | Why |
|---|---|---|---|
| Coverage timestamp | `verified_at` (time of verification) | **`verified_since`**: when the quote was *first* verified in the current generation; later confirmations in the same generation don't move it | "Covered through the close" means verified before the close **and** no gap since. A later REST confirmation must not erase that evidence |
| Degraded | derived at read time; the first read bumps the generation | Read stays pure. The Yahoo **watchdog** (1s) calls `cache.check_degraded(now)`, which flips a flag and bumps the generation once per episode | No side effects in reads; ≤1s detection lag |
| Degraded quiet clock | `now − last_activity` | `now − max(last_activity, connected_at, current_session_start)` | Otherwise every 04:00 pre-market open and the 09:30 open would instantly look degraded after a quiet night |
| REST vs older cached tick | rejected | `update()` returns **`CONFIRMED`**: price kept, quote re-verified in the current generation | A REST refresh that is *behind* our stream tick still proves coverage. This is PLAN's "never overwrite a newer stream quote" plus "a qualifying REST refresh verifies" |
| Yahoo REST call | `yf.download(...)` / `fast_info` | **Batched `v7/finance/quote`** through yfinance's own session (`YfData`) | PLAN requires a `quoteType`/US-exchange check. `download` and `fast_info` don't return `quoteType`; the v7 quote endpoint returns type, exchange, pre/regular/post prices and times, and previous close in **one** call. Fallback in §9.3.4 |
| Yahoo WebSocket | `yf.AsyncWebSocket` per connect | `websockets` directly + yfinance's `PricingData` decoder | PLAN allows either. Using `websockets` directly removes every `AsyncWebSocket` pitfall (no hidden heartbeat task, no hidden reconnect, no `MessageToDict` string-ints) |
| Unpublished baseline | — | `previous_close` is published as `null` while `baseline_status` is `pending` | PLAN: "keep old values internally, publish … pending" |
| Market state source | functions on `market_hours` | injected **`MarketCalendar`** (`NyseCalendar` / `AlwaysOpenCalendar`) | The simulator is always open; tests inject a calendar and clock |
| Suspend detection | — | A wall-clock jump > 30s between watchdog ticks is a coverage gap | PLAN's "miss 04:00 / missed close through suspension" cases |

### 0.3 Non-negotiables (from PLAN.md, restated as code rules)

1. **The database decides membership.** Only reconciliation calls `cache.track/untrack` and `source.add_ticker/remove_ticker`. Providers call `cache.update()` and status methods, nothing else.
2. **Unknown is never zero.** No `0.0` for a missing price, timestamp or baseline. Use `None`.
3. **Never go backwards.** A slower or older result never replaces a newer price, baseline or generation.
4. **Status and age are computed at serialization** from raw facts plus the clock.
5. **No silent fallback.** A real provider never writes simulated prices.
6. **Every network call has a 5s timeout**, runs off the event loop, and can't kill a background loop.

---

## 1. Architecture

```
                        ┌──────────────────────────── backend/app/market ─────────────────────────────┐
  env ──► factory ──►   │  MarketData(cache, source, lookup, calendar)                                │
                        │                                                                             │
                        │  MarketDataSource (lifecycle)          SymbolLookup (side-effect free)      │
                        │  ├── SimulatorDataSource ── GBM        ├── SimulatorLookup                  │
                        │  ├── YahooDataSource ── WS + REST      ├── YahooLookup ── YahooQuoteClient  │
                        │  └── MassiveDataSource ── REST poll    └── MassiveLookup                    │
                        │            │ update()/confirm/status            │ LookupResult             │
                        │            ▼                                    ▼ (request-local)          │
                        │  PriceCache: Quote per tracked ticker, provider status, coverage           │
                        │             generation, version   ──►  status.py (pure)  ◄── MarketCalendar │
                        └───────┬───────────────────────┬──────────────────────┬──────────────────────┘
                                │ snapshot(now)         │ view(t, now)         │ evaluate(quote, now)
                                ▼                       ▼                      ▼
                       /api/stream/prices        watchlist / portfolio    trade price eligibility
                       (SSE, 500ms / 5s)         valuation, snapshots     (provisional quotes)

  TrackingCoordinator (portfolio layer, asyncio.Lock) ── reconcile() ──► cache.track/untrack
                                                                       ► source.add_ticker/remove_ticker
```

**Concurrency model.** Everything runs on the single asyncio event loop. Blocking REST calls (yfinance, `massive`) run in `asyncio.to_thread` under `asyncio.wait_for(..., 5)`, and their *results are applied on the loop* after the `await`. The cache still takes a `threading.Lock` (cheap, and safe if a future caller writes from a thread).

**Background tasks per provider**

| Provider | Tasks |
|---|---|
| Simulator | `simulator-loop` (500ms step) |
| Yahoo | `yahoo-connection` (owns the socket and reconnects), `yahoo-heartbeat` (15s re-subscribe, one per socket), `yahoo-watchdog` (1s: degraded, suspend, rollover, minute repair), short-lived `yahoo-refresh` tasks |
| Massive | `massive-poller` (default 15s) |

---

## 2. Module layout and dependencies

```
backend/app/market/
├── __init__.py          public exports (§14)                                       rewrite
├── errors.py            InvalidTickerError, UnknownSymbolError,                    new
│                        ProviderUnavailableError, MarketConfigError
├── symbols.py           normalize_ticker, to_yahoo / from_yahoo                    new
├── models.py            enums, MarketState, Quote, QuoteView, LookupResult,        rewrite
│                        LookupBatch, UpdateResult, MAX_TRACKED_TICKERS
├── market_hours.py      NYSE calendar, sessions, early closes, MarketCalendar      new
├── status.py            compute_status(), daily_change(), rounding helpers        new
├── cache.py             PriceCache                                                rewrite
├── interface.py         MarketDataSource, SymbolLookup                             rewrite
├── seed_prices.py       static seeds, GBM params, correlations                     keep
├── yahoo_quotes.py      YahooQuoteClient (batched v7 quote), YahooRestQuote        new
├── live_seeds.py        fetch_live_seeds() for the simulator                       new
├── simulator.py         GBMSimulator, SimulatorDataSource, SimulatorLookup         extend
├── yahoo_stream.py      decode_frame(), StreamTick (pure)                          new
├── yahoo_client.py      YahooDataSource, YahooLookup                               new
├── massive_client.py    MassiveDataSource, MassiveLookup, quote_from_snapshot      adapt
├── factory.py           MarketData, create_market_data()                           rewrite
└── stream.py            create_stream_router()                                     rewrite
```

`pyproject.toml` additions:

```toml
dependencies = [
    "fastapi>=0.115.0",
    "uvicorn[standard]>=0.32.0",
    "numpy>=2.0.0",
    "massive>=1.0.0",
    "rich>=13.0.0",
    "yfinance>=0.2.54",      # AsyncWebSocket era: pricing_pb2.PricingData, YfData (1.8.0 current)
    "holidays>=0.50",        # holidays.financial_holidays("NYSE")
    "websockets>=13.0",      # explicit: we use it directly (also a yfinance dependency)
]
```

`protobuf` comes with yfinance. `tzdata` isn't needed on Debian-based images (system zoneinfo); add `tzdata` if the image lacks `/usr/share/zoneinfo`.

---

## 3. Foundations: errors, symbols, models

### 3.1 `errors.py`

```python
"""Market-module exceptions. The API layer maps them to PLAN §8 envelopes."""

from __future__ import annotations


class MarketError(Exception):
    """Base class."""


class InvalidTickerError(MarketError):
    """422 validation_error: the input fails the canonical grammar."""

    def __init__(self, field: str, problem: str) -> None:
        super().__init__(f"{field}: {problem}")
        self.field = field
        self.problem = problem


class UnknownSymbolError(MarketError):
    """404 unknown_symbol: confirmed unsupported by the provider."""

    def __init__(self, symbol: str) -> None:
        super().__init__(f"{symbol} is not a supported US stock or ETF")
        self.symbol = symbol


class ProviderUnavailableError(MarketError):
    """503 provider_unavailable: the lookup itself failed (timeout, network, rate limit)."""

    MESSAGE = "Couldn't reach the market data provider — try again"

    def __init__(self, cause: str = "") -> None:
        super().__init__(self.MESSAGE if not cause else f"{self.MESSAGE} ({cause})")
        self.cause = cause


class MarketConfigError(MarketError):
    """Bad MARKET_DATA_PROVIDER configuration: startup must fail."""
```

### 3.2 `symbols.py`

```python
"""Canonical ticker form and provider symbol mapping."""

from __future__ import annotations

import re

from .errors import InvalidTickerError

TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


def normalize_ticker(raw: object, field: str = "ticker") -> str:
    """Trim, uppercase, class-share hyphen → dot (BRK-B → BRK.B), then check the grammar.

    Used for REST paths and bodies, the trade bar, and LLM actions.
    """
    if not isinstance(raw, str):
        raise InvalidTickerError(field, "must be a string")
    t = raw.strip().upper().replace("-", ".")
    if not TICKER_RE.fullmatch(t):
        raise InvalidTickerError(field, "must match ^[A-Z][A-Z0-9.]{0,9}$")
    return t


def to_yahoo(ticker: str) -> str:
    """Canonical → Yahoo (BRK.B → BRK-B)."""
    return ticker.replace(".", "-")


def from_yahoo(symbol: str) -> str:
    """Yahoo → canonical (BRK-B → BRK.B)."""
    return symbol.upper().replace("-", ".")
```

Massive uses the dot form natively, so it needs no mapping.

### 3.3 `models.py`

```python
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
    PENDING = "pending"   # tracked, no price yet
    LIVE = "live"         # usable for display, valuation and trading
    STALE = "stale"       # retained price without established coverage


class ProviderStatus(StrEnum):
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    DEGRADED = "degraded"       # derived; never passed to set_provider_status()


class BaselineStatus(StrEnum):
    READY = "ready"
    PENDING = "pending"


class UpdateResult(StrEnum):
    APPLIED = "applied"         # new price stored
    CONFIRMED = "confirmed"     # price kept (ours is newer or equal); quote re-verified
    REJECTED = "rejected"       # untracked, invalid price or obsolete generation


@dataclass(frozen=True, slots=True)
class MarketState:
    state: Literal["open", "closed"]
    session: Session | None     # None while closed

    def to_dict(self) -> dict:
        return {"state": self.state, "session": self.session}


OPEN_REGULAR = MarketState("open", "regular")
CLOSED = MarketState("closed", None)


@dataclass(frozen=True, slots=True)
class Quote:
    """Raw facts about one tracked ticker. The cache swaps whole objects."""

    ticker: str
    price: float | None = None               # None = pending
    previous_price: float | None = None      # previous tick (change / direction / flash hint)
    source: str | None = None                # "simulator" | "yahoo" | "massive"
    source_timestamp: float | None = None    # market time of the price, Unix seconds
    received_at: float | None = None         # when we stored it, Unix seconds
    # daily baseline
    previous_close: float | None = None
    previous_close_for_trading_date: date | None = None
    # coverage evidence (PLAN §6 "Coverage recovery")
    verified_generation: int | None = None   # generation in which this quote was verified
    verified_since: float | None = None      # first verification time within that generation
    session_evidence: date | None = None     # latest trading session this price is proven to belong to

    def with_(self, **changes) -> "Quote":
        return replace(self, **changes)


@dataclass(frozen=True, slots=True)
class QuoteView:
    """A Quote evaluated against the clock: what APIs and SSE serialize."""

    ticker: str
    price: float | None
    previous_price: float | None
    change: float | None
    change_percent: float | None             # rounded half-up, 4 dp
    direction: Direction | None
    previous_close: float | None             # None unless baseline is ready
    daily_change_percent: float | None       # rounded half-up, 4 dp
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

    symbol: str                                # canonical (dot form)
    instrument_type: str                       # "EQUITY" | "ETF"
    exchange: str | None
    price: float | None                        # None = supported, but no eligible price now
    source: str
    source_timestamp: float | None
    previous_close: float | None
    previous_close_for_trading_date: date | None
    fetched_at: float                          # wall time the lookup completed
    generation: int                            # coverage generation when the lookup STARTED
    session_evidence: date | None              # trading session the price belongs to

    def as_quote(self) -> Quote:
        """The provisional quote, judged by exactly the same rules as cached quotes."""
        return Quote(
            ticker=self.symbol,
            price=self.price,
            previous_price=self.price,
            source=self.source,
            source_timestamp=self.source_timestamp,
            received_at=self.fetched_at,
            previous_close=self.previous_close,
            previous_close_for_trading_date=self.previous_close_for_trading_date,
            verified_generation=self.generation if self.price is not None else None,
            verified_since=self.fetched_at if self.price is not None else None,
            session_evidence=self.session_evidence,
        )


@dataclass(frozen=True, slots=True)
class LookupBatch:
    found: dict[str, LookupResult] = field(default_factory=dict)   # supported (price may be None)
    unknown: frozenset[str] = frozenset()                          # confirmed unsupported
```

---

## 4. Market hours and calendars

### 4.1 `market_hours.py`

Pure and offline. All in `America/New_York`.

```python
"""NYSE trading calendar, sessions and trading dates (offline)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Protocol
from zoneinfo import ZoneInfo

import holidays

from .models import CLOSED, OPEN_REGULAR, MarketState, Session

NY = ZoneInfo("America/New_York")

PRE_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
POST_CLOSE = time(20, 0)
EARLY_REGULAR_CLOSE = time(13, 0)
EARLY_POST_CLOSE = time(17, 0)

DEGRADED_THRESHOLD: dict[Session, float] = {"regular": 60.0, "pre": 600.0, "post": 600.0}

_NYSE = holidays.financial_holidays("NYSE")      # expands years lazily on lookup


@dataclass(frozen=True, slots=True)
class SessionTimes:
    trading_date: date
    pre_open: datetime
    regular_open: datetime
    regular_close: datetime
    post_close: datetime

    def session_at(self, dt: datetime) -> Session | None:
        if self.pre_open <= dt < self.regular_open:
            return "pre"
        if self.regular_open <= dt < self.regular_close:
            return "regular"
        if self.regular_close <= dt < self.post_close:
            return "post"
        return None

    def session_start(self, session: Session) -> datetime:
        return {"pre": self.pre_open, "regular": self.regular_open,
                "post": self.regular_close}[session]


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _NYSE


def _thanksgiving(year: int) -> date:
    nov1 = date(year, 11, 1)
    first_thu = nov1 + timedelta(days=(3 - nov1.weekday()) % 7)
    return first_thu + timedelta(weeks=3)


def is_early_close(d: date) -> bool:
    """13:00 close: day after Thanksgiving, Christmas Eve, July 3 — each only if a trading day."""
    if not is_trading_day(d):
        return False
    return d in {_thanksgiving(d.year) + timedelta(days=1),
                 date(d.year, 12, 24),
                 date(d.year, 7, 3)}


@lru_cache(maxsize=512)
def session_times(d: date) -> SessionTimes:
    if not is_trading_day(d):
        raise ValueError(f"{d} is not an NYSE trading day")
    early = is_early_close(d)
    at = lambda t: datetime.combine(d, t, NY)  # noqa: E731
    return SessionTimes(
        trading_date=d,
        pre_open=at(PRE_OPEN),
        regular_open=at(REGULAR_OPEN),
        regular_close=at(EARLY_REGULAR_CLOSE if early else REGULAR_CLOSE),
        post_close=at(EARLY_POST_CLOSE if early else POST_CLOSE),
    )


def _ny(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, NY)


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def market_state(now: float) -> MarketState:
    dt = _ny(now)
    if not is_trading_day(dt.date()):
        return CLOSED
    session = session_times(dt.date()).session_at(dt)
    return MarketState("open", session) if session else CLOSED


def current_trading_date(now: float) -> date:
    """The trading day whose 04:00 ET has most recently passed (Saturday → Friday)."""
    dt = _ny(now)
    d = dt.date() if dt.time() >= PRE_OPEN else dt.date() - timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def last_completed_session(now: float) -> SessionTimes:
    """Most recent trading day whose extended session (post close) has ended."""
    dt = _ny(now)
    d = dt.date()
    while True:
        if is_trading_day(d) and session_times(d).post_close <= dt:
            return session_times(d)
        d -= timedelta(days=1)


def session_for_timestamp(ts: float | None) -> date | None:
    """Trading date whose extended session [04:00, post close) contains ts, else None."""
    if ts is None:
        return None
    dt = _ny(ts)
    if not is_trading_day(dt.date()):
        return None
    return dt.date() if session_times(dt.date()).session_at(dt) else None


def session_start(now: float) -> float | None:
    """Start of the current session (04:00, 09:30 or the regular close), or None if closed."""
    dt = _ny(now)
    if not is_trading_day(dt.date()):
        return None
    st = session_times(dt.date())
    s = st.session_at(dt)
    return st.session_start(s).timestamp() if s else None


# ── injectable calendars ───────────────────────────────────────────────────────

class MarketCalendar(Protocol):
    def market_state(self, now: float) -> MarketState: ...
    def current_trading_date(self, now: float) -> date: ...
    def last_completed_session(self, now: float) -> SessionTimes: ...
    def session_start(self, now: float) -> float | None: ...


class NyseCalendar:
    """Real providers (Yahoo, Massive)."""
    market_state = staticmethod(market_state)
    current_trading_date = staticmethod(current_trading_date)
    last_completed_session = staticmethod(last_completed_session)
    session_start = staticmethod(session_start)


class AlwaysOpenCalendar(NyseCalendar):
    """Simulator: always open/regular, but trading dates still roll at 04:00 ET."""

    def market_state(self, now: float) -> MarketState:   # type: ignore[override]
        return OPEN_REGULAR

    def session_start(self, now: float) -> float | None:  # type: ignore[override]
        return None
```

### 4.2 Worked examples (unit-test these)

| Instant (ET) | `market_state` | `current_trading_date` | `last_completed_session` |
|---|---|---|---|
| Wed 2026-11-25 03:59 | closed | Tue 11-24 | Tue 11-24 |
| Wed 2026-11-25 04:00 | open / pre | Wed 11-25 | Tue 11-24 |
| Wed 2026-11-25 09:30 | open / regular | Wed 11-25 | Tue 11-24 |
| Wed 2026-11-25 16:00 | open / post | Wed 11-25 | Tue 11-24 |
| Wed 2026-11-25 20:00 | closed | Wed 11-25 | Wed 11-25 |
| Thu 2026-11-26 12:00 (Thanksgiving) | closed | Wed 11-25 | Wed 11-25 |
| Fri 2026-11-27 12:59 (early close) | open / regular | Fri 11-27 | Wed 11-25 |
| Fri 2026-11-27 13:00 | open / post | Fri 11-27 | Wed 11-25 |
| Fri 2026-11-27 17:00 | closed | Fri 11-27 | Fri 11-27 |
| Sat 2026-11-28 10:00 | closed | Fri 11-27 | Fri 11-27 |

---

## 5. Freshness rules (`status.py`)

Pure functions. The cache calls them at serialization time with the clock and the current provider state.

```python
"""Status, daily change and output rounding. Pure: no I/O, no clock reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .market_hours import SessionTimes
from .models import (BaselineStatus, Direction, MarketState, PriceStatus,
                     ProviderStatus, Quote, QuoteView)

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
    provider_status: ProviderStatus          # degraded already applied
    generation: int
    market: MarketState
    last_session: SessionTimes                # latest completed extended session
    expected_trading_date: date
    now: float


def compute_status(q: Quote, ctx: StatusContext) -> PriceStatus:
    if q.price is None:
        return PriceStatus.PENDING
    if ctx.provider_name == "simulator":
        return PriceStatus.LIVE                                       # always open, never stale
    if q.verified_generation != ctx.generation:
        return PriceStatus.STALE                                      # retained across a gap
    if ctx.market.state == "open":
        return (PriceStatus.LIVE if ctx.provider_status is ProviderStatus.CONNECTED
                else PriceStatus.STALE)
    # Market closed: need evidence covering the latest completed extended session.
    close_ts = ctx.last_session.post_close.timestamp()
    continuous = q.verified_since is not None and q.verified_since <= close_ts
    proven = (q.session_evidence is not None
              and q.session_evidence >= ctx.last_session.trading_date)
    return PriceStatus.LIVE if (continuous or proven) else PriceStatus.STALE


def daily_change(q: Quote, expected: date) -> tuple[float | None, BaselineStatus]:
    if (q.price is None or q.previous_close is None or q.previous_close <= 0
            or q.previous_close_for_trading_date != expected):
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
    age = (round(max(0.0, ctx.now - q.source_timestamp), 1)
           if q.source_timestamp is not None else None)
    return QuoteView(
        ticker=q.ticker, price=q.price, previous_price=q.previous_price,
        change=change, change_percent=change_pct, direction=direction,
        previous_close=q.previous_close if baseline is BaselineStatus.READY else None,
        daily_change_percent=round_pct(dcp), baseline_status=baseline,
        source=q.source, source_timestamp=q.source_timestamp, received_at=q.received_at,
        age_seconds=age, status=status,
    )
```

**Why `verified_since ≤ close` means coverage.** A quote verified in generation *g* before the close, with *g* still current now, had no disconnect, degraded episode or suspension since. Any trade printed before the close would have reached us and replaced it.

**Decision table (real providers)**

| Price | Generation matches | Market | Provider | Evidence | Status |
|---|---|---|---|---|---|
| none | — | — | — | — | pending |
| yes | no | any | any | — | stale |
| yes | yes | open | connected | — | **live** |
| yes | yes | open | reconnecting / disconnected / degraded | — | stale |
| yes | yes | closed | any | `verified_since ≤ last post close` | **live** |
| yes | yes | closed | any | `session_evidence ≥ last session date` | **live** |
| yes | yes | closed | any | neither | stale |

`age_seconds` is always reported and never decides status.

---

## 6. The price cache (`cache.py`)

### 6.1 Responsibilities

| Area | Methods | Who calls |
|---|---|---|
| Membership | `track`, `untrack`, `tracked` | reconciliation only |
| Prices | `update` | providers |
| Baselines | `set_baseline` | providers |
| Provider state | `set_provider_status`, `mark_activity`, `check_degraded`, `begin_coverage_gap`, `coverage_generation` | providers |
| Reads | `get`, `view`, `views`, `snapshot`, `evaluate`, `provider_status`, `market_state`, `version` | SSE, API, portfolio, trades |

### 6.2 Implementation

```python
"""Thread-safe price cache with coverage tracking. The single source of truth for prices."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import date
from threading import Lock

from .market_hours import DEGRADED_THRESHOLD, MarketCalendar
from .models import (MarketState, PriceStatus, ProviderStatus, Quote, QuoteView,
                     UpdateResult)
from .status import StatusContext, build_view, compute_status

logger = logging.getLogger(__name__)


def _valid_price(p: float | None) -> bool:
    return p is not None and math.isfinite(p) and p > 0


class PriceCache:
    def __init__(self, provider_name: str, calendar: MarketCalendar,
                 clock: Callable[[], float] = time.time) -> None:
        self.provider_name = provider_name
        self._calendar = calendar
        self._clock = clock
        self._lock = Lock()
        self._quotes: dict[str, Quote] = {}              # insertion order = tracking order
        self._version = 0
        self._generation = 1                             # starts unverified (no quotes verified)
        self._status = ProviderStatus.DISCONNECTED
        self._connected_at: float | None = None
        self._last_activity: float | None = None
        self._degraded = False

    # ── membership (reconciliation only) ────────────────────────────────────
    def track(self, ticker: str) -> bool:
        with self._lock:
            if ticker in self._quotes:
                return False
            self._quotes[ticker] = Quote(ticker=ticker)
            self._version += 1
            return True

    def untrack(self, ticker: str) -> bool:
        with self._lock:
            if self._quotes.pop(ticker, None) is None:
                return False
            self._version += 1
            return True

    def tracked(self) -> list[str]:
        with self._lock:
            return list(self._quotes)

    # ── price writes (providers) ────────────────────────────────────────────
    def update(self, ticker: str, price: float | None, *, source_timestamp: float | None,
               received_at: float | None = None, generation: int | None = None,
               previous_close: float | None = None, baseline_date: date | None = None,
               session_evidence: date | None = None) -> UpdateResult:
        """Store a price, or confirm coverage of the price we already have.

        generation=None means "a stream frame arriving now" (current generation).
        REST results pass the generation captured when the request STARTED.
        """
        with self._lock:
            old = self._quotes.get(ticker)
            if old is None or not _valid_price(price):
                return UpdateResult.REJECTED
            gen = self._generation if generation is None else generation
            if gen < self._generation:
                return UpdateResult.REJECTED                     # obsolete (straddled a gap)
            now = received_at if received_at is not None else self._clock()

            verified_since = (old.verified_since
                              if old.verified_generation == gen and old.verified_since is not None
                              else now)
            evidence = max(filter(None, (old.session_evidence, session_evidence)), default=None)
            prev_close, prev_date = self._merge_baseline(old, previous_close, baseline_date)

            newer = (old.price is None or old.source_timestamp is None
                     or (source_timestamp is not None and source_timestamp > old.source_timestamp))
            if newer:
                new = old.with_(
                    price=price,
                    previous_price=old.price if old.price is not None else price,
                    source=self.provider_name, source_timestamp=source_timestamp,
                    received_at=now, previous_close=prev_close,
                    previous_close_for_trading_date=prev_date,
                    verified_generation=gen, verified_since=verified_since,
                    session_evidence=evidence)
                result = UpdateResult.APPLIED
            else:
                new = old.with_(previous_close=prev_close,
                                previous_close_for_trading_date=prev_date,
                                verified_generation=gen, verified_since=verified_since,
                                session_evidence=evidence)
                result = UpdateResult.CONFIRMED
            if new != old:
                self._quotes[ticker] = new
                self._version += 1
            return result

    def set_baseline(self, ticker: str, previous_close: float | None,
                     for_trading_date: date | None) -> bool:
        with self._lock:
            old = self._quotes.get(ticker)
            if old is None:
                return False
            pc, d = self._merge_baseline(old, previous_close, for_trading_date)
            if (pc, d) == (old.previous_close, old.previous_close_for_trading_date):
                return False
            self._quotes[ticker] = old.with_(previous_close=pc, previous_close_for_trading_date=d)
            self._version += 1
            return True

    @staticmethod
    def _merge_baseline(old: Quote, pc: float | None,
                        d: date | None) -> tuple[float | None, date | None]:
        """A positive baseline replaces the stored one only for the same or a newer date."""
        if not _valid_price(pc) or d is None:
            return old.previous_close, old.previous_close_for_trading_date
        if old.previous_close_for_trading_date is not None and d < old.previous_close_for_trading_date:
            return old.previous_close, old.previous_close_for_trading_date
        return pc, d

    # ── provider state ──────────────────────────────────────────────────────
    @property
    def coverage_generation(self) -> int:
        with self._lock:
            return self._generation

    def begin_coverage_gap(self, reason: str) -> int:
        """Disconnect, degraded entry or suspension: every retained quote becomes unverified."""
        with self._lock:
            self._generation += 1
            self._version += 1
            logger.info("Coverage gap (%s): generation → %d", reason, self._generation)
            return self._generation

    def set_provider_status(self, status: ProviderStatus) -> None:
        if status is ProviderStatus.DEGRADED:
            raise ValueError("degraded is derived; use check_degraded()")
        with self._lock:
            if status is ProviderStatus.CONNECTED and self._status is not ProviderStatus.CONNECTED:
                self._connected_at = self._clock()
            if status is not ProviderStatus.CONNECTED:
                self._degraded = False
            if status != self._status:
                self._status = status
                self._version += 1

    def mark_activity(self, at: float | None = None) -> bool:
        """Any frame received. Returns True if this ends a degraded episode
        (the caller must then start a coverage-recovery refresh)."""
        with self._lock:
            self._last_activity = at if at is not None else self._clock()
            if self._degraded:
                self._degraded = False
                self._version += 1
                return True
            return False

    def check_degraded(self, now: float | None = None) -> bool:
        """Called by the provider watchdog. Returns True when a degraded episode STARTS."""
        now = self._clock() if now is None else now
        market = self._calendar.market_state(now)
        with self._lock:
            if (self._degraded or self._status is not ProviderStatus.CONNECTED
                    or market.state != "open"):
                return False
            quiet_since = max(filter(None, (self._last_activity, self._connected_at,
                                            self._calendar.session_start(now))), default=now)
            if now - quiet_since <= DEGRADED_THRESHOLD[market.session]:
                return False
            self._degraded = True
            self._generation += 1
            self._version += 1
            logger.warning("Provider degraded: no frames for %.0fs (%s session); generation → %d",
                           now - quiet_since, market.session, self._generation)
            return True

    def provider_status(self) -> ProviderStatus:
        with self._lock:
            return ProviderStatus.DEGRADED if self._degraded else self._status

    def market_state(self, now: float | None = None) -> MarketState:
        return self._calendar.market_state(self._clock() if now is None else now)

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    # ── reads ───────────────────────────────────────────────────────────────
    def get(self, ticker: str) -> Quote | None:
        with self._lock:
            return self._quotes.get(ticker)

    def context(self, now: float | None = None) -> StatusContext:
        now = self._clock() if now is None else now
        with self._lock:
            status = ProviderStatus.DEGRADED if self._degraded else self._status
            gen = self._generation
        return StatusContext(
            provider_name=self.provider_name, provider_status=status, generation=gen,
            market=self._calendar.market_state(now),
            last_session=self._calendar.last_completed_session(now),
            expected_trading_date=self._calendar.current_trading_date(now), now=now)

    def view(self, ticker: str, now: float | None = None) -> QuoteView | None:
        q = self.get(ticker)
        return build_view(q, self.context(now)) if q else None

    def views(self, now: float | None = None) -> dict[str, QuoteView]:
        ctx = self.context(now)
        with self._lock:
            quotes = list(self._quotes.values())
        return {q.ticker: build_view(q, ctx) for q in quotes}

    def evaluate(self, quote: Quote, now: float | None = None) -> PriceStatus:
        """Judge a request-local (provisional) quote by the same rules as cached ones."""
        return compute_status(quote, self.context(now))

    def snapshot(self, now: float | None = None) -> dict:
        """PLAN §6 SSE payload."""
        ctx = self.context(now)
        with self._lock:
            quotes = list(self._quotes.values())
        return {
            "provider": {"name": self.provider_name, "status": ctx.provider_status.value},
            "market": ctx.market.to_dict(),
            "prices": {q.ticker: build_view(q, ctx).to_sse_dict() for q in quotes},
        }
```

### 6.3 `update()` rules

| Condition | Result |
|---|---|
| ticker not tracked | `REJECTED` (providers never create membership) |
| price `None`, NaN, ±∞ or ≤ 0 | `REJECTED` |
| `generation` older than current | `REJECTED` (obsolete REST result) |
| `source_timestamp` newer than stored, or nothing stored | `APPLIED`: new price, `previous_price = old price`, verified in `generation` |
| `source_timestamp` older or equal | `CONFIRMED`: price kept, baseline merged, verified in `generation` |
| any | baseline replaced only by a positive value for the same or a newer trading date |
| any | `verified_since` kept if already verified in this generation, else set to now |
| any | `session_evidence` only moves forward |

`version` bumps only when the stored quote actually changed, plus every membership, status, degraded and generation change. The SSE loop keys off it (§12).

---

## 7. The two contracts (`interface.py`)

```python
"""Provider contracts: lifecycle/subscriptions and side-effect-free lookup."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import ClassVar

from .models import LookupBatch, LookupResult


class MarketDataSource(ABC):
    """Owns background work and the desired subscription set. Writes ONLY via
    cache.update / set_baseline / set_provider_status / mark_activity /
    check_degraded / begin_coverage_gap. Never track/untrack."""

    name: ClassVar[str]

    @abstractmethod
    async def start(self, tickers: Sequence[str],
                    seeds: Mapping[str, LookupResult] | None = None) -> None:
        """Start for the initial desired set. Called once, after every ticker was
        cache.track()-ed. Returns promptly; a real provider that can't connect
        reports disconnected/reconnecting and keeps retrying. Never raises for
        network problems."""

    @abstractmethod
    async def stop(self) -> None:
        """Cancel tasks, close connections. Idempotent."""

    @abstractmethod
    async def add_ticker(self, ticker: str, seed: LookupResult | None = None) -> None:
        """Add to the desired set and best-effort subscribe. If `seed` (a successful
        pre-lock lookup) is given, install it with cache.update(generation=seed.generation)
        instead of looking the symbol up again. Idempotent."""

    @abstractmethod
    async def remove_ticker(self, ticker: str) -> None:
        """Drop from the desired set; best-effort unsubscribe. Never touches the cache."""

    @abstractmethod
    def get_tickers(self) -> list[str]:
        """The desired set (what a reconnect resubscribes)."""


class SymbolLookup(ABC):
    @abstractmethod
    async def lookup(self, symbols: Sequence[str]) -> LookupBatch:
        """Batched validation + provisional quotes for canonical symbols.

        - supported               → .found (price may be None)
        - confirmed unsupported   → .unknown           (API: 404 unknown_symbol)
        - the lookup itself fails → raise ProviderUnavailableError (API: 503)
        No cache writes, no subscriptions. Every network call: 5s timeout."""
```

**Shared helpers** (also in `interface.py`), used by every provider:

```python
async def cancel_tasks(*tasks: asyncio.Task | None) -> None:
    live = [t for t in tasks if t is not None and not t.done()]
    for t in live:
        t.cancel()
    await asyncio.gather(*live, return_exceptions=True)


def install_lookup(cache: PriceCache, s: LookupResult) -> UpdateResult:
    """Install a pre-lock lookup result as the ticker's quote, under the generation the
    lookup STARTED in, so it is rejected if a coverage gap happened meanwhile and never
    overwrites a newer quote. A supported symbol without a price contributes only its baseline."""
    if s.price is None:
        cache.set_baseline(s.symbol, s.previous_close, s.previous_close_for_trading_date)
        return UpdateResult.REJECTED
    return cache.update(s.symbol, s.price, source_timestamp=s.source_timestamp,
                        received_at=s.fetched_at, generation=s.generation,
                        previous_close=s.previous_close,
                        baseline_date=s.previous_close_for_trading_date,
                        session_evidence=s.session_evidence)
```

---

## 8. Simulator

The maths (GBM, Cholesky correlation, random events) is unchanged and documented in `MARKET_SIMULATOR.md` §2–§4. This section is the code-level target.

### 8.1 Guarantees

Market `open/regular` always; provider `connected` from `start()`; every tracked ticker gets a price on `add_ticker` and is `live` immediately; baseline always `ready`; prices at 4 dp; no network unless `SIMULATOR_LIVE_SEEDS=true`.

### 8.2 `live_seeds.py`

Shares the Yahoo REST client (§9.3) so there is exactly one place that talks to Yahoo's REST API.

```python
"""Best-effort Yahoo seeding for the simulator. Never raises."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .errors import ProviderUnavailableError
from .yahoo_quotes import YahooQuoteClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Seed:
    price: float
    previous_close: float | None


async def fetch_live_seeds(client: YahooQuoteClient, tickers: list[str]) -> dict[str, Seed]:
    if not tickers:
        return {}
    try:
        quotes = await client.fetch(tickers)           # one batched call, 5s timeout
    except ProviderUnavailableError as e:
        logger.info("Live seeds unavailable (%s); using static seeds", e.cause)
        return {}
    out: dict[str, Seed] = {}
    for t, q in quotes.items():
        if q.price is not None and q.price > 0:
            prev = q.regular_previous_close if q.regular_previous_close else None
            out[t] = Seed(round(q.price, 4), prev)
    return out
```

### 8.3 `GBMSimulator` changes

```python
class GBMSimulator:
    TRADING_SECONDS_PER_YEAR = 252 * 6.5 * 3600
    DEFAULT_DT = 0.5 / TRADING_SECONDS_PER_YEAR

    def __init__(self, dt: float = DEFAULT_DT, event_probability: float = 0.001,
                 rng: np.random.Generator | None = None) -> None:
        self._dt = dt
        self._event_prob = event_probability
        self._rng = rng or np.random.default_rng()
        self._tickers: list[str] = []
        self._prices: dict[str, float] = {}
        self._params: dict[str, dict[str, float]] = {}
        self._cholesky: np.ndarray | None = None

    def add_ticker(self, ticker: str, start_price: float) -> None:
        """Start price comes from the data source's seeding policy."""
        if ticker in self._prices:
            return
        self._tickers.append(ticker)
        self._prices[ticker] = float(start_price)
        self._params[ticker] = TICKER_PARAMS.get(ticker, dict(DEFAULT_PARAMS))
        self._rebuild_cholesky()

    def remove_ticker(self, ticker: str) -> None: ...          # unchanged
    def get_price(self, ticker: str) -> float | None: ...      # unchanged
    def get_tickers(self) -> list[str]: ...                    # unchanged

    def step(self) -> dict[str, float]:
        n = len(self._tickers)
        if n == 0:
            return {}
        z = self._rng.standard_normal(n)
        if self._cholesky is not None:
            z = self._cholesky @ z
        sqrt_dt = math.sqrt(self._dt)
        out: dict[str, float] = {}
        for i, t in enumerate(self._tickers):
            mu, sigma = self._params[t]["mu"], self._params[t]["sigma"]
            p = self._prices[t] * math.exp((mu - 0.5 * sigma**2) * self._dt + sigma * sqrt_dt * z[i])
            if self._rng.random() < self._event_prob:
                p *= 1 + self._rng.uniform(0.02, 0.05) * (1 if self._rng.random() < 0.5 else -1)
            self._prices[t] = p
            out[t] = round(p, 4)          # was round(p, 2): PLAN preserves quote precision
        return out

    def _rebuild_cholesky(self) -> None:
        n = len(self._tickers)
        if n <= 1:
            self._cholesky = None
            return
        corr = np.eye(n)
        for i in range(n):
            for j in range(i + 1, n):
                corr[i, j] = corr[j, i] = self._pairwise_correlation(self._tickers[i], self._tickers[j])
        try:
            self._cholesky = np.linalg.cholesky(corr)
        except np.linalg.LinAlgError:
            logger.error("Correlation matrix not positive-definite; using independent draws")
            self._cholesky = None
```

### 8.4 `SimulatorDataSource`

```python
class SimulatorDataSource(MarketDataSource):
    name = "simulator"

    def __init__(self, cache: PriceCache, *, live_seeds: bool = True,
                 quote_client: YahooQuoteClient | None = None,
                 update_interval: float = 0.5, event_probability: float = 0.001,
                 rng: np.random.Generator | None = None,
                 calendar: MarketCalendar | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._cache = cache
        self._live_seeds = live_seeds
        self._quotes = quote_client
        self._interval = update_interval
        self._rng = rng or np.random.default_rng()
        self._sim = GBMSimulator(event_probability=event_probability, rng=self._rng)
        self._calendar = calendar or AlwaysOpenCalendar()
        self._clock = clock
        self._baseline: dict[str, float] = {}
        self._baseline_date: date | None = None
        self._task: asyncio.Task | None = None

    # ── lifecycle ───────────────────────────────────────────────────────────
    async def start(self, tickers, seeds=None):
        seeds = dict(seeds or {})
        resolved = await self.resolve_seeds([t for t in tickers if t not in seeds])
        for t in tickers:
            s = seeds.get(t)
            self._install(t, s.price, s.previous_close) if s else self._install(t, *resolved[t])
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._task = asyncio.create_task(self._run(), name="simulator-loop")
        logger.info("Simulator started with %d tickers (live seeds: %s)", len(tickers), self._live_seeds)

    async def stop(self):
        await cancel_tasks(self._task)
        self._task = None

    async def add_ticker(self, ticker, seed=None):
        if ticker in self._sim.get_tickers():
            return
        if seed is not None and seed.price is not None:
            self._install(ticker, seed.price, seed.previous_close)
        else:
            price, prev = (await self.resolve_seeds([ticker]))[ticker]
            self._install(ticker, price, prev)

    async def remove_ticker(self, ticker):
        self._sim.remove_ticker(ticker)          # cache untouched: reconciliation untracks
        self._baseline.pop(ticker, None)

    def get_tickers(self):
        return self._sim.get_tickers()

    # ── seeding (live → static → random) ────────────────────────────────────
    async def resolve_seeds(self, tickers: list[str]) -> dict[str, tuple[float, float]]:
        live = (await fetch_live_seeds(self._quotes, tickers)
                if self._live_seeds and self._quotes and tickers else {})
        out = {}
        for t in tickers:
            if t in live:
                out[t] = (live[t].price, live[t].previous_close or live[t].price)
            elif t in SEED_PRICES:
                out[t] = (SEED_PRICES[t], SEED_PRICES[t])
            else:
                p = round(float(self._rng.uniform(50.0, 300.0)), 2)
                out[t] = (p, p)
        return out

    def _install(self, ticker: str, price: float, previous_close: float | None) -> None:
        now = self._clock()
        day = self._calendar.current_trading_date(now)
        self._sim.add_ticker(ticker, price)
        self._baseline[ticker] = previous_close or price
        self._baseline_date = self._baseline_date or day
        self._cache.update(ticker, price, source_timestamp=now, received_at=now,
                           previous_close=self._baseline[ticker], baseline_date=day)

    # ── helpers used by SimulatorLookup ─────────────────────────────────────
    def current_price(self, ticker: str) -> float | None:
        p = self._sim.get_price(ticker)
        return round(p, 4) if p is not None else None

    def baseline(self, ticker: str) -> float | None:
        return self._baseline.get(ticker)

    # ── loop ────────────────────────────────────────────────────────────────
    async def _run(self) -> None:
        while True:
            try:
                now = self._clock()
                day = self._calendar.current_trading_date(now)
                if self._baseline_date is not None and day != self._baseline_date:
                    # 04:00 ET rollover: the simulated "previous close" is the price now.
                    self._baseline = {t: round(p, 4) for t in self._sim.get_tickers()
                                      if (p := self._sim.get_price(t)) is not None}
                self._baseline_date = day
                for t, p in self._sim.step().items():
                    self._cache.update(t, p, source_timestamp=now, received_at=now,
                                       previous_close=self._baseline.get(t), baseline_date=day)
                self._cache.mark_activity(now)
            except Exception:
                logger.exception("Simulator step failed")       # the loop never dies
            await asyncio.sleep(self._interval)
```

### 8.5 `SimulatorLookup`

```python
class SimulatorLookup(SymbolLookup):
    """Accepts any canonical symbol. Never unknown, never 503."""

    def __init__(self, source: SimulatorDataSource, cache: PriceCache,
                 clock: Callable[[], float] = time.time) -> None:
        self._source, self._cache, self._clock = source, cache, clock

    async def lookup(self, symbols):
        gen = self._cache.coverage_generation
        untracked = [s for s in symbols if self._source.current_price(s) is None]
        seeds = await self._source.resolve_seeds(untracked)
        now = self._clock()
        day = AlwaysOpenCalendar().current_trading_date(now)
        found = {}
        for s in symbols:
            cur = self._source.current_price(s)
            price, prev = (cur, self._source.baseline(s)) if cur is not None else seeds[s]
            found[s] = LookupResult(
                symbol=s, instrument_type="EQUITY", exchange=None, price=price,
                source="simulator", source_timestamp=now, previous_close=prev,
                previous_close_for_trading_date=day, fetched_at=now, generation=gen,
                session_evidence=None)
        return LookupBatch(found=found)
```

Passing that `LookupResult` to `add_ticker(seed=...)` makes the provisional price the ticker's actual starting price, so a buy of an untracked ticker fills at exactly the price that then appears in the stream.

---

## 9. Yahoo provider

### 9.1 Wire facts (verified in yfinance 1.8.0 source)

| Fact | Detail | Consequence |
|---|---|---|
| URL | `wss://streamer.finance.yahoo.com/?version=2` | constant `YAHOO_WS_URL` |
| Subscribe | send JSON `{"subscribe": ["AAPL", "BRK-B", ...]}`; unsubscribe `{"unsubscribe": [...]}` | the heartbeat re-sends the **full** desired set every 15s |
| Inbound frame | JSON text `{"type": "pricing", "message": "<base64 protobuf>"}` | count **every** inbound frame as activity, decode only those with `message` |
| Payload | `yfinance.pricing_pb2.PricingData` (proto3) | proto3: a field equal to its default (`0`, `""`) is **omitted** and reads as 0, so 0 means "unknown" |
| `price`, `previous_close`, `change_percent` | proto `float` (**32-bit**) | 190.52 decodes as 190.52000427…; round using `price_hint` (§9.2) |
| `time` | `sint64`, epoch **milliseconds** | `MessageToDict` turns int64 into **strings**, so parse str or int |
| `market_hours` | `int32` enum: 0 pre, 1 regular, 2 post, 3 extended | 0 is the default, so **pre-market is indistinguishable from absent** → use the clock |
| `price_hint` | `sint64`, decimal places (2 for most stocks, 4 for sub-$1) | rounding precision |
| `AsyncWebSocket.listen()` | on error calls `_connect()`, which is a no-op while `_ws` is set (keeps the dead socket); `async for` on a closed socket ends at once and `while True` spins; `_periodic_subscribe` `break`s on the first error | we don't use it; we own the loop with `websockets` |

### 9.2 `yahoo_stream.py`: frame decoding (pure)

```python
"""Decode Yahoo streamer frames. Pure functions, unit-testable without a socket."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

from yfinance.pricing_pb2 import PricingData

from .models import Session
from .symbols import from_yahoo

_MARKET_HOURS: dict[int, Session] = {1: "regular", 2: "post"}   # 0 (pre) == absent; 3 → clock


@dataclass(frozen=True, slots=True)
class StreamTick:
    ticker: str                         # canonical
    price: float
    source_timestamp: float             # Unix seconds
    session: Session | None             # None → derive from the clock
    previous_close: float | None        # None when absent or 0


def _num(v) -> float:
    try:
        return float(v) if v not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _round_price(p: float, hint: int) -> float:
    digits = hint if 2 <= hint <= 6 else (4 if p < 1 else 2)
    return round(p, digits)


def tick_from_fields(*, id: str, price, time, market_hours=0, previous_close=0,
                     price_hint=0) -> StreamTick | None:
    """Shared by the protobuf path and dict-shaped test fixtures (string int64s accepted)."""
    p, t_ms = _num(price), _num(time)
    if not id or p <= 0 or t_ms <= 0:
        return None                                  # missing price/time = unusable frame
    hint = int(_num(price_hint))
    ts = t_ms / 1000.0 if t_ms > 1e11 else t_ms     # defensive: seconds if ever sent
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
    return tick_from_fields(id=pd.id, price=pd.price, time=pd.time,
                            market_hours=pd.market_hours, previous_close=pd.previous_close,
                            price_hint=pd.price_hint)


def encode_frame(**fields) -> str:
    """Test helper: build a frame exactly as Yahoo sends it."""
    pd = PricingData(**fields)
    return json.dumps({"type": "pricing",
                       "message": base64.b64encode(pd.SerializeToString()).decode()})
```

### 9.3 `yahoo_quotes.py`: batched REST quotes

One function serves **validation** (lookup), **seeding**, **coverage recovery**, **baseline refresh** and **simulator live seeds**.

#### 9.3.1 Endpoint

`GET https://query1.finance.yahoo.com/v7/finance/quote?symbols=AAPL,BRK-B,SPY&formatted=false`, sent through `yfinance.data.YfData` (a singleton that handles Yahoo's cookie/crumb and the browser-impersonating session). Response:

```json
{"quoteResponse": {"result": [
  {"symbol": "AAPL", "quoteType": "EQUITY", "market": "us_market", "exchange": "NMS",
   "priceHint": 2, "marketState": "POST",
   "regularMarketPrice": 190.52, "regularMarketTime": 1764018000,
   "regularMarketPreviousClose": 189.10,
   "preMarketPrice": 189.75, "preMarketTime": 1764001800,
   "postMarketPrice": 190.80, "postMarketTime": 1764025200}
 ], "error": null}}
```

Times are epoch **seconds**. Unknown symbols are simply **absent** from `result` (or present without `quoteType`).

#### 9.3.2 Code

```python
"""Yahoo REST quotes via yfinance's session (v7 quote, batched)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from . import market_hours as mh
from .errors import ProviderUnavailableError
from .symbols import from_yahoo, to_yahoo

logger = logging.getLogger(__name__)

QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
SUPPORTED_TYPES = frozenset({"EQUITY", "ETF"})
REST_TIMEOUT = 5.0


@dataclass(frozen=True, slots=True)
class YahooRestQuote:
    ticker: str                          # canonical
    quote_type: str | None
    market: str | None
    exchange: str | None
    price: float | None                  # latest of pre / regular / post
    price_time: float | None             # Unix seconds of that price
    regular_price: float | None
    regular_time: float | None
    regular_previous_close: float | None

    @property
    def supported(self) -> bool:
        return self.quote_type in SUPPORTED_TYPES and self.market == "us_market"

    def baseline_for(self, expected: date) -> tuple[float | None, date | None]:
        """Previous close that applies to `expected` (PLAN: dated baselines).

        regular session dated `expected`        → regularMarketPreviousClose
        regular session = the day before        → that session's close (regularMarketPrice);
                                                  this is the pre-market case 04:00–09:30
        anything older                          → unknown (stays pending, retried)
        """
        rdate = mh.session_for_timestamp(self.regular_time)
        if rdate == expected and self.regular_previous_close:
            return self.regular_previous_close, expected
        if rdate is not None and rdate == mh.previous_trading_day(expected) and self.regular_price:
            return self.regular_price, expected
        return None, None

    @property
    def session_evidence(self) -> date | None:
        return mh.session_for_timestamp(self.price_time)


def _f(v) -> float | None:
    try:
        x = float(v)
        return x if x > 0 else None
    except (TypeError, ValueError):
        return None


def parse_quote(row: dict) -> YahooRestQuote:
    hint = int(row.get("priceHint") or 2)
    legs = [(_f(row.get(f"{k}Price")), _f(row.get(f"{k}Time")))
            for k in ("preMarket", "regularMarket", "postMarket")]
    legs = [(p, t) for p, t in legs if p and t]
    price, ptime = max(legs, key=lambda pt: pt[1]) if legs else (None, None)
    rnd = lambda x: round(x, max(2, min(hint, 6))) if x is not None else None  # noqa: E731
    return YahooRestQuote(
        ticker=from_yahoo(row["symbol"]),
        quote_type=row.get("quoteType"), market=row.get("market"),
        exchange=row.get("fullExchangeName") or row.get("exchange"),
        price=rnd(price), price_time=ptime,
        regular_price=rnd(_f(row.get("regularMarketPrice"))),
        regular_time=_f(row.get("regularMarketTime")),
        regular_previous_close=rnd(_f(row.get("regularMarketPreviousClose"))),
    )


class YahooQuoteClient:
    def __init__(self, fetch_json: Callable[[str, dict, float], dict] | None = None,
                 timeout: float = REST_TIMEOUT) -> None:
        self._fetch_json = fetch_json or _yf_fetch_json
        self._timeout = timeout

    async def fetch(self, tickers: Sequence[str]) -> dict[str, YahooRestQuote]:
        """Canonical tickers → quotes for the symbols Yahoo returned.
        Raises ProviderUnavailableError if the call itself fails."""
        if not tickers:
            return {}
        params = {"symbols": ",".join(to_yahoo(t) for t in tickers),
                  "formatted": "false", "lang": "en-US", "region": "US"}
        try:
            js = await asyncio.wait_for(
                asyncio.to_thread(self._fetch_json, QUOTE_URL, params, self._timeout),
                timeout=self._timeout)
        except Exception as e:                       # timeout, network, HTTP 4xx/5xx, rate limit
            raise ProviderUnavailableError(type(e).__name__) from e
        rows = ((js or {}).get("quoteResponse") or {}).get("result")
        if rows is None:
            raise ProviderUnavailableError("malformed quote response")
        wanted = set(tickers)
        out = {}
        for row in rows:
            if isinstance(row, dict) and row.get("symbol"):
                q = parse_quote(row)
                if q.ticker in wanted:
                    out[q.ticker] = q
        return out


def _yf_fetch_json(url: str, params: dict, timeout: float) -> dict:
    """Runs in a worker thread. yfinance handles cookies/crumb and impersonation."""
    from yfinance.data import YfData
    return YfData().get_raw_json(url, params=params, timeout=timeout)
```

#### 9.3.3 Classification

| Outcome | Meaning |
|---|---|
| `fetch` raises `ProviderUnavailableError` | lookup → **503**; refresh → retried next minute |
| symbol absent, or present with `quoteType` missing | **unknown** (404) |
| present, `supported == False` (e.g. `BTC-USD` is `CRYPTOCURRENCY`, `^GSPC` is `INDEX`, non-US `market`) | **unknown** (404) |
| supported, `price is None` | supported without an eligible price (trade → 409) |

#### 9.3.4 Fallback if v7 changes

`YfData` is yfinance-internal. If the v7 endpoint or `YfData` breaks, swap `fetch_json` for a path built from public APIs, keeping the same `YahooRestQuote` output:
- validation: `yf.Ticker(t).info` (`quoteType`, `market`, `exchange`), only for **new** symbols;
- price, time and previous close: `yf.download(tickers, period="5d", interval="1d", prepost=True, progress=False, threads=False, group_by="ticker")`, which is the PLAN's suggested call.

### 9.4 `yahoo_client.py`: `YahooDataSource`

#### 9.4.1 State

| Field | Meaning |
|---|---|
| `_desired: dict[str, None]` | desired set (ordered); what every (re)connect subscribes |
| `_ws` | the current socket or `None` |
| `_conn_task`, `_watchdog_task`, `_hb_task` | background tasks |
| `_refreshing: set[str]` | symbols with a REST refresh in flight (avoid duplicates) |
| `_last_expected: date` | trading date seen by the watchdog (rollover detection) |

#### 9.4.2 Code

```python
"""Yahoo real-data provider: one shared WebSocket + batched REST."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Callable, Mapping, Sequence

from websockets.asyncio.client import connect as ws_connect

from . import market_hours as mh
from .cache import PriceCache
from .errors import ProviderUnavailableError
from .interface import MarketDataSource, SymbolLookup, cancel_tasks, install_lookup
from .models import LookupBatch, LookupResult, PriceStatus, ProviderStatus, UpdateResult
from .symbols import to_yahoo
from .yahoo_quotes import YahooQuoteClient, YahooRestQuote
from .yahoo_stream import decode_frame

logger = logging.getLogger(__name__)

YAHOO_WS_URL = "wss://streamer.finance.yahoo.com/?version=2"
HEARTBEAT_EVERY = 15.0
WATCHDOG_EVERY = 1.0
REPAIR_EVERY = 60.0
SUSPEND_GAP = 30.0          # wall-clock jump that counts as a coverage gap
STABLE_AFTER = 30.0         # connection must live this long before backoff resets


class YahooDataSource(MarketDataSource):
    name = "yahoo"

    def __init__(self, cache: PriceCache, quotes: YahooQuoteClient, *,
                 connect: Callable = ws_connect, url: str = YAHOO_WS_URL,
                 backoff_initial: float = 1.0, backoff_max: float = 60.0,
                 clock: Callable[[], float] = time.time,
                 jitter: Callable[[], float] = lambda: random.uniform(0.8, 1.2)) -> None:
        self._cache, self._quotes = cache, quotes
        self._connect, self._url = connect, url
        self._backoff_initial, self._backoff_max = backoff_initial, backoff_max
        self._clock, self._jitter = clock, jitter
        self._desired: dict[str, None] = {}
        self._ws = None
        self._conn_task = self._watchdog_task = self._hb_task = None
        self._refreshing: set[str] = set()
        self._bg: set[asyncio.Task] = set()
        self._last_expected = None
        self._stopping = False

    # ── lifecycle ───────────────────────────────────────────────────────────
    async def start(self, tickers, seeds=None):
        self._desired = dict.fromkeys(tickers)
        seeds = seeds or {}
        for t, s in seeds.items():
            self._install_lookup(s)
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)
        self._last_expected = mh.current_trading_date(self._clock())
        self._conn_task = asyncio.create_task(self._connection_loop(), name="yahoo-connection")
        self._watchdog_task = asyncio.create_task(self._watchdog(), name="yahoo-watchdog")
        self._spawn_refresh([t for t in tickers if t not in seeds], reason="startup")

    async def stop(self):
        self._stopping = True
        await cancel_tasks(self._conn_task, self._watchdog_task, self._hb_task, *self._bg)
        if self._ws is not None:
            await _quiet_close(self._ws)
        self._ws = None
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)

    async def add_ticker(self, ticker, seed=None):
        if ticker in self._desired:
            return
        self._desired[ticker] = None
        installed = seed is not None and self._install_lookup(seed) is not UpdateResult.REJECTED
        await self._send({"subscribe": [to_yahoo(t) for t in self._desired]})
        if not installed or self._cache.view(ticker).status is not PriceStatus.LIVE:
            self._spawn_refresh([ticker], reason="add")

    async def remove_ticker(self, ticker):
        if self._desired.pop(ticker, ...) is ...:
            return
        await self._send({"unsubscribe": [to_yahoo(ticker)]})

    def get_tickers(self):
        return list(self._desired)

    # ── connection loop (owns reconnects) ───────────────────────────────────
    async def _connection_loop(self) -> None:
        backoff = self._backoff_initial
        while not self._stopping:
            opened_at = None
            try:
                async with self._connect(self._url, open_timeout=10,
                                         ping_interval=20, ping_timeout=20) as ws:
                    self._ws, opened_at = ws, self._clock()
                    await ws.send(json.dumps({"subscribe": [to_yahoo(t) for t in self._desired]}))
                    self._on_connected()
                    self._hb_task = asyncio.create_task(self._heartbeat(ws), name="yahoo-heartbeat")
                    async for raw in ws:                       # ends on a clean server close
                        self._on_frame(raw)
                logger.warning("Yahoo closed the stream")      # clean close == disconnect
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("Yahoo stream error: %s", e)
            finally:
                await cancel_tasks(self._hb_task)
                self._hb_task, self._ws = None, None
            if self._stopping:
                break
            self._on_disconnected()
            if opened_at is not None and self._clock() - opened_at >= STABLE_AFTER:
                backoff = self._backoff_initial               # only after a stable connection
            delay = min(backoff, self._backoff_max) * self._jitter()
            logger.info("Reconnecting to Yahoo in %.1fs", delay)
            await asyncio.sleep(delay)
            backoff = min(backoff * 2, self._backoff_max)

    async def _heartbeat(self, ws) -> None:
        """Re-send the full desired set every 15s. A failed send closes the socket,
        which ends `async for` and triggers a normal reconnect."""
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_EVERY)
                await ws.send(json.dumps({"subscribe": [to_yahoo(t) for t in self._desired]}))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Yahoo heartbeat failed (%s); forcing reconnect", e)
            await _quiet_close(ws)

    async def _send(self, msg: dict) -> None:
        """Best effort. While down, the desired set is resubscribed on reconnect."""
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(json.dumps(msg))
        except Exception as e:
            logger.info("Yahoo send failed (%s); will resubscribe on reconnect", e)

    def _on_connected(self) -> None:
        # A gap was already opened by _on_disconnected (or this is the first connect,
        # where nothing is verified yet). Verify everything again in this generation.
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._cache.mark_activity(self._clock())
        self._spawn_refresh(list(self._desired), reason="connect")

    def _on_disconnected(self) -> None:
        self._cache.begin_coverage_gap("disconnect")
        self._cache.set_provider_status(ProviderStatus.RECONNECTING)

    # ── frames ──────────────────────────────────────────────────────────────
    def _on_frame(self, raw) -> None:
        now = self._clock()
        if self._cache.mark_activity(now):                     # leaving degraded
            self._spawn_refresh(list(self._desired), reason="degraded-recovery")
        tick = decode_frame(raw)
        if tick is None or tick.ticker not in self._desired:
            return
        baseline_pc = baseline_date = None
        session = tick.session or self._cache.market_state(now).session
        if tick.previous_close and session in ("regular", "post"):
            # Pre-market frames may still carry the older close; trust regular/post only.
            baseline_pc = tick.previous_close
            baseline_date = mh.session_for_timestamp(tick.source_timestamp)
        self._cache.update(tick.ticker, tick.price, source_timestamp=tick.source_timestamp,
                           received_at=now, previous_close=baseline_pc,
                           baseline_date=baseline_date,
                           session_evidence=mh.session_for_timestamp(tick.source_timestamp))

    # ── REST refresh (coverage recovery, baselines, seeding) ────────────────
    def _spawn_refresh(self, tickers: Sequence[str], *, reason: str) -> None:
        todo = [t for t in tickers if t in self._desired and t not in self._refreshing]
        if not todo:
            return
        self._refreshing.update(todo)
        task = asyncio.create_task(self._refresh(todo, reason), name=f"yahoo-refresh-{reason}")
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _refresh(self, tickers: list[str], reason: str) -> None:
        gen = self._cache.coverage_generation                  # captured BEFORE the call
        try:
            quotes = await self._quotes.fetch(tickers)
        except ProviderUnavailableError as e:
            logger.info("Yahoo refresh (%s) failed: %s; minute repair will retry", reason, e.cause)
            return
        finally:
            self._refreshing.difference_update(tickers)
        now = self._clock()
        expected = mh.current_trading_date(now)
        for t, q in quotes.items():
            if q.supported:
                self._apply_rest(q, gen, now, expected)

    def _apply_rest(self, q: YahooRestQuote, gen: int, now: float, expected) -> UpdateResult:
        pc, pdate = q.baseline_for(expected)
        if q.price is None:
            self._cache.set_baseline(q.ticker, pc, pdate)
            return UpdateResult.REJECTED
        return self._cache.update(q.ticker, q.price, source_timestamp=q.price_time,
                                  received_at=now, generation=gen, previous_close=pc,
                                  baseline_date=pdate, session_evidence=q.session_evidence)

    def _install_lookup(self, s: LookupResult) -> UpdateResult:
        return install_lookup(self._cache, s)          # shared helper, §7

    # ── watchdog: degraded, suspension, rollover, minute repair ─────────────
    async def _watchdog(self) -> None:
        last_tick = self._clock()
        next_repair = last_tick + REPAIR_EVERY
        while True:
            await asyncio.sleep(WATCHDOG_EVERY)
            try:
                now = self._clock()
                if now - last_tick > SUSPEND_GAP:
                    self._on_suspend(now - last_tick)
                    next_repair = now                          # repair immediately
                last_tick = now
                self._cache.check_degraded(now)                # flips flag + bumps generation once
                expected = mh.current_trading_date(now)
                if expected != self._last_expected:            # 04:00 ET rollover (or catch-up)
                    logger.info("Trading date %s → %s: refreshing baselines",
                                self._last_expected, expected)
                    self._last_expected = expected
                    next_repair = now
                if now >= next_repair:
                    next_repair = now + REPAIR_EVERY
                    self._repair(now)
            except Exception:
                logger.exception("Yahoo watchdog error")

    def _on_suspend(self, gap: float) -> None:
        logger.warning("Clock jumped %.0fs (suspend?): treating as a coverage gap", gap)
        self._cache.begin_coverage_gap("suspend")
        if self._ws is not None:                               # the socket is probably dead
            task = asyncio.create_task(_quiet_close(self._ws))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)

    def _repair(self, now: float) -> None:
        """One batched refresh for every symbol that isn't fully healthy:
        pending, stale/unverified, or a baseline not dated for today."""
        views = self._cache.views(now)
        need = [t for t, v in views.items()
                if t in self._desired
                and (v.status is not PriceStatus.LIVE or v.baseline_status.value == "pending")]
        if need:
            self._spawn_refresh(need, reason="repair")


async def _quiet_close(ws) -> None:
    try:
        await ws.close()
    except Exception:
        pass
```

#### 9.4.3 How PLAN's Yahoo requirements map to the code

| PLAN requirement | Where |
|---|---|
| One shared connection; desired set; best-effort subscribe/unsubscribe | `_desired`, `add_ticker`, `remove_ticker`, `_send` |
| Provider-owned loop, new client per reconnect, own 15s heartbeat | `_connection_loop` (`async with self._connect(...)` each time), `_heartbeat` |
| Clean server close = disconnect | the `async for` ends, then `_on_disconnected()` |
| Backoff 1s doubling to 60s, jitter; resubscribe the **current** desired set | `_connection_loop`; the first `ws.send` after connecting reads `self._desired` |
| `time` in ms; missing fields unknown; `market_hours` absent → clock | `tick_from_fields`, `_on_frame` |
| Keep REST `previous_close` when the frame lacks it or sends 0 | `previous_close=None` for 0/absent; the cache keeps the old value |
| REST seeding/validation in a thread, 5s timeout, `quoteType` check | `YahooQuoteClient.fetch`, `YahooRestQuote.supported` |
| Daily 04:00 re-seed; catch-up at startup/resume/reconnect; once-a-minute clock check; retries after 09:30 | trading-date change in `_watchdog`; `_repair` every 60s; `startup` and `connect` refreshes |
| Pending baseline publishes `null` / `pending`; old value kept internally | `daily_change()` plus the date check; `_merge_baseline` keeps old values |
| Delayed REST never overwrites a newer stream price or baseline | `update()` → `CONFIRMED`; `_merge_baseline` date rule; obsolete generation → `REJECTED` |
| Coverage generations; recovery on reconnect and on leaving degraded | `_on_disconnected` / `check_degraded` bump it; `_on_connected` and `mark_activity()==True` refresh |
| `degraded` thresholds 60s regular / 10min pre-post on **received** frames only | `check_degraded` (`DEGRADED_THRESHOLD`); `mark_activity` only in `_on_frame` and on connect |
| Dot/hyphen mapping | `to_yahoo` / `from_yahoo` |

#### 9.4.4 Timelines

**A. Overnight start (Tue 22:00 ET, closed).** `start()` → REST refresh in generation 1: each quote gets `price = postMarketPrice` (latest), `price_time` 19:58 Tue, `session_evidence = Tue`, baseline `regularMarketPreviousClose` dated Tue. Status: closed, generation matches, `session_evidence (Tue) ≥ last session (Tue)` → **live**. The WebSocket connects (quiet overnight); `_on_connected` refreshes again (confirms).

**B. Disconnect mid-session (Wed 10:15).** Socket error → `_on_disconnected`: generation 1→2, status `reconnecting`. SSE heartbeat shows every quote `stale`; trades return 409. 10:15:02 reconnect → subscribe the desired set, `connected`, REST refresh tagged generation 2 → quotes `APPLIED`/`CONFIRMED` in gen 2 → **live**. A quiet ticker that REST didn't return stays stale until the minute repair or its next frame.

**C. Degraded (Wed 11:00, regular).** No frames for 61s → watchdog `check_degraded` → flag, generation 2→3, status `degraded` (yellow dot), quotes stale. 11:01:30 a frame arrives → `mark_activity()` returns True → refresh everything in gen 3; the frame's own ticker is verified at once.

**D. Missed 04:00 (laptop asleep Wed 21:00 → Thu 07:00).** First watchdog tick after wake sees a 10h jump → coverage gap, socket closed → reconnect. The trading date changed Wed→Thu → immediate repair → REST: `regular_time` is Wed, so `baseline_for(Thu)` returns Wed's close dated Thu → `ready`. If REST fails, daily change stays `null`/`pending` and the repair retries each minute, including after 09:30.

**E. Missed close (asleep Wed 15:00 → 21:00).** The jump bumps the generation, so a quote verified at 14:59 is no longer "continuous" → **stale** until the repair's REST result gives `session_evidence = Wed`.

### 9.5 `YahooLookup`

```python
class YahooLookup(SymbolLookup):
    def __init__(self, quotes: YahooQuoteClient, cache: PriceCache,
                 clock: Callable[[], float] = time.time) -> None:
        self._quotes, self._cache, self._clock = quotes, cache, clock

    async def lookup(self, symbols):
        gen = self._cache.coverage_generation          # BEFORE the call
        quotes = await self._quotes.fetch(symbols)      # may raise ProviderUnavailableError → 503
        now = self._clock()
        expected = mh.current_trading_date(now)
        found, unknown = {}, set()
        for s in symbols:
            q = quotes.get(s)
            if q is None or not q.supported:
                unknown.add(s)
                continue
            pc, pdate = q.baseline_for(expected)
            found[s] = LookupResult(
                symbol=s, instrument_type=q.quote_type, exchange=q.exchange,
                price=q.price, source="yahoo", source_timestamp=q.price_time,
                previous_close=pc, previous_close_for_trading_date=pdate,
                fetched_at=now, generation=gen, session_evidence=q.session_evidence)
        return LookupBatch(found=found, unknown=frozenset(unknown))
```

The provisional quote's eligibility comes from `cache.evaluate(result.as_quote())`: while open it needs `connected` and an unchanged generation; while closed it needs `session_evidence ≥` the last session. That is exactly the rule for cached quotes.

---

## 10. Massive provider (minimal adaptation)

Massive stays a REST poller with no new features. The changes are the shared contract (`MASSIVE_API.md` §3, §4.1, §7, and `MARKET_INTERFACE.md` §8.3).

### 10.1 Snapshot parsing (fixes the `last_trade.timestamp` bug)

```python
def to_unix_seconds(ts: int | float | None) -> float | None:
    """Massive epoch → seconds; detects ns / µs / ms / s by magnitude."""
    if not ts:
        return None
    ts = float(ts)
    if ts > 1e17:
        return ts / 1e9
    if ts > 1e14:
        return ts / 1e6
    if ts > 1e11:
        return ts / 1e3
    return ts


@dataclass(frozen=True, slots=True)
class MassiveQuote:
    ticker: str
    price: float
    source_timestamp: float | None
    previous_close: float | None
    day_populated: bool                  # False right after the ~03:30 ET reset


def quote_from_snapshot(s) -> MassiveQuote | None:
    """Best price across plans: lastTrade (Developer+) → minute bar (Starter) → day bar."""
    price = ts = None
    if s.last_trade and s.last_trade.price:
        price, ts = s.last_trade.price, to_unix_seconds(s.last_trade.sip_timestamp)   # ns
    elif s.min and s.min.close:
        price, ts = s.min.close, to_unix_seconds(s.min.timestamp)                     # ms
    elif s.day and s.day.close:
        price, ts = s.day.close, to_unix_seconds(s.updated)                           # ns
    if not price or price <= 0:
        return None
    prev = s.prev_day.close if s.prev_day and s.prev_day.close else None
    return MassiveQuote(s.ticker, float(price), ts, prev,
                        day_populated=bool(s.day and s.day.close))
```

### 10.2 `MassiveDataSource`

```python
class MassiveDataSource(MarketDataSource):
    name = "massive"

    def __init__(self, api_key: str, cache: PriceCache, *, poll_interval: float = 15.0,
                 client: RESTClient | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._client = client or RESTClient(api_key=api_key, connect_timeout=5,
                                            read_timeout=5, retries=1)
        self._cache, self._interval, self._clock = cache, poll_interval, clock
        self._tickers: dict[str, None] = {}
        self._task: asyncio.Task | None = None
        self._failing = False

    async def start(self, tickers, seeds=None):
        self._tickers = dict.fromkeys(tickers)
        for s in (seeds or {}).values():
            install_lookup(self._cache, s)               # shared helper, §7
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)
        self._task = asyncio.create_task(self._loop(), name="massive-poller")   # first poll now

    async def stop(self):
        await cancel_tasks(self._task)
        self._task = None

    async def add_ticker(self, ticker, seed=None):
        self._tickers.setdefault(ticker, None)
        if seed is not None:
            install_lookup(self._cache, seed)            # otherwise it appears on the next poll

    async def remove_ticker(self, ticker):
        self._tickers.pop(ticker, None)                  # no cache.remove() any more

    def get_tickers(self):
        return list(self._tickers)

    async def _loop(self):
        while True:
            await self.poll_once()
            await asyncio.sleep(self._interval)

    async def poll_once(self) -> None:
        tickers = list(self._tickers)
        if not tickers:
            return
        gen = self._cache.coverage_generation             # BEFORE the call
        try:
            snaps = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_snapshot_all, "stocks", tickers=tickers),
                timeout=6.0)
        except Exception as e:
            self._on_failure(e)
            return
        now = self._clock()
        if self._failing:                                 # first success after a failure streak
            self._failing = False
            gen = self._cache.coverage_generation         # gap already opened; verify in the new one
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._cache.mark_activity(now)
        for s in snaps or []:
            q = quote_from_snapshot(s)
            if q is None or q.ticker not in self._tickers:
                continue                                  # absent / empty: leave as is
            session = mh.session_for_timestamp(q.source_timestamp)
            bdate = session if q.day_populated else None  # prevDay applies to the day bar's session
            self._cache.update(q.ticker, q.price, source_timestamp=q.source_timestamp,
                               received_at=now, generation=gen,
                               previous_close=q.previous_close, baseline_date=bdate,
                               session_evidence=session)

    def _on_failure(self, e: Exception) -> None:
        auth = _http_status(e) in (401, 403)
        if not self._failing:
            self._failing = True
            self._cache.begin_coverage_gap("massive poll failed")
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED if auth
                                        else ProviderStatus.RECONNECTING)
        if auth:
            logger.error("Massive rejected the request (%s). The Basic plan has no snapshot "
                         "access; the massive provider needs a paid plan.", e)
        else:
            logger.warning("Massive poll failed: %s (retrying in %.0fs)", e, self._interval)


def _http_status(e: Exception) -> int | None:
    """BadResponse carries the status in its message; parse defensively."""
    m = re.search(r"\b(4\d\d|5\d\d)\b", str(e))
    return int(m.group(1)) if m else None
```

Massive doesn't use `check_degraded`: a poller has no stream silence. Starter/Developer data are 15 minutes delayed. Quotes are `live` (coverage is healthy), with `age_seconds ≈ 900` shown honestly.

### 10.3 `MassiveLookup`

```python
class MassiveLookup(SymbolLookup):
    SUPPORTED = frozenset({"CS", "ETF", "ADRC"})

    def __init__(self, client: RESTClient, cache: PriceCache,
                 clock: Callable[[], float] = time.time) -> None:
        self._client, self._cache, self._clock = client, cache, clock

    async def lookup(self, symbols):
        gen = self._cache.coverage_generation
        details = await asyncio.gather(*(self._details(s) for s in symbols))  # each 5s
        supported = [s for s, d in zip(symbols, details) if d is not None]
        unknown = frozenset(s for s, d in zip(symbols, details) if d is None)
        quotes = await self._snapshots(supported)
        now = self._clock()
        found = {}
        for s, d in zip(symbols, details):
            if d is None:
                continue
            q = quotes.get(s)
            session = mh.session_for_timestamp(q.source_timestamp) if q else None
            found[s] = LookupResult(
                symbol=s, instrument_type="ETF" if d.type == "ETF" else "EQUITY",
                exchange=d.primary_exchange, price=q.price if q else None, source="massive",
                source_timestamp=q.source_timestamp if q else None,
                previous_close=q.previous_close if q else None,
                previous_close_for_trading_date=session if q and q.day_populated else None,
                fetched_at=now, generation=gen, session_evidence=session)
        return LookupBatch(found=found, unknown=unknown)

    async def _details(self, s: str):
        """Supported details, None if confirmed unsupported; raises 503 on transport failure."""
        try:
            d = await asyncio.wait_for(asyncio.to_thread(self._client.get_ticker_details, s), 5)
        except Exception as e:
            if _http_status(e) == 404:
                return None
            raise ProviderUnavailableError(type(e).__name__) from e
        ok = (d.market == "stocks" and d.locale == "us" and d.active and d.type in self.SUPPORTED)
        return d if ok else None

    async def _snapshots(self, symbols: list[str]) -> dict[str, MassiveQuote]:
        if not symbols:
            return {}
        try:
            snaps = await asyncio.wait_for(asyncio.to_thread(
                self._client.get_snapshot_all, "stocks", tickers=symbols), 5)
        except Exception as e:
            if _http_status(e) in (401, 403):
                return {}            # plan lacks snapshots: supported, no price → trade 409
            raise ProviderUnavailableError(type(e).__name__) from e
        return {q.ticker: q for s in snaps if (q := quote_from_snapshot(s))}
```

---

## 11. Factory

```python
"""Provider selection (PLAN §5). No fallback between providers."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass

from .cache import PriceCache
from .errors import MarketConfigError
from .interface import MarketDataSource, SymbolLookup
from .market_hours import AlwaysOpenCalendar, MarketCalendar, NyseCalendar
from .yahoo_quotes import YahooQuoteClient

logger = logging.getLogger(__name__)

_FALSE = {"false", "0", "no", "off"}


@dataclass
class MarketData:
    cache: PriceCache
    source: MarketDataSource
    lookup: SymbolLookup
    calendar: MarketCalendar


def create_market_data(env: Mapping[str, str] = os.environ) -> MarketData:
    provider = (env.get("MARKET_DATA_PROVIDER") or "simulator").strip().lower()

    if provider == "simulator":
        from .simulator import SimulatorDataSource, SimulatorLookup
        live = (env.get("SIMULATOR_LIVE_SEEDS") or "true").strip().lower() not in _FALSE
        cal = AlwaysOpenCalendar()
        cache = PriceCache("simulator", cal)
        source = SimulatorDataSource(cache, live_seeds=live,
                                     quote_client=YahooQuoteClient() if live else None)
        logger.info("Market data provider: simulator (live seeds: %s)", live)
        return MarketData(cache, source, SimulatorLookup(source, cache), cal)

    if provider == "yahoo":
        from .yahoo_client import YahooDataSource, YahooLookup
        cal, quotes = NyseCalendar(), YahooQuoteClient()
        cache = PriceCache("yahoo", cal)
        logger.info("Market data provider: yahoo")
        return MarketData(cache, YahooDataSource(cache, quotes), YahooLookup(quotes, cache), cal)

    if provider == "massive":
        key = (env.get("MASSIVE_API_KEY") or "").strip()
        if not key:
            raise MarketConfigError("MASSIVE_API_KEY is required for the massive provider")
        from massive import RESTClient
        from .massive_client import MassiveDataSource, MassiveLookup
        cal = NyseCalendar()
        client = RESTClient(api_key=key, connect_timeout=5, read_timeout=5, retries=1)
        cache = PriceCache("massive", cal)
        logger.info("Market data provider: massive")
        return MarketData(cache, MassiveDataSource(key, cache, client=client),
                          MassiveLookup(client, cache), cal)

    raise MarketConfigError(
        f"Unknown MARKET_DATA_PROVIDER {provider!r} (expected simulator, yahoo or massive)")
```

| Environment | Result |
|---|---|
| nothing set | simulator |
| `MASSIVE_API_KEY=abc` only | **simulator** (a key never selects Massive) |
| `MARKET_DATA_PROVIDER=Yahoo ` | yahoo (trimmed, case-insensitive) |
| `MARKET_DATA_PROVIDER=massive`, no key | `MarketConfigError("MASSIVE_API_KEY is required for the massive provider")` |
| `MARKET_DATA_PROVIDER=polygon` | `MarketConfigError("Unknown MARKET_DATA_PROVIDER 'polygon' …")` |

---

## 12. SSE endpoint (`stream.py`)

```python
"""GET /api/stream/prices: full snapshots, 500ms change check, 5s heartbeat."""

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

TICK = 0.5
HEARTBEAT = 5.0


def create_stream_router(cache: PriceCache) -> APIRouter:
    router = APIRouter(prefix="/api/stream", tags=["streaming"])   # per call: no shared router

    @router.get("/prices")
    async def stream_prices(request: Request) -> StreamingResponse:
        return StreamingResponse(
            sse_events(cache, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive",
                     "X-Accel-Buffering": "no"})

    return router


async def sse_events(cache: PriceCache, is_disconnected: Callable, *,
                     tick: float = TICK, heartbeat: float = HEARTBEAT,
                     clock: Callable[[], float] = time.time) -> AsyncGenerator[str, None]:
    yield "retry: 1000\n\n"
    last_key, last_sent = None, float("-inf")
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
        pass
```

- The first frame is `retry: 1000`.
- An event goes out when prices, membership, provider status or market state change (checked every 500ms), and **at least every 5s** regardless. The heartbeat keeps `age_seconds`, `stale`, `degraded` and the session current.
- Every tracked ticker is present in every event, including pending ones. `"prices": {}` is sent when nothing is tracked.
- `allow_nan=False` turns any NaN leak into a loud error rather than invalid JSON for `EventSource`.

Example event (Yahoo, during the regular session, one pending ticker):

```json
{"provider":{"name":"yahoo","status":"connected"},
 "market":{"state":"open","session":"regular"},
 "prices":{
  "AAPL":{"ticker":"AAPL","price":190.52,"previous_price":190.41,"change":0.11,
          "change_percent":0.0578,"direction":"up","previous_close":189.1,
          "daily_change_percent":0.7509,"baseline_status":"ready","source":"yahoo",
          "source_timestamp":1764000000.1,"received_at":1764000000.3,"age_seconds":0.4,
          "status":"live"},
  "PYPL":{"ticker":"PYPL","price":null,"previous_price":null,"change":null,
          "change_percent":null,"direction":null,"previous_close":null,
          "daily_change_percent":null,"baseline_status":"pending","source":null,
          "source_timestamp":null,"received_at":null,"age_seconds":null,"status":"pending"}}}
```

---

## 13. Integration with the rest of the backend

These live outside `app/market/` (in the portfolio/API layer) but define how market data is used.

### 13.1 Lifespan

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    db = init_database(DB_PATH)                              # PLAN §7, before market data
    md = create_market_data()                                # MarketConfigError → startup fails
    tracked = db.watchlist_tickers() + [t for t in db.position_tickers()
                                        if t not in db.watchlist_tickers()]
    for t in tracked:
        md.cache.track(t)                                    # pending entries first
    await md.source.start(tracked)                           # returns promptly
    coordinator = TrackingCoordinator(db, md)
    snapshots = asyncio.create_task(coordinator.periodic_snapshots(every=30))
    app.state.market, app.state.coordinator = md, coordinator
    app.include_router(create_stream_router(md.cache))       # before the static mount
    logger.info("FinAlly running at http://localhost:8000")
    try:
        yield
    finally:
        snapshots.cancel()
        await md.source.stop()
```

### 13.2 Reconciliation (the only membership writer)

```python
class TrackingCoordinator:
    def __init__(self, db, md: MarketData) -> None:
        self.db, self.md = db, md
        self.lock = asyncio.Lock()

    async def reconcile(self, seeds: Mapping[str, LookupResult] | None = None) -> None:
        """Call with self.lock held, AFTER the DB commit."""
        seeds = seeds or {}
        committed = list(dict.fromkeys(self.db.watchlist_tickers() + self.db.position_tickers()))
        current = set(self.md.cache.tracked())
        for t in committed:
            if t not in current:
                self.md.cache.track(t)
                await self.md.source.add_ticker(t, seed=seeds.get(t))
        for t in current - set(committed):
            await self.md.source.remove_ticker(t)
            self.md.cache.untrack(t)

    async def commit_then_reconcile(self, seeds=None) -> None:
        # Once committed, finish reconciliation even if the request is cancelled.
        await asyncio.shield(asyncio.ensure_future(self.reconcile(seeds)))
```

### 13.3 Watchlist add (PLAN §6 order)

```python
async def add_to_watchlist(raw_ticker: str, md: MarketData, coord: TrackingCoordinator):
    t = normalize_ticker(raw_ticker)                            # 422
    if coord.db.on_watchlist(t):
        raise AlreadyExists(t)                                  # 409 (fast path)
    if len(md.cache.tracked()) >= MAX_TRACKED_TICKERS and t not in md.cache.tracked():
        raise TrackingLimitReached()                            # 409 (fast path)
    batch = await md.lookup.lookup([t])                         # before the lock; 503 on failure
    if t in batch.unknown:
        raise UnknownSymbolError(t)                             # 404
    async with coord.lock:
        if coord.db.on_watchlist(t):
            raise AlreadyExists(t)                              # re-check inside the lock
        if t not in md.cache.tracked() and len(md.cache.tracked()) >= MAX_TRACKED_TICKERS:
            raise TrackingLimitReached()
        coord.db.add_watchlist(t)                               # commit
        await coord.commit_then_reconcile(seeds=batch.found)    # no second lookup
    return md.cache.view(t).to_watchlist_dict()                 # 201 with the seeded price
```

### 13.4 Trade price eligibility (manual and AI trades)

```python
def eligible_price(md: MarketData, t: str, provisional: LookupResult | None,
                   now: float | None = None) -> float | None:
    """Prefer the tracked quote if live; otherwise the request-local provisional quote
    judged by the same rules. None → 409 price_unavailable_or_stale."""
    v = md.cache.view(t, now)
    if v is not None and v.status is PriceStatus.LIVE:
        return v.price
    if provisional is not None and provisional.price is not None:
        if md.cache.evaluate(provisional.as_quote(), now) is PriceStatus.LIVE:
            return provisional.price
    return None
```

The buy flow for an untracked ticker: lookup outside the lock (no side effects) → lock → recheck cash, cap and `eligible_price` → commit → `commit_then_reconcile(seeds={t: provisional})`. `add_ticker` installs the provisional quote with `generation=provisional.generation`, so it can never overwrite a newer quote.

### 13.5 Valuation and snapshots

```python
def held_prices(md: MarketData, tickers: list[str], now: float):
    views = {t: md.cache.view(t, now) for t in tickers}
    complete = all(v and v.price is not None for v in views.values())    # else totals → null
    snapshot_ok = all(v and v.status is PriceStatus.LIVE for v in views.values())
    return views, complete, snapshot_ok
```

A missing price is never valued at zero (`complete=False` → totals `null`). Any non-`live` holding skips the periodic snapshot and the trade's snapshot (PLAN §8).

---

## 14. Public API

```python
"""Market data subsystem for FinAlly. Import from here, not from submodules."""

from . import market_hours
from .cache import PriceCache
from .errors import (InvalidTickerError, MarketConfigError, MarketError,
                     ProviderUnavailableError, UnknownSymbolError)
from .factory import MarketData, create_market_data
from .interface import MarketDataSource, SymbolLookup
from .models import (MAX_TRACKED_TICKERS, BaselineStatus, LookupBatch, LookupResult,
                     MarketState, PriceStatus, ProviderStatus, Quote, QuoteView, UpdateResult)
from .stream import create_stream_router
from .symbols import normalize_ticker

__all__ = [
    "market_hours", "PriceCache", "MarketData", "create_market_data",
    "MarketDataSource", "SymbolLookup", "create_stream_router", "normalize_ticker",
    "InvalidTickerError", "MarketConfigError", "MarketError", "ProviderUnavailableError",
    "UnknownSymbolError", "MAX_TRACKED_TICKERS", "BaselineStatus", "LookupBatch",
    "LookupResult", "MarketState", "PriceStatus", "ProviderStatus", "Quote", "QuoteView",
    "UpdateResult",
]
```

`market_data_demo.py` changes to `md = create_market_data({"MARKET_DATA_PROVIDER": "simulator", "SIMULATOR_LIVE_SEEDS": "false"})`, `md.cache.track(t)` for each ticker, then `await md.source.start(tickers)`, and reads `md.cache.views()`.

---

## 15. Testing

No test touches the network: `SIMULATOR_LIVE_SEEDS=false`, Yahoo uses a fake socket and a fake `fetch_json`, Massive uses real `TickerSnapshot.from_dict(...)` objects (not `MagicMock`, which hid the timestamp bug).

### 15.1 Fixtures (`tests/market/conftest.py`)

```python
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.market.cache import PriceCache
from app.market.market_hours import AlwaysOpenCalendar, NyseCalendar

NY = ZoneInfo("America/New_York")


def et(y, mo, d, h=12, mi=0, s=0) -> float:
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
def clock():
    return FakeClock(et(2026, 11, 25, 11, 0))      # Wednesday, regular session


@pytest.fixture
def yahoo_cache(clock):
    return PriceCache("yahoo", NyseCalendar(), clock)


class FakeSocket:
    """Async-iterable socket; tests push frames or close it."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self._q: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.fail_send = False

    async def send(self, text: str) -> None:
        if self.fail_send or self.closed:
            raise ConnectionError("send failed")
        import json
        self.sent.append(json.loads(text))

    def push(self, frame: str) -> None:
        self._q.put_nowait(frame)

    async def close(self) -> None:
        self.closed = True
        self._q.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._q.get()
        if item is None:
            raise StopAsyncIteration          # clean close
        if isinstance(item, Exception):
            raise item
        return item


class FakeConnector:
    """Replaces websockets' connect(); each call yields a NEW FakeSocket."""

    def __init__(self) -> None:
        self.sockets: list[FakeSocket] = []
        self.fail_next = 0

    def __call__(self, url, **kw):
        connector = self

        class _Ctx:
            async def __aenter__(self_inner):
                if connector.fail_next:
                    connector.fail_next -= 1
                    raise OSError("connect failed")
                s = FakeSocket()
                connector.sockets.append(s)
                return s

            async def __aexit__(self_inner, *a):
                return False

        return _Ctx()
```

### 15.2 Representative tests

```python
# ── market hours ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("ts,state,session", [
    (et(2026, 11, 25, 3, 59), "closed", None),
    (et(2026, 11, 25, 4, 0), "open", "pre"),
    (et(2026, 11, 25, 9, 30), "open", "regular"),
    (et(2026, 11, 26, 12, 0), "closed", None),          # Thanksgiving
    (et(2026, 11, 27, 13, 0), "open", "post"),          # early close
    (et(2026, 11, 27, 17, 0), "closed", None),
    (et(2026, 11, 28, 10, 0), "closed", None),          # Saturday
])
def test_market_state(ts, state, session):
    assert market_hours.market_state(ts) == MarketState(state, session)


def test_current_trading_date_rolls_at_4am():
    assert market_hours.current_trading_date(et(2026, 11, 25, 3, 59)) == date(2026, 11, 24)
    assert market_hours.current_trading_date(et(2026, 11, 25, 4, 0)) == date(2026, 11, 25)
    assert market_hours.current_trading_date(et(2026, 11, 28, 10)) == date(2026, 11, 27)


# ── cache rules ──────────────────────────────────────────────────────────────
def test_update_untracked_is_rejected(yahoo_cache):
    assert yahoo_cache.update("AAPL", 190.0, source_timestamp=1.0) is UpdateResult.REJECTED
    assert yahoo_cache.get("AAPL") is None


def test_older_rest_result_confirms_without_overwriting(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 191.0, source_timestamp=clock() - 1)          # stream tick
    r = yahoo_cache.update("AAPL", 190.0, source_timestamp=clock() - 30,
                           generation=yahoo_cache.coverage_generation)      # slow REST
    assert r is UpdateResult.CONFIRMED and yahoo_cache.get("AAPL").price == 191.0


def test_obsolete_generation_rejected(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    g = yahoo_cache.coverage_generation
    yahoo_cache.begin_coverage_gap("test")
    assert yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(),
                              generation=g) is UpdateResult.REJECTED


def test_zero_previous_close_keeps_baseline(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    d = date(2026, 11, 25)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(), previous_close=189.1, baseline_date=d)
    yahoo_cache.update("AAPL", 190.5, source_timestamp=clock() + 1, previous_close=0, baseline_date=d)
    assert yahoo_cache.get("AAPL").previous_close == 189.1


# ── freshness ────────────────────────────────────────────────────────────────
def test_disconnect_makes_stale_and_reconnect_needs_qualifying_event(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    assert yahoo_cache.view("AAPL").status is PriceStatus.LIVE
    yahoo_cache.begin_coverage_gap("disconnect")
    yahoo_cache.set_provider_status(ProviderStatus.RECONNECTING)
    assert yahoo_cache.view("AAPL").status is PriceStatus.STALE
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)       # bare reconnect
    yahoo_cache.mark_activity()                                     # heartbeat-only
    assert yahoo_cache.view("AAPL").status is PriceStatus.STALE     # still not verified
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock() - 5,
                       generation=yahoo_cache.coverage_generation)  # REST in the new generation
    assert yahoo_cache.view("AAPL").status is PriceStatus.LIVE


@pytest.mark.parametrize("session_ts,quiet,degraded", [
    (et(2026, 11, 25, 11, 0), 59, False), (et(2026, 11, 25, 11, 0), 61, True),
    (et(2026, 11, 25, 7, 0), 540, False), (et(2026, 11, 25, 7, 0), 660, True),
])
def test_degraded_thresholds(clock, session_ts, quiet, degraded):
    clock.t = session_ts
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.set_provider_status(ProviderStatus.CONNECTED)
    cache.mark_activity(clock())
    clock.advance(quiet)
    assert cache.check_degraded() is degraded


def test_no_degraded_right_after_quiet_night(clock):
    clock.t = et(2026, 11, 25, 3, 0)
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.set_provider_status(ProviderStatus.CONNECTED)
    cache.mark_activity(clock())
    clock.t = et(2026, 11, 25, 4, 0, 30)                           # 30s into pre-market
    assert cache.check_degraded() is False


def test_closed_market_needs_coverage_through_close(clock):
    clock.t = et(2026, 11, 25, 19, 0)                               # post session
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.track("AAPL"); cache.set_provider_status(ProviderStatus.CONNECTED)
    cache.update("AAPL", 190.0, source_timestamp=clock())
    clock.t = et(2026, 11, 25, 21, 0)                               # closed, no gap
    assert cache.view("AAPL").status is PriceStatus.LIVE
    cache.begin_coverage_gap("suspend")                             # missed-close scenario
    assert cache.view("AAPL").status is PriceStatus.STALE


# ── Yahoo frame parsing ──────────────────────────────────────────────────────
def test_decode_frame_ms_time_and_missing_fields():
    t = decode_frame(encode_frame(id="BRK-B", price=480.25, time=1764000000123, price_hint=2))
    assert t.ticker == "BRK.B" and t.price == 480.25
    assert t.source_timestamp == pytest.approx(1764000000.123)
    assert t.session is None and t.previous_close is None          # absent → unknown


def test_tick_from_dict_with_string_int64():
    t = tick_from_fields(id="AAPL", price=190.52, time="1764000000000", market_hours=1)
    assert t.session == "regular" and t.source_timestamp == 1764000000.0


# ── Yahoo provider ───────────────────────────────────────────────────────────
async def test_reconnect_after_clean_close_resubscribes_current_set(yahoo_cache, clock):
    conn = FakeConnector()
    quotes = YahooQuoteClient(fetch_json=lambda *a: {"quoteResponse": {"result": []}})
    src = YahooDataSource(yahoo_cache, quotes, connect=conn, backoff_initial=0.01,
                          clock=clock, jitter=lambda: 1.0)
    yahoo_cache.track("AAPL")
    await src.start(["AAPL"])
    await asyncio.sleep(0.02)
    yahoo_cache.track("MSFT")
    await src.add_ticker("MSFT")
    await conn.sockets[0].close()                                   # clean server close
    await asyncio.sleep(0.05)
    assert len(conn.sockets) == 2
    assert conn.sockets[1].sent[0] == {"subscribe": ["AAPL", "MSFT"]}
    await src.stop()


async def test_subscribe_while_down_applied_on_reconnect(yahoo_cache, clock): ...
async def test_heartbeat_failure_forces_reconnect(yahoo_cache, clock): ...
async def test_rest_lookup_accepts_etf_rejects_crypto(): ...
async def test_lookup_failure_is_provider_unavailable(): ...
async def test_rollover_refreshes_baseline_and_retries_after_failure(): ...


# ── SSE ──────────────────────────────────────────────────────────────────────
async def test_sse_heartbeat_and_pending(yahoo_cache, clock):
    yahoo_cache.track("PYPL")
    disconnected = iter([False] * 30 + [True])
    gen = sse_events(yahoo_cache, lambda: _aw(next(disconnected)), tick=0.0, heartbeat=5.0,
                     clock=clock)
    assert await gen.__anext__() == "retry: 1000\n\n"
    first = json.loads((await gen.__anext__())[6:])
    assert first["prices"]["PYPL"]["status"] == "pending"
    # unchanged state: next event only after the heartbeat interval
    ...


async def _aw(v):
    return v
```

### 15.3 Coverage map (PLAN §12 → tests)

| PLAN §12 item | Test module |
|---|---|
| Factory values, unknown, `massive` without key, no fallback | `test_factory.py` |
| Yahoo parsing (ms time; missing `market_hours` / `previous_close`) | `test_yahoo_stream.py` |
| Subscribe/unsubscribe; reconnect after error, clean close, heartbeat failure; resubscribe current set | `test_yahoo_source.py` (FakeConnector) |
| REST seeding with timeout; `quoteType` (ETF ok, crypto rejected); failure → `provider_unavailable` | `test_yahoo_quotes.py` (fake `fetch_json`, slow fake for the timeout) |
| Dot/hyphen mapping | `test_symbols.py` |
| Degraded 60s regular vs 10min pre/post | `test_cache.py` (parametrized) |
| 04:00 re-seed, failure keeps old values and retries, catch-up after suspension | `test_yahoo_source.py` (FakeClock jump) |
| Simulator live seeds and fallback | `test_simulator_source.py` (monkeypatched `fetch_live_seeds`) |
| Market hours incl. 2026-11-27 | `test_market_hours.py` |
| Freshness: pending → live, quiet ticker stays live, gaps, heartbeat-only, late REST, closed-market coverage | `test_status.py`, `test_cache.py` |
| SSE: pending included, gaps retained, removal only on untrack, status block, ≤5s heartbeat, empty set | `test_stream.py` |
| Lookup adapters: unknown vs 503 vs supported-without-price; seed reuse without a second lookup | `test_lookups.py` (counting fakes) |
| Massive parsing from real `TickerSnapshot.from_dict` (ns, no `lastTrade`, zeroed `day`); 403 → `disconnected` | `test_massive.py` |

---

## 16. Implementation order and checklist

Each step leaves the suite green.

1. **Dependencies**: add `yfinance`, `holidays`, `websockets`; `uv sync`.
2. **`errors.py`, `symbols.py`** + tests.
3. **`market_hours.py`** + the §4.2 table as tests.
4. **`models.py`, `status.py`** + table-driven status tests.
5. **`cache.py`**: rewrite; port `test_cache.py` to the new API (no rounding, track/untrack, update rules).
6. **`interface.py`** + `cancel_tasks`.
7. **Simulator**: `GBMSimulator(rng, start_price, 4 dp, LinAlgError fallback)`, `SimulatorDataSource`, `SimulatorLookup`, `live_seeds.py`; update `test_simulator*.py`.
8. **`stream.py`**: new payload and heartbeat; replace the old-format assertions (breaking change).
9. **`factory.py`**: `create_market_data`; rewrite `test_factory.py`.
10. **`yahoo_quotes.py`, `yahoo_stream.py`** + pure tests.
11. **`yahoo_client.py`** + FakeConnector tests.
12. **Massive adaptation** + `TickerSnapshot.from_dict` tests.
13. **`__init__.py`**, `market_data_demo.py`, `backend/CLAUDE.md` "Market Data API" section, `MARKET_DATA_SUMMARY.md`.
14. **Manual smoke test**: `MARKET_DATA_PROVIDER=yahoo uv run python -m app.market.smoke` (a 30-line script printing `cache.snapshot()` every 5s) during regular hours, after hours and at a weekend.

---

## 17. Configuration reference

| Setting | Where | Default | Notes |
|---|---|---|---|
| `MARKET_DATA_PROVIDER` | env | `simulator` | `simulator` \| `yahoo` \| `massive` |
| `SIMULATOR_LIVE_SEEDS` | env | `true` | `false`/`0`/`no`/`off` disables |
| `MASSIVE_API_KEY` | env | — | required for, and only used by, `massive` |
| `MAX_TRACKED_TICKERS` | `models.py` | 50 | all providers |
| Simulator interval | `SimulatorDataSource` | 0.5s | |
| Simulator event probability | `SimulatorDataSource` | 0.001 | |
| Simulator precision | `GBMSimulator.step` | 4 dp | |
| Yahoo URL | `yahoo_client.py` | `wss://streamer.finance.yahoo.com/?version=2` | |
| Yahoo heartbeat | `HEARTBEAT_EVERY` | 15s | full desired set |
| Yahoo backoff | ctor | 1s → 60s, ×2, jitter 0.8–1.2 | resets after a 30s stable connection |
| Yahoo watchdog / repair | `WATCHDOG_EVERY` / `REPAIR_EVERY` | 1s / 60s | |
| Suspend detection | `SUSPEND_GAP` | 30s | |
| Degraded thresholds | `DEGRADED_THRESHOLD` | 60s regular, 600s pre/post | |
| REST timeout | `REST_TIMEOUT` | 5s | Yahoo and Massive |
| Massive poll interval | `MassiveDataSource` | 15s | |
| SSE tick / heartbeat / retry | `stream.py` | 0.5s / 5s / 1000ms | |

---

## 18. Risks and open points

| Risk | Impact | Mitigation |
|---|---|---|
| Yahoo's streamer and v7 quote endpoint are unofficial | provider can break without notice | isolated behind `decode_frame` and `YahooQuoteClient`; a public-API fallback is specified (§9.3.4); the provider reports `disconnected` rather than inventing prices |
| `YfData` is yfinance-internal | an upgrade could rename it | pin `yfinance<2`; one call site (`_yf_fetch_json`) |
| `market_hours` enum (0 pre, 1 regular, 2 post, 3 extended) comes from Yahoo's original proto, not documentation | wrong session label | the label is informational; market state always comes from the calendar |
| Pre-market frames may carry an older `previous_close` | wrong daily change before 09:30 | stream baselines are accepted only in regular/post; REST `baseline_for` covers pre-market |
| OTC symbols report `market == "us_market"` | an OTC stock could be accepted | PLAN says "US-listed"; if the owner wants OTC excluded, add an exchange denylist (`PNK`, `OQB`, `OQX`) to `YahooRestQuote.supported` |
| float32 stream prices | sub-cent noise | rounding by `price_hint` |
| `asyncio.wait_for` doesn't stop the worker thread | threads pile up on a hung network | pass the same 5s timeout into the HTTP call itself (`get_raw_json(timeout=…)`, `read_timeout=5`) |
