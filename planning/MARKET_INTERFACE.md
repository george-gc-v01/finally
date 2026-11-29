# Unified Market Data Interface

The Python API that all FinAlly backend code uses to get stock prices, whichever provider is running. This document is the **design contract** for `backend/app/market/`. It turns PLAN.md §6 into concrete modules, classes and signatures. Where this document and PLAN.md disagree, PLAN.md wins.

Companion docs: `MASSIVE_API.md` (Massive REST/WebSocket details), `MARKET_SIMULATOR.md` (the GBM simulator).

---

## 1. Provider selection

> The original brief was "use Massive if `MASSIVE_API_KEY` is set, otherwise the simulator". **PLAN.md §5 replaced that rule** (owner decision, second review), and this design follows PLAN.md:

| `MARKET_DATA_PROVIDER` | Result |
|---|---|
| unset / empty / `simulator` | `SimulatorDataSource` (GBM). Default; offline-capable |
| `yahoo` | `YahooDataSource` (yfinance WebSocket + REST). The project's real-data provider, free |
| `massive` + `MASSIVE_API_KEY` | `MassiveDataSource` (REST snapshot polling). Paid Massive plans only |
| `massive` without key | **startup error**: `MASSIVE_API_KEY is required for the massive provider` |
| anything else | **startup error**: `Unknown MARKET_DATA_PROVIDER 'xyz' (expected simulator, yahoo or massive)` |

- `MASSIVE_API_KEY` on its own **never** selects Massive.
- A real provider **never** falls back to the simulator. If it is unreachable, the app starts, reports `disconnected`, and keeps retrying.
- `SIMULATOR_LIVE_SEEDS` (default `true`) only affects the simulator's starting prices.

---

## 2. Design principles

1. **Push into a cache, read from the cache.** Providers write into one `PriceCache`. Every consumer (SSE, portfolio valuation, trades, LLM context) reads from the cache and never calls a provider for a price. (The exception is side-effect-free `SymbolLookup`, §5.)
2. **Strategy pattern.** Three providers implement one `MarketDataSource` ABC. Nothing downstream branches on the provider name, except display.
3. **Lifecycle vs lookup are separate contracts.** `MarketDataSource` manages subscriptions and the background loop. `SymbolLookup` validates symbols and fetches provisional quotes with **no** cache or subscription side effects.
4. **The database is authoritative for membership.** Tracked = watchlist ∪ open positions. Only the reconciler (inside the tracking coordinator) calls `cache.track/untrack` and `source.add_ticker/remove_ticker`.
5. **Raw facts in, derived state out.** The cache stores raw timestamps, generations and baselines. `status`, `age_seconds` and `daily_change_percent` are computed **at serialization time** from those facts and the clock.
6. **Unknown is never zero.** Missing prices, baselines and timestamps are `None`/`null`, never `0`.
7. **Preserve quote precision.** Unit prices are not rounded to cents in the cache. Rounding happens only where PLAN.md §8 says so.

---

## 3. Module layout

```
backend/app/market/
├── __init__.py        # public exports (see §12)
├── models.py          # Quote, LookupResult, MarketState, enums                       (extend)
├── errors.py          # InvalidTickerError, UnknownSymbolError, ProviderUnavailableError, MarketConfigError  (new)
├── symbols.py         # normalize_ticker(), to_yahoo()/from_yahoo(), TICKER_RE         (new)
├── market_hours.py    # NYSE calendar, sessions, early closes, trading dates           (new)
├── interface.py       # MarketDataSource ABC, SymbolLookup ABC                          (extend)
├── cache.py           # PriceCache: entries, provider status, coverage generation      (rewrite)
├── status.py          # compute_status(), daily_change(): pure functions              (new)
├── factory.py         # create_market_data() → MarketData(source, lookup)              (rewrite)
├── seed_prices.py     # static seeds, GBM params, correlation groups                   (keep)
├── live_seeds.py      # batched yfinance REST seed fetch (shared by simulator & Yahoo) (new)
├── simulator.py       # GBMSimulator, SimulatorDataSource, SimulatorLookup              (extend)
├── yahoo_client.py    # YahooDataSource, YahooLookup                                   (new)
├── massive_client.py  # MassiveDataSource, MassiveLookup                               (adapt)
└── stream.py          # SSE router: full snapshots, 500ms check, 5s heartbeat          (rewrite)
```

Shared constant (in `models.py`): `MAX_TRACKED_TICKERS = 50`.

---

## 4. Data model (`models.py`)

```python
from __future__ import annotations
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Literal

MAX_TRACKED_TICKERS = 50

class PriceStatus(StrEnum):
    PENDING = "pending"   # tracked, no price yet
    LIVE = "live"         # usable for display, valuation, trading
    STALE = "stale"       # retained price without established coverage

class ProviderStatus(StrEnum):
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    DEGRADED = "degraded"   # connected, but no frames received for longer than the session threshold

class BaselineStatus(StrEnum):
    READY = "ready"
    PENDING = "pending"

Session = Literal["pre", "regular", "post"]

@dataclass(frozen=True, slots=True)
class MarketState:
    state: Literal["open", "closed"]
    session: Session | None          # None while closed

@dataclass(frozen=True, slots=True)
class Quote:
    """Raw facts about one tracked ticker. Immutable; the cache swaps whole objects."""
    ticker: str
    price: float | None = None               # None = pending
    previous_price: float | None = None      # previous tick (drives change/direction)
    source: str | None = None                # "simulator" | "yahoo" | "massive"
    source_timestamp: float | None = None    # market time of the price (Unix s)
    received_at: float | None = None         # when we received/stored it (Unix s)
    # daily baseline
    previous_close: float | None = None
    previous_close_for_trading_date: date | None = None
    # coverage evidence (PLAN §6 "Coverage recovery")
    verified_generation: int | None = None   # provider coverage generation that verified this quote
    verified_at: float | None = None         # wall time of that verification
    session_evidence: date | None = None     # latest completed trading session this price is proven to cover

    # tick-to-tick, informational only (never use for flash; see PLAN §10)
    @property
    def change(self) -> float | None: ...
    @property
    def change_percent(self) -> float | None: ...
    @property
    def direction(self) -> Literal["up", "down", "flat"]: ...

@dataclass(frozen=True, slots=True)
class LookupResult:
    """Output of SymbolLookup: validation + provisional quote. No side effects."""
    symbol: str                               # canonical (dot form)
    instrument_type: str                      # "EQUITY" | "ETF" (normalized across providers)
    exchange: str | None
    price: float | None                       # None = supported, but no eligible price right now
    source: str
    source_timestamp: float | None
    previous_close: float | None
    previous_close_for_trading_date: date | None
    fetched_at: float                         # wall time the lookup completed
    generation: int                           # provider coverage generation when the lookup STARTED
    session_evidence: date | None             # latest completed session this price covers (if known)

    def as_quote(self) -> Quote:
        """The provisional quote, evaluated by the same status rules as cached quotes."""
        return Quote(self.symbol, self.price, self.price, self.source, self.source_timestamp,
                     self.fetched_at, self.previous_close, self.previous_close_for_trading_date,
                     verified_generation=self.generation, verified_at=self.fetched_at,
                     session_evidence=self.session_evidence)

@dataclass(frozen=True, slots=True)
class LookupBatch:
    found: dict[str, LookupResult]   # supported symbols (price may be None)
    unknown: frozenset[str]          # confirmed unsupported → 404 unknown_symbol
```

### Errors (`errors.py`)

| Exception | Raised by | HTTP (PLAN §8) |
|---|---|---|
| `InvalidTickerError(field, problem)` | `normalize_ticker` | 422 `validation_error` |
| `UnknownSymbolError(symbol)` | API layer, from `LookupBatch.unknown` | 404 `unknown_symbol` |
| `ProviderUnavailableError` | `SymbolLookup.lookup` when the lookup **itself** fails (timeout, network, 429) | 503 `provider_unavailable` |
| `MarketConfigError` | `create_market_data` | startup failure |

`price_unavailable_or_stale` and `tracking_limit_reached` are portfolio/tracking rule errors and live outside the market module.

### Symbols (`symbols.py`)

```python
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")

def normalize_ticker(raw: str, field: str = "ticker") -> str:
    """Trim, uppercase, hyphen class share → dot (BRK-B → BRK.B), then check the grammar."""
    t = raw.strip().upper().replace("-", ".")
    if not TICKER_RE.fullmatch(t):
        raise InvalidTickerError(field, "must match ^[A-Z][A-Z0-9.]{0,9}$")
    return t

def to_yahoo(t: str) -> str:   return t.replace(".", "-")   # BRK.B → BRK-B
def from_yahoo(t: str) -> str: return t.replace("-", ".")
```
Massive uses the dot form natively; no mapping is needed.

---

## 5. The two contracts (`interface.py`)

### 5.1 `MarketDataSource`: lifecycle and subscriptions

```python
class MarketDataSource(ABC):
    name: ClassVar[str]          # "simulator" | "yahoo" | "massive"

    @abstractmethod
    async def start(self, tickers: list[str], seeds: Mapping[str, LookupResult] | None = None) -> None:
        """Start the background task(s) for the initial desired set. Called once, after
        reconciliation has cache.track()-ed every ticker. Returns promptly: a real provider
        that cannot connect reports `disconnected` and keeps retrying, it does not raise."""

    @abstractmethod
    async def stop(self) -> None:
        """Cancel background tasks, close connections. Idempotent."""

    @abstractmethod
    async def add_ticker(self, ticker: str, seed: LookupResult | None = None) -> None:
        """Add to the desired set and best-effort subscribe. If `seed` (a successful
        pre-lock lookup) is given and still eligible, install it with cache.update()
        instead of looking the symbol up again. Idempotent."""

    @abstractmethod
    async def remove_ticker(self, ticker: str) -> None:
        """Remove from the desired set, best-effort unsubscribe. Does NOT touch the cache
        (the reconciler calls cache.untrack). Idempotent."""

    @abstractmethod
    def get_tickers(self) -> list[str]:
        """The desired set (what the provider will resubscribe on reconnect)."""
```

Changes from the current ABC: `start`/`add_ticker` accept seeds, and `remove_ticker` no longer deletes from the cache.

**What a provider may call on the cache:** `update()`, `set_baseline()`, `set_provider_status()`, `record_activity()`, `begin_coverage_gap()`, `coverage_generation`. Never `track()`/`untrack()`.

### 5.2 `SymbolLookup`: validation and provisional quotes

```python
class SymbolLookup(ABC):
    @abstractmethod
    async def lookup(self, symbols: Sequence[str]) -> LookupBatch:
        """Batched, side-effect-free. Input: canonical symbols.
        - supported symbol            → in .found (price may be None)
        - confirmed unsupported       → in .unknown
        - the lookup itself failed    → raise ProviderUnavailableError (never 'unknown')
        Every network call has a 5s timeout."""
```

| Adapter | Supported when | Price source |
|---|---|---|
| `SimulatorLookup` | matches the grammar | current simulated price if tracked, else the seed policy (live seed / static seed / random $50–300) |
| `YahooLookup` | yfinance returns data with `quoteType ∈ {EQUITY, ETF}` on a US exchange | `yf.download(..., period="5d", interval="1d", prepost=True)` / `Tickers().fast_info`, in a thread |
| `MassiveLookup` | `/v3/reference/tickers/{t}`: `market=="stocks"`, `locale=="us"`, `active`, `type ∈ {CS, ETF, ADRC}` | `get_snapshot_all` for the found symbols (MASSIVE_API.md §4.1) |

A lookup records `generation = cache.coverage_generation` **before** it starts, so a result that straddles a coverage gap is automatically obsolete (§6.3).

---

## 6. The price cache (`cache.py`)

Thread-safe (a `threading.Lock`, because yfinance/Massive REST results arrive from worker threads via `to_thread`). Every mutation that changes what SSE would show bumps `version`.

```python
class PriceCache:
    def __init__(self, provider_name: str, clock: Callable[[], float] = time.time): ...

    # ── membership: reconciler only ─────────────────────────────────────────
    def track(self, ticker: str) -> None              # create pending entry if absent
    def untrack(self, ticker: str) -> None            # drop entry if present
    def tracked(self) -> list[str]                    # in insertion order

    # ── provider writes ─────────────────────────────────────────────────────
    def update(self, ticker: str, price: float, *, source_timestamp: float,
               received_at: float | None = None, generation: int | None = None,
               previous_close: float | None = None, baseline_date: date | None = None,
               session_evidence: date | None = None) -> bool
    def set_baseline(self, ticker: str, previous_close: float, for_trading_date: date) -> bool
    def set_provider_status(self, status: ProviderStatus) -> None
    def record_activity(self, at: float | None = None) -> None     # any frame received
    def begin_coverage_gap(self) -> int                             # bump generation, returns new one
    @property
    def coverage_generation(self) -> int

    # ── reads ───────────────────────────────────────────────────────────────
    def get(self, ticker: str) -> Quote | None
    def view(self, ticker: str, now: float | None = None) -> QuoteView | None   # with status/age/daily change
    def snapshot(self, now: float | None = None) -> dict                          # SSE payload (§9)
    def provider(self, now: float | None = None) -> tuple[str, ProviderStatus]   # degraded applied
    @property
    def version(self) -> int
```

### 6.1 `update()` semantics (the "never go backwards" rules)

`update()` returns `False` and changes nothing when:
- the ticker is **not tracked** (a provider must never create membership);
- `price` is `None`, NaN, infinite or ≤ 0;
- `generation` is given and is **older** than the current coverage generation (an obsolete REST result);
- the existing quote has a **newer** `source_timestamp` (a slow REST response must not overwrite a stream tick).

Otherwise it stores a new `Quote` with `previous_price = old.price` (or `price` for the first tick). It sets `verified_generation = generation` (or the current one for stream frames) and `verified_at = received_at`, and keeps the old baseline unless a valid newer one is supplied. Baselines follow the same rule: a positive `previous_close` replaces the stored one only if its `for_trading_date` is the same or newer. A `0` or missing `previous_close` from a stream frame is ignored.

### 6.2 Provider status and `degraded`

The stored status is what the provider reported. `provider(now)` derives **degraded** at read time: if the stored status is `connected`, the market is open, and `now − last_activity > threshold(session)` (60s `regular`, 600s `pre`/`post`), it reports `degraded`. Entering degraded counts as a coverage gap: the first read that observes it calls `begin_coverage_gap()` (under the lock, once per episode), and leaving degraded requires re-verification like a reconnect. The simulator never goes degraded (it records activity every tick).

### 6.3 Coverage generations

- The generation starts at **1, unverified**: retained or seeded quotes are only `live` once verified in the current generation.
- Every gap (disconnect, entry into `degraded`) → `begin_coverage_gap()` → generation + 1. All existing quotes become unverified, so they read as `stale` while a real provider is running.
- Verification happens only through a **qualifying event in the current generation**: a stream price frame for that symbol, or a REST refresh that *started* in this generation. Heartbeats and a bare return to `connected` verify nothing.
- On reconnect the provider resubscribes its desired set **and** starts a batched REST refresh tagged with the new generation.

### 6.4 Status rule (`status.py`, pure function)

```python
def compute_status(q: Quote, *, provider_name: str, provider_status: ProviderStatus,
                   generation: int, market: MarketState, last_close: datetime,
                   last_session: date, now: float) -> PriceStatus:
    if q.price is None:
        return PriceStatus.PENDING
    if provider_name == "simulator":
        return PriceStatus.LIVE                                   # always live, always open
    if q.verified_generation != generation:
        return PriceStatus.STALE                                  # retained across a gap
    if market.state == "open":
        return PriceStatus.LIVE if provider_status is ProviderStatus.CONNECTED else PriceStatus.STALE
    # market closed: needs evidence covering the latest completed extended session
    covered = (q.verified_at is not None and q.verified_at <= last_close.timestamp()) \
              or (q.session_evidence is not None and q.session_evidence >= last_session)
    return PriceStatus.LIVE if covered else PriceStatus.STALE
```

Why `verified_at <= last_close` qualifies: the quote was verified before the close in a generation that is still unbroken now, so coverage was continuous through the close. Any later trade would have arrived and replaced it.

`age_seconds = now − source_timestamp` is always reported and **never** decides status.

### 6.5 Daily change

```python
def daily_change(q: Quote, expected: date) -> tuple[float | None, BaselineStatus]:
    if (q.price is None or not q.previous_close or q.previous_close <= 0
            or q.previous_close_for_trading_date != expected):
        return None, BaselineStatus.PENDING
    return (q.price / q.previous_close - 1) * 100, BaselineStatus.READY
```
`expected = market_hours.current_trading_date(now)`. An older baseline is kept internally but never published. The simulator stamps its seed price as the baseline for the current trading date.

---

## 7. Market hours (`market_hours.py`)

Pure, offline, all in `America/New_York` (`zoneinfo`). Calendar: `holidays.financial_holidays("NYSE")` plus built-in 13:00 early closes (the day after Thanksgiving, Christmas Eve, July 3, each only when it is a trading day).

```python
NY = ZoneInfo("America/New_York")

@dataclass(frozen=True)
class SessionTimes:
    trading_date: date
    pre_open: datetime        # 04:00
    regular_open: datetime    # 09:30
    regular_close: datetime   # 16:00, or 13:00 on early-close days
    post_close: datetime      # 20:00, or 17:00 on early-close days

def is_trading_day(d: date) -> bool
def is_early_close(d: date) -> bool
def session_times(d: date) -> SessionTimes                 # raises if not a trading day
def market_state(now: float) -> MarketState                # open/pre|regular|post, or closed/None
def current_trading_date(now: float) -> date               # day whose 04:00 has most recently passed
def previous_trading_day(d: date) -> date
def last_completed_session(now: float) -> SessionTimes     # most recent trading day whose post_close ≤ now
def degraded_threshold(session: Session) -> float          # 60.0 regular, 600.0 pre/post
def next_baseline_rollover(now: float) -> datetime         # next 04:00 ET on a trading day
```

Examples to unit-test: 2026-11-27 (day after Thanksgiving) has `regular_close` at 13:00 and `post_close` at 17:00, so 14:00 that day is `open/post`. 2026-11-26 (Thanksgiving) is closed all day. Saturday is closed, and `current_trading_date` returns Friday.

The simulator ignores this module for its own state (always `open/regular`) but still uses `current_trading_date` to date its baseline.

---

## 8. Provider adapters

### 8.1 Simulator: see `MARKET_SIMULATOR.md`

- `name = "simulator"`; status `connected` from `start()` onwards. Market is always `open/regular`, and quotes are always `live`.
- Writes with `source_timestamp = received_at = now` and `previous_close = seed price` for the current trading date.
- `SimulatorLookup` accepts any canonical ticker and never raises `ProviderUnavailableError` (a live-seed failure falls back to static/random seeds).

### 8.2 Yahoo (`yahoo_client.py`): the real-data provider

Full behaviour is in PLAN.md §6 "Yahoo Provider". The interface-relevant shape:

```python
class YahooDataSource(MarketDataSource):
    name = "yahoo"

    async def start(self, tickers, seeds=None):
        self._desired = set(tickers)
        self._install(seeds or {})                                     # cache.update(..., generation=gen)
        self._tasks = [create_task(self._connection_loop()),           # owns reconnects
                       create_task(self._clock_loop())]                # 1/min: degraded, 04:00 re-seed, retries
        create_task(self._refresh(self._desired - set(seeds or ()), gen=cache.coverage_generation))

    async def _connection_loop(self):
        backoff = 1.0
        while True:
            ws = yf.AsyncWebSocket(verbose=False)                      # NEW client per connect
            try:
                await ws.subscribe([to_yahoo(t) for t in self._desired])
                gen = self._cache.begin_coverage_gap() if self._had_gap else self._cache.coverage_generation
                self._cache.set_provider_status(ProviderStatus.CONNECTED)
                create_task(self._refresh(set(self._desired), gen))     # coverage recovery
                heartbeat = create_task(self._resubscribe_every(ws, 15))
                async for raw in self._frames(ws):                     # clean close → falls out = disconnect
                    self._cache.record_activity()
                    self._on_message(raw)                              # parse: time ms → s; missing fields = unknown
                backoff = 1.0
            except Exception: ...
            finally:
                heartbeat.cancel(); self._had_gap = True
                self._cache.begin_coverage_gap()
                self._cache.set_provider_status(ProviderStatus.RECONNECTING)
            await asyncio.sleep(min(backoff, 60) * random.uniform(0.8, 1.2)); backoff *= 2
```

(Sketch only. The implementer must handle the yfinance pitfalls listed in PLAN.md: don't use `listen()`'s internal reconnect, and run your own 15s re-subscribe.)

### 8.3 Massive (`massive_client.py`): minimal adaptation

Massive stays a REST poller (`get_snapshot_all`, one request per interval, default 15s). Required changes, all small:

| Change | Detail |
|---|---|
| **Fix price/timestamp extraction** | Use `quote_from_snapshot()` from MASSIVE_API.md §4.1: `last_trade.sip_timestamp` (**nanoseconds**) → `to_unix_seconds`; fall back to `min.close`, then `day.close` (Starter has no `lastTrade`). The current `last_trade.timestamp / 1000` raises `AttributeError` on real data |
| `previous_close` | `snap.prev_day.close`, dated `previous_trading_day(current_trading_date(now))`. Treat it as ready only after the 04:00 reset has repopulated `day` (`day.c > 0`); otherwise leave the baseline pending |
| `source_timestamp` / `received_at` | as above / poll completion time |
| Provider status | successful poll → `connected` + `record_activity()`; failed poll → `begin_coverage_gap()` once per failure streak, status `reconnecting` while retrying (`disconnected` on 401/403, which retrying won't fix) |
| Coverage | each poll *starts* by capturing `gen = cache.coverage_generation` and passes `generation=gen` to every `update()`. A successful poll after a gap therefore verifies every returned ticker in the new generation |
| Session evidence | while closed: `session_evidence = last_completed_session(now).trading_date` when the snapshot's trade/minute timestamp falls inside that session's extended hours |
| Pending entries | tickers absent from the snapshot response are left as they are (still `pending`, or retained → `stale` after a gap) |
| `remove_ticker` | stop calling `cache.remove()`; only drop from the desired set |
| `MassiveLookup` | `get_ticker_details` (404 → unknown, other errors → `ProviderUnavailableError`) + one `get_snapshot_all` for the supported symbols. A supported symbol with no price gets `price=None`, so a trade on it fails with `409 price_unavailable_or_stale` |
| Plan caveat | Starter/Developer data are 15 minutes delayed: quotes are `live` (coverage is healthy) with `age_seconds ≈ 900`. Basic has no snapshot access and fails every poll with 403, so the provider shows `disconnected` with an explanatory error log |

---

## 9. SSE (`stream.py`)

`GET /api/stream/prices`, native `EventSource`. First line `retry: 1000`. Then:

```python
async def _events(cache: PriceCache, request: Request, tick=0.5, heartbeat=5.0):
    yield "retry: 1000\n\n"
    last_version, last_sent = -1, 0.0
    while not await request.is_disconnected():
        now = time.time()
        if cache.version != last_version or now - last_sent >= heartbeat:
            last_version, last_sent = cache.version, now
            yield f"data: {json.dumps(cache.snapshot(now))}\n\n"
        await asyncio.sleep(tick)
```

`cache.snapshot(now)` produces exactly the PLAN.md §6 shape:

```json
{"provider": {"name": "yahoo", "status": "connected"},
 "market":   {"state": "open", "session": "regular"},
 "prices":   {"AAPL": {"ticker": "AAPL", "price": 190.52, "previous_price": 190.41,
                       "change": 0.11, "change_percent": 0.0578, "direction": "up",
                       "previous_close": 189.10, "daily_change_percent": 0.7509,
                       "baseline_status": "ready",
                       "source": "yahoo", "source_timestamp": 1764000000.1, "received_at": 1764000000.3,
                       "age_seconds": 0.4, "status": "live"},
              "PYPL": {"ticker": "PYPL", "price": null, "status": "pending", "...": null}}}
```

- Every tracked ticker is present in every event, including pending ones. `"prices": {}` is sent when nothing is tracked.
- `status`, `age_seconds`, `daily_change_percent`, `baseline_status`, provider `degraded` and market session are all computed from `now`. The 5s heartbeat keeps them current even with no ticks.
- Percentages are rounded half-up to 4 dp **on output only**.
- The simulator's provider block reads `{"name": "simulator", "status": "connected"}` and its market block `{"state": "open", "session": "regular"}`.

---

## 10. Factory and app wiring (`factory.py`)

```python
@dataclass
class MarketData:
    cache: PriceCache
    source: MarketDataSource
    lookup: SymbolLookup

def create_market_data(env: Mapping[str, str] = os.environ) -> MarketData:
    provider = (env.get("MARKET_DATA_PROVIDER") or "simulator").strip().lower()
    if provider == "simulator":
        live = env.get("SIMULATOR_LIVE_SEEDS", "true").strip().lower() != "false"
        cache = PriceCache("simulator")
        sim = SimulatorDataSource(cache, live_seeds=live)
        return MarketData(cache, sim, SimulatorLookup(sim))
    if provider == "yahoo":
        cache = PriceCache("yahoo")
        return MarketData(cache, YahooDataSource(cache), YahooLookup(cache))
    if provider == "massive":
        key = env.get("MASSIVE_API_KEY", "").strip()
        if not key:
            raise MarketConfigError("MASSIVE_API_KEY is required for the massive provider")
        cache = PriceCache("massive")
        return MarketData(cache, MassiveDataSource(key, cache), MassiveLookup(key, cache))
    raise MarketConfigError(
        f"Unknown MARKET_DATA_PROVIDER {provider!r} (expected simulator, yahoo or massive)")
```

FastAPI lifespan (order matters):

```python
@asynccontextmanager
async def lifespan(app):
    db = init_database(DB_PATH)                       # PLAN §7, before market data
    md = create_market_data()                         # may raise MarketConfigError → startup fails
    tracked = db.watchlist_tickers() | db.position_tickers()
    for t in tracked:
        md.cache.track(t)                             # pending entries first
    await md.source.start(sorted(tracked))
    coordinator = TrackingCoordinator(db, md)         # owns the asyncio.Lock
    snapshots = asyncio.create_task(coordinator.periodic_snapshots(every=30))
    app.state.market, app.state.coordinator = md, coordinator
    logger.info("FinAlly running at http://localhost:8000")
    yield
    snapshots.cancel()
    await md.source.stop()
```

---

## 11. How the rest of the backend uses it

### 11.1 Reconciliation (the only membership writer, inside the coordinator lock)

```python
async def reconcile(self, seeds: Mapping[str, LookupResult] = {}) -> None:
    committed = self.db.watchlist_tickers() | self.db.position_tickers()
    current = set(self.md.cache.tracked())
    for t in sorted(committed - current):
        self.md.cache.track(t)
        await self.md.source.add_ticker(t, seed=seeds.get(t))
    for t in sorted(current - committed):
        await self.md.source.remove_ticker(t)
        self.md.cache.untrack(t)
```

After a commit, call it as `await asyncio.shield(task)` so request cancellation cannot leave membership half-applied (PLAN §6).

### 11.2 Watchlist add

```python
t = normalize_ticker(body.ticker)                                   # 422
batch = await md.lookup.lookup([t])  # before the lock; may raise ProviderUnavailableError → 503
if t in batch.unknown: raise UnknownSymbolError(t)                  # 404
async with coordinator.lock:
    # re-check already_exists (409) and the 50 cap (409 tracking_limit_reached) inside the lock
    db.add_watchlist(t)
    await coordinator.reconcile(seeds=batch.found)                  # no second lookup
return md.cache.view(t)                                             # 201 with the seeded price
```

(Order per PLAN: normalize → `already_exists` → cap → lookup → commit. For Yahoo the lookup may run before the lock, so membership and cap are re-checked inside it.)

### 11.3 Trade price eligibility

```python
def eligible_price(md, t: str, provisional: LookupResult | None, now: float) -> float | None:
    v = md.cache.view(t, now)
    if v and v.status is PriceStatus.LIVE:
        return v.price                                   # prefer the tracked, eligible quote
    if provisional and provisional.price is not None:
        if md.cache.evaluate(provisional.as_quote(), now) is PriceStatus.LIVE:
            return provisional.price                     # same rules, request-local quote
    return None                                          # → 409 price_unavailable_or_stale
```

`cache.evaluate(quote, now)` runs `compute_status` against current provider and market state. That is how a provisional quote from a lookup that straddled a gap is rejected.

### 11.4 Valuation and snapshots

Portfolio code reads `cache.view(t, now)` for every held ticker. Any `pending` (no price) gives a `null` total. Any status other than `live` skips the snapshot (PLAN §8).

---

## 12. Public API (`app/market/__init__.py`)

```python
from .models import (Quote, LookupResult, LookupBatch, MarketState, PriceStatus,
                     ProviderStatus, BaselineStatus, MAX_TRACKED_TICKERS)
from .errors import InvalidTickerError, UnknownSymbolError, ProviderUnavailableError, MarketConfigError
from .symbols import normalize_ticker
from .interface import MarketDataSource, SymbolLookup
from .cache import PriceCache
from .factory import MarketData, create_market_data
from .stream import create_stream_router
from . import market_hours
```

---

## 13. Migration from the current code

| Today | Target |
|---|---|
| `create_market_data_source(cache)` picks Massive when the key is set | `create_market_data()` switches on `MARKET_DATA_PROVIDER`, errors on bad config |
| `PriceUpdate(ticker, price, previous_price, timestamp)` | `Quote` with source/timestamps/baseline/coverage, nullable price |
| `PriceCache.update()` rounds to cents, creates entries | no rounding; only updates **tracked** entries; never-go-backwards rules |
| `PriceCache.remove()` called by providers | `track/untrack` called only by the reconciler |
| no status / age / market state | computed at serialization (`status.py`, `market_hours.py`) |
| SSE `{ticker: {...}}`, only on change, skipped when empty | full snapshot with `provider`/`market`/`prices`, 5s heartbeat, empty map sent. **Breaking**: update `stream` tests |
| Massive reads `last_trade.timestamp/1000` | `sip_timestamp` (ns) with fallbacks; tests use real `TickerSnapshot.from_dict` |
| no symbol validation | `SymbolLookup` per provider |
| no Yahoo | `yahoo_client.py` + `yfinance>=0.2.54`; `holidays` for the calendar |

---

## 14. Test plan (unit, no network; `SIMULATOR_LIVE_SEEDS=false`)

- **Factory:** each provider value; empty means simulator; unknown value errors; `massive` without a key errors; a key alone with no provider gives the simulator.
- **Symbols:** `brk-b` → `BRK.B`; whitespace; grammar failures → `InvalidTickerError`.
- **Cache:** `update` on an untracked ticker is a no-op; older `source_timestamp` is ignored; obsolete generation is ignored; zero/NaN prices rejected; `previous_close=0` keeps the old baseline; `untrack` removes; `version` bumps on every visible change.
- **Status (`compute_status`, table-driven, injected clock):** pending → live; open + reconnecting → stale; gap then reconnect without a frame stays stale; REST refresh in the new generation → live; heartbeat alone stays stale; closed with `verified_at` before close → live; quote retained across a missed close → stale until `session_evidence` arrives; simulator always live.
- **Degraded:** 59s vs 61s of silence in `regular`; 9 vs 11 minutes in `pre`/`post`; leaving degraded requires re-verification.
- **Daily change:** wrong-date baseline → `null` + `pending`; correct date → value.
- **Market hours:** session boundaries, weekends, 2026-11-26 holiday, 2026-11-27 13:00/17:00 early close, `current_trading_date` on Saturday and at 03:59 vs 04:00 ET.
- **SSE:** pending tickers included; empty set still emits; heartbeat ≤5s with no changes; disconnect while open shows `stale` in the next heartbeat; removed ticker disappears only after `untrack`.
- **Lookup adapters:** each distinguishes unknown vs `ProviderUnavailableError` vs supported-without-price. Validated seeds passed to `add_ticker` cause no second lookup.
- **Massive:** parsing from real `TickerSnapshot.from_dict(...)` payloads (ns timestamps, missing `lastTrade`, zeroed `day` after the reset); 403 → `disconnected`.
