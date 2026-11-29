# Market Simulator: Approach and Code Structure

How FinAlly simulates live stock prices when `MARKET_DATA_PROVIDER` is unset or `simulator` (the default). The simulator must make the terminal feel alive with no API key or network: prices tick twice a second, related stocks move together, and the occasional sharp move gives the demo some drama.

It implements the same contracts as the real providers (`MarketDataSource` + `SymbolLookup`, see `MARKET_INTERFACE.md`), so nothing downstream knows it's simulated except the provider name shown in the header.

> **Status:** `GBMSimulator` and `SimulatorDataSource` already exist in `backend/app/market/simulator.py` and are tested. This document describes the approach and the **target** structure. §8 lists the changes PLAN.md §6 requires (live seeds, the new cache contract, precision, lookup).

---

## 1. Guarantees (what the rest of the app can rely on)

| Property | Value |
|---|---|
| Update cadence | every **500 ms**, all tracked tickers in one step |
| Market state | always `open` / `regular` |
| Provider status | `connected` from `start()` until `stop()` |
| Price status | always `live` (never pending after `track`+`add_ticker`, never stale) |
| Prices | strictly positive (GBM is multiplicative) |
| Accepts | any ticker matching `^[A-Z][A-Z0-9.]{0,9}$`. No validation beyond the grammar |
| Network | none, unless `SIMULATOR_LIVE_SEEDS=true` (default), which makes one batched Yahoo call per seeding event with a 5s timeout and a silent fallback |
| Daily baseline | always `ready`: the seed's previous close, rolled daily (§6) |

---

## 2. Price model: Geometric Brownian Motion

Each ticker follows GBM, the standard model behind Black–Scholes:

```
S(t+Δt) = S(t) · exp( (μ − σ²/2)·Δt + σ·√Δt · Z )
```

| Symbol | Meaning | Source |
|---|---|---|
| `S(t)` | current price | seed, then previous step |
| `μ` | annualized drift (expected return) | `TICKER_PARAMS[t]["mu"]`, default 0.05 |
| `σ` | annualized volatility | `TICKER_PARAMS[t]["sigma"]`, default 0.25 |
| `Δt` | step as a fraction of a trading year | 0.5s / (252 days × 6.5h × 3600s) = **8.48 × 10⁻⁸** |
| `Z` | standard normal draw, **correlated** across tickers | Cholesky, §3 |

Why GBM: it never goes negative, returns are log-normal, volatility scales with price (a $800 stock moves more dollars than a $50 one), and it is a single line of maths.

**Scale check** (AAPL, σ = 0.22): per-tick σ√Δt ≈ 0.22 × 2.91×10⁻⁴ ≈ 0.0064%, about **1–2 cents per tick** on $190. Over a 6.5-hour session that accumulates to σ/√252 ≈ **1.4%** daily volatility, a realistic day. The `−σ²/2` term (Itô correction) keeps the *expected* price growing at μ rather than drifting low.

### Per-ticker parameters (`seed_prices.py`)

```python
TICKER_PARAMS = {
    "AAPL": {"sigma": 0.22, "mu": 0.05},  "GOOGL": {"sigma": 0.25, "mu": 0.05},
    "MSFT": {"sigma": 0.20, "mu": 0.05},  "AMZN":  {"sigma": 0.28, "mu": 0.05},
    "TSLA": {"sigma": 0.50, "mu": 0.03},  "NVDA":  {"sigma": 0.40, "mu": 0.08},
    "META": {"sigma": 0.30, "mu": 0.05},  "JPM":   {"sigma": 0.18, "mu": 0.04},
    "V":    {"sigma": 0.17, "mu": 0.04},  "NFLX":  {"sigma": 0.35, "mu": 0.05},
}
DEFAULT_PARAMS = {"sigma": 0.25, "mu": 0.05}     # any other ticker
```

---

## 3. Correlated moves: Cholesky decomposition

Real markets move together: when tech sells off, most tech names fall at once. Independent draws per ticker would look fake, so each step draws correlated normals:

```
z_ind  ~ N(0, I)        # n independent standard normals
z_corr = L · z_ind      # L = cholesky(C), C = correlation matrix  →  Cov(z_corr) = C
```

**Correlation structure** (pairwise ρ, from `seed_prices.py`):

| Pair | ρ |
|---|---|
| tech ↔ tech (AAPL, GOOGL, MSFT, AMZN, META, NVDA, NFLX) | **0.6** |
| finance ↔ finance (JPM, V) | **0.5** |
| TSLA ↔ anything | 0.3 ("does its own thing") |
| cross-sector, or any unknown ticker | 0.3 |

```python
def _pairwise_correlation(a: str, b: str) -> float:
    if "TSLA" in (a, b):                     return TSLA_CORR          # 0.3
    if a in TECH and b in TECH:              return INTRA_TECH_CORR    # 0.6
    if a in FINANCE and b in FINANCE:        return INTRA_FINANCE_CORR # 0.5
    return CROSS_GROUP_CORR                                           # 0.3
```

- The matrix is rebuilt (`_rebuild_cholesky`) whenever a ticker is added or removed. It is O(n³), but with n ≤ 50 (the tracking cap) that is well under a millisecond.
- This block structure (a constant cross correlation with higher within-group values) is always positive-definite, so `np.linalg.cholesky` cannot fail. If anyone edits the constants, keep a fallback: on `LinAlgError`, log it and use independent draws (`L = None`).
- n ≤ 1 → no matrix (`L = None`).

---

## 4. Random events

For drama, each ticker on each tick has probability `event_probability` (default **0.001**) of a sudden shock:

```python
if rng.random() < event_probability:
    price *= 1 + rng.uniform(0.02, 0.05) * rng.choice((-1, 1))     # ±2–5%
```

With 10 tickers at 2 ticks/s, expect one event roughly every **50 seconds** somewhere on the watchlist. That is enough to make the flash animations and heatmap visibly react during a demo. Events are applied after the GBM step and logged at DEBUG.

---

## 5. Starting prices (seeding)

Seeding chooses each ticker's first price **and** its previous close (the daily-change baseline). The same policy applies at `start()` and when tickers are added later.

```
             SIMULATOR_LIVE_SEEDS=true (default)?
                 │yes                         │no
                 ▼                            │
   one batched yfinance REST call             │
   (5s timeout, in a worker thread)           │
     ok, has price ──────► start = Yahoo last price, baseline = Yahoo previous close
     failed / missing ─┐                      │
                       ▼                      ▼
             ticker in SEED_PRICES? ── yes ─► start = static seed, baseline = start
                       │no
                       ▼
             start = uniform($50, $300), baseline = start, params = DEFAULT_PARAMS
```

```python
SEED_PRICES = {"AAPL": 190.0, "GOOGL": 175.0, "MSFT": 420.0, "AMZN": 185.0, "TSLA": 250.0,
               "NVDA": 800.0, "META": 500.0, "JPM": 195.0, "V": 280.0, "NFLX": 600.0}
```

**Live seed fetch** (`live_seeds.py`, shared with the Yahoo provider):

```python
import asyncio, logging
import yfinance as yf
from .symbols import to_yahoo, from_yahoo

log = logging.getLogger(__name__)

@dataclass(frozen=True)
class Seed:
    price: float
    previous_close: float | None

async def fetch_live_seeds(tickers: list[str], timeout: float = 5.0) -> dict[str, Seed]:
    """Best effort. Returns only tickers with a usable price; never raises."""
    if not tickers:
        return {}
    def _fetch() -> dict[str, Seed]:
        df = yf.download([to_yahoo(t) for t in tickers], period="5d", interval="1d",
                         prepost=True, progress=False, threads=False, group_by="ticker",
                         auto_adjust=False)
        out = {}
        for t in tickers:
            try:
                closes = df[to_yahoo(t)]["Close"].dropna()
                if len(closes) >= 1 and closes.iloc[-1] > 0:
                    prev = float(closes.iloc[-2]) if len(closes) >= 2 else None
                    out[t] = Seed(float(closes.iloc[-1]), prev)
            except (KeyError, IndexError, TypeError):
                continue
        return out
    try:
        return await asyncio.wait_for(asyncio.to_thread(_fetch), timeout)
    except Exception as e:                       # timeout, network, parsing
        log.info("Live seeds unavailable (%s); using static seeds", e)
        return {}
```

(For the simulator, "previous close" is the second-to-last daily close: during or after a session, the last row is today's bar. That is good enough for a simulated baseline. The Yahoo *provider* needs the stricter dated baseline described in PLAN.md §6.)

Unit tests always run with `SIMULATOR_LIVE_SEEDS=false`, and the E2E container sets it too, so no test touches the network.

---

## 6. Daily baseline for the simulator

PLAN.md lets the simulator use its seed as the baseline for the current trading date. To keep `daily_change_percent` sensible in a long-running container:

- On seeding: `baseline = seed.previous_close or start_price`, dated `market_hours.current_trading_date(now)`.
- On every tick the simulator passes `previous_close=baseline[t]` and `baseline_date=current_trading_date(now)` to `cache.update()`.
- **Rollover:** when `current_trading_date(now)` changes (04:00 ET on a trading day), set `baseline[t] = current price` (the simulated "previous close") for every ticker. The simulator's market is always open, so there is no real close to use; the rollover price is the honest equivalent.

The daily change therefore never goes `pending` under the simulator.

---

## 7. Code structure

```
backend/app/market/
├── seed_prices.py   # SEED_PRICES, TICKER_PARAMS, DEFAULT_PARAMS, CORRELATION_GROUPS, ρ constants
├── live_seeds.py    # fetch_live_seeds(): batched yfinance seed lookup (5s, never raises)
└── simulator.py
    ├── GBMSimulator          # pure maths: no asyncio, no cache, no network
    ├── SimulatorDataSource   # MarketDataSource: 500ms loop, writes PriceCache
    └── SimulatorLookup       # SymbolLookup: grammar-only validation + provisional quote
```

### 7.1 `GBMSimulator`: pure and deterministic when seeded

```python
class GBMSimulator:
    TRADING_SECONDS_PER_YEAR = 252 * 6.5 * 3600
    DEFAULT_DT = 0.5 / TRADING_SECONDS_PER_YEAR

    def __init__(self, dt: float = DEFAULT_DT, event_probability: float = 0.001,
                 rng: np.random.Generator | None = None) -> None: ...

    def add_ticker(self, ticker: str, start_price: float) -> None     # idempotent; rebuilds L
    def remove_ticker(self, ticker: str) -> None                      # idempotent; rebuilds L
    def step(self) -> dict[str, float]                                # advance all, return prices
    def get_price(self, ticker: str) -> float | None
    def get_tickers(self) -> list[str]
```

- **Injected RNG** (`np.random.default_rng(seed)`) for both the normals and the event draws, so tests are reproducible. The current code uses the global `np.random`/`random` modules; switch to one `Generator`.
- **Start price is passed in**, so the seeding policy (§5) lives in the data source, not the maths.
- `step()` is the hot path: one vectorised draw, one matrix-vector product, a loop of n multiplications. No allocation of the correlation matrix per tick.

### 7.2 `SimulatorDataSource`

```python
class SimulatorDataSource(MarketDataSource):
    name = "simulator"

    def __init__(self, cache: PriceCache, *, live_seeds: bool = True,
                 update_interval: float = 0.5, event_probability: float = 0.001,
                 rng: np.random.Generator | None = None,
                 clock: Callable[[], float] = time.time) -> None: ...

    async def start(self, tickers, seeds=None):
        seeds = dict(seeds or {})
        missing = [t for t in tickers if t not in seeds]
        seeds |= await self._resolve_seeds(missing)          # live → static → random
        for t in tickers:
            self._add(t, seeds[t])                           # sim.add_ticker + baseline + cache.update
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._task = asyncio.create_task(self._run(), name="simulator-loop")

    async def add_ticker(self, ticker, seed=None):
        if ticker in self._sim.get_tickers():
            return
        resolved = seed or (await self._resolve_seeds([ticker]))[ticker]
        self._add(ticker, resolved)                          # price is live immediately

    async def remove_ticker(self, ticker):
        self._sim.remove_ticker(ticker)                      # cache untouched (reconciler untracks)
        self._baseline.pop(ticker, None)

    async def _run(self):
        while True:
            try:
                now = self._clock()
                self._maybe_roll_baselines(now)
                day = market_hours.current_trading_date(now)
                for t, p in self._sim.step().items():
                    self._cache.update(t, p, source_timestamp=now, received_at=now,
                                       previous_close=self._baseline[t], baseline_date=day)
                self._cache.record_activity(now)
            except Exception:
                logger.exception("Simulator step failed")    # never let the loop die
            await asyncio.sleep(self._interval)
```

- **Seeds passed from `SimulatorLookup`** (a watchlist add or buy validated before the lock) are installed directly, so there is no second Yahoo call inside the coordinator lock. Seeds resolved inside `add_ticker` without one are bounded by the 5s timeout and fall back to static/random.
- `cache.update()` is a no-op for untracked tickers. If a ticker is removed between `step()` and the write, nothing leaks into the cache.
- The loop sleeps a fixed 500ms after each step. Drift of a few ms per tick is irrelevant.

### 7.3 `SimulatorLookup`

```python
class SimulatorLookup(SymbolLookup):
    def __init__(self, source: SimulatorDataSource) -> None: ...

    async def lookup(self, symbols):
        now = time.time()
        found = {}
        live = self._source.current_prices()                       # tracked tickers: current sim price
        seeds = await self._source.resolve_seeds([s for s in symbols if s not in live])
        for s in symbols:
            price, prev = (live[s], self._source.baseline(s)) if s in live else (seeds[s].price, seeds[s].previous_close or seeds[s].price)
            found[s] = LookupResult(symbol=s, instrument_type="EQUITY", exchange=None, price=price,
                                    source="simulator", source_timestamp=now, previous_close=prev,
                                    previous_close_for_trading_date=market_hours.current_trading_date(now),
                                    fetched_at=now, generation=self._source.cache.coverage_generation,
                                    session_evidence=None)
        return LookupBatch(found=found, unknown=frozenset())       # never unknown, never 503
```

Symbols arrive already canonical (`normalize_ticker` ran in the API layer), so every one is accepted. For a random-seeded unknown ticker, the provisional price from the lookup becomes the ticker's actual starting price when it is passed as `seed` to `add_ticker`. A buy therefore fills at exactly the price that then appears in the stream.

---

## 8. Changes required to the existing simulator (PLAN.md §6)

| # | Change | Why |
|---|---|---|
| 1 | Add `live_seeds.py` and the `live_seeds` flag, wired from `SIMULATOR_LIVE_SEEDS` in the factory | PLAN §5/§6 live seeding |
| 2 | Move seeding out of `GBMSimulator._add_ticker_internal` into the data source; `add_ticker(ticker, start_price)` | live/static/random policy, seeds from lookups |
| 3 | **Stop rounding to cents in `step()`** (`round(p, 2)` today). Emit `round(p, 4)` | PLAN §6.4 "preserve quote precision"; four decimals define the simulator's quote precision and keep JSON tidy |
| 4 | Write through the new `cache.update(..., source_timestamp, received_at, previous_close, baseline_date)` and call `set_provider_status(CONNECTED)` / `record_activity()` | new cache contract |
| 5 | `remove_ticker` must **not** call `cache.remove()` | reconciler owns `untrack` |
| 6 | Accept `seeds` in `start()` and `seed` in `add_ticker()` | reuse pre-lock lookups |
| 7 | Add `SimulatorLookup` | SymbolLookup contract |
| 8 | Inject one `np.random.Generator` for normals and events | deterministic tests |
| 9 | Daily baseline rollover at 04:00 ET (§6) | `daily_change_percent` stays `ready` |
| 10 | Cholesky `LinAlgError` fallback to independent draws | robustness if constants change |

`market_data_demo.py` keeps working once it creates the cache through `create_market_data()` and calls `cache.track()` for its tickers before `start()`.

---

## 9. Tests (`backend/tests/market/`)

Existing tests (`test_simulator.py`, `test_simulator_source.py`) stay valid in spirit. Add or adjust:

- **GBM maths:** with a seeded RNG and `event_probability=0`, the mean log-return over many steps ≈ (μ − σ²/2)Δt and its std ≈ σ√Δt (within tolerance). Prices stay > 0 over 100k steps.
- **Correlation:** sample correlation of two tech tickers' log-returns ≈ 0.6, tech/finance ≈ 0.3 (10k steps, tolerance ±0.05). Adding and removing tickers rebuilds `L` with the right dimension.
- **Events:** `event_probability=1` gives every tick a move of 2–5% in magnitude beyond the GBM part. `0` gives none.
- **Seeding:** `live_seeds=False` gives static seeds for known tickers and $50–300 for unknown ones with `DEFAULT_PARAMS`. With `fetch_live_seeds` monkeypatched to return values, those prices and previous closes are used. With it patched to raise or time out, it falls back silently to static seeds.
- **Data source:** after `start()` every ticker is `live` with a price and a `ready` baseline. `add_ticker(seed=...)` installs exactly that price. `remove_ticker` leaves the cache entry (until `untrack`). An untracked ticker never appears in the cache. Provider status is `connected`.
- **Precision:** emitted prices have ≤ 4 decimal places and are not rounded to cents.
- **Rollover:** with an injected clock crossing 04:00 ET on a trading day, baselines reset to the current price and stay `ready`.
- **Lookup:** any canonical ticker is found; never `unknown`; never raises `ProviderUnavailableError`; a tracked ticker's lookup returns its current simulated price.
- **Loop resilience:** an exception inside `step()` is logged and the loop continues.
