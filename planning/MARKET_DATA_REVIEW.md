# Market Data Backend — Code Review

**Date:** 2026-12-01
**Reviewed commit:** `c5bef02` (`main`, clean working tree)
**Scope:** `backend/app/market/` (9 modules, 349 statements), `backend/tests/` (6 test modules, 73 tests), `backend/pyproject.toml`
**Status:** All findings resolved on branch `feat/market-data-v2`. See §8.
**Measured against:** `PLAN.md` §5, §6 and §12, `MARKET_DATA_DESIGN.md` (the current detailed design), `MARKET_INTERFACE.md`, `MARKET_SIMULATOR.md`, `MASSIVE_API.md`, and the earlier review in `archive/MARKET_DATA_REVIEW.md`.

---

## 1. Executive summary

**The code on `main` is the original simulator + Massive module from February 2026, not an implementation of the current design.** None of the eight "Required Changes to the Market Module" in PLAN.md §6, and none of the 14 steps in `MARKET_DATA_DESIGN.md` §16, have been started. No Yahoo provider, market-hours module, `SymbolLookup`, pending/stale model, `MARKET_DATA_PROVIDER` factory or new SSE format exists. I also checked every remote branch (`git fetch --all`): none contains a `yahoo_*` module or any of the new files.

The existing code is tidy, readable and well-structured, and its suite is green. But measured against the plan, it is a starting point to extend rather than a finished component, and it has some real defects:

| | |
|---|---|
| Tests | **73 passed, 0 failed** (3.5s) |
| Coverage | **91%** overall. `stream.py` is at **33%** (the SSE generator is never exercised) |
| Lint (`ruff check`) | clean |
| Format (`ruff format --check`) | **3 test files would be reformatted** |
| Critical defects | **1**: the Massive provider never stores a price against the real `massive` models (§4.1) |
| Other verified defects | 7 (§4.2–§4.8) |
| PLAN §6 required changes done | **0 of 8** |

**Conclusion:** the module is not ready for the portfolio, watchlist or chat layers to build on. The next step is to implement `MARKET_DATA_DESIGN.md` §16 in order. The defects below are either fixed by that rewrite or need to be carried into it explicitly (§6).

---

## 2. Test results

Commands run from `backend/`:

```bash
uv sync --extra dev
uv run --extra dev pytest -q --cov=app --cov-report=term-missing
uv run --extra dev ruff check app/ tests/
uv run --extra dev ruff format --check app tests
```

```
73 passed in 3.52s

Name                           Stmts   Miss  Cover   Missing
app/market/__init__.py             6      0   100%
app/market/cache.py               39      0   100%
app/market/factory.py             15      0   100%
app/market/interface.py           13      0   100%
app/market/massive_client.py      67      4    94%   85-87, 125
app/market/models.py              26      0   100%
app/market/seed_prices.py          8      0   100%
app/market/simulator.py          139      3    98%   149, 268-269
app/market/stream.py              36     24    33%   26-48, 62-87
TOTAL                            349     31    91%

ruff check:          All checks passed!
ruff format --check: Would reformat tests/market/test_models.py,
                     tests/market/test_simulator.py, tests/market/test_simulator_source.py
```

Note: the environment resolved Python **3.13.17**, while the plan's Docker image is Python 3.12. `requires-python = ">=3.12"` allows both. Run CI on 3.12 too, or pin `.python-version`.

High line coverage hides a gap here: the Massive tests pass only because `MagicMock` invents attributes the real model doesn't have (§4.1, §5).

---

## 3. Gap analysis against PLAN.md §6 "Required Changes to the Market Module"

| # | Required change | Status | Evidence |
|---|---|---|---|
| 1 | Yahoo provider (WS loop, backoff, parsing, REST seed/validation, 04:00 re-seed, degraded thresholds, symbol mapping) | **Not started** | No `yahoo_*.py`; `yfinance`, `websockets` not in `pyproject.toml` |
| 2 | Factory on `MARKET_DATA_PROVIDER`, errors on unknown value / `massive` without key, no fallback | **Not started**. Current behaviour **contradicts** the plan | `factory.py:24-31` selects Massive whenever `MASSIVE_API_KEY` is set. PLAN §5: "The presence of `MASSIVE_API_KEY` alone **never** selects Massive." `test_factory.py` asserts the old rule |
| 3 | Simulator live seeds (`SIMULATOR_LIVE_SEEDS`) | **Not started** | Static `SEED_PRICES` only |
| 4 | Price model & cache: `previous_close`, dated baseline, `daily_change_percent`, `source`, `source_timestamp`, `received_at`, coverage generation, `status`, `age_seconds`, `track/untrack`, provider status, market state, no cent rounding | **Not started**. Current behaviour contradicts the plan | `models.PriceUpdate` has 4 fields. `cache.py:36-37` rounds to cents (PLAN: "Preserve quote precision rather than rounding cached unit prices to cents"). No pending entries are possible |
| 5 | Market hours (America/New_York, NYSE holidays via `holidays`, 13:00 early closes) | **Not started** | No `market_hours.py`; `holidays` not a dependency |
| 6 | SSE full snapshot `{provider, market, prices}`, 5s heartbeat, empty-set events | **Not started** | `stream.py:80-83` sends a bare `{ticker: {...}}` map only when the version changes, sends nothing for an empty set, and has no heartbeat |
| 7 | Massive adaptation (`previous_close`, `source_timestamp`, status, pending, `MassiveLookup`) | **Not started** | Also see the critical parsing bug in §4.1 |
| 8 | Tests for all of the above (PLAN §12) | **Not started** | Suite covers only the v1 behaviour; several tests assert behaviour the plan now forbids (Massive-by-key, cent rounding, `remove_ticker` deleting from cache) |

Contract-level conflicts the rewrite must also resolve:

- `interface.py:50-53`: `remove_ticker` "Also removes the ticker from the PriceCache". PLAN §6 says providers only `update()`, and only reconciliation calls `cache.untrack()`. Both providers call `self._cache.remove()` (`simulator.py:254`, `massive_client.py:75`).
- No `SymbolLookup` contract, no ticker normalisation/grammar (`^[A-Z][A-Z0-9.]{0,9}$`), no `MAX_TRACKED_TICKERS = 50`, and no market-module error types for the API layer to map to `unknown_symbol` / `provider_unavailable`.
- `backend/CLAUDE.md` and `MARKET_DATA_SUMMARY.md` still document the old factory rule and API. Design step 13 updates them.

---

## 4. Defects in the current code (all verified by running code)

Reproduction scripts were run against the real installed packages (`massive`, FastAPI). Severity is about the code as it stands today.

### 4.1 CRITICAL — Massive provider never writes a price (`massive_client.py:101-103`)

`_poll_once` reads `snap.last_trade.timestamp`. The real `massive.rest.models.LastTrade` has **no `timestamp` attribute**. Its fields are `sip_timestamp`, `participant_timestamp` and `trf_timestamp`, in **nanoseconds**. Every snapshot raises `AttributeError`, which the `except (AttributeError, TypeError)` swallows with a warning, so the cache stays empty forever.

```
>>> snap = TickerSnapshot.from_dict({"ticker":"AAPL","lastTrade":{"p":190.5,"t":1764000000123456789}, ...})
Skipping snapshot for AAPL: 'LastTrade' object has no attribute 'timestamp'
cache after poll with real snapshot: None
```

- Even with the attribute name fixed, `/ 1000.0` assumes milliseconds. `sip_timestamp` is nanoseconds, so timestamps would be off by 10⁶.
- `last_trade` is only populated on Developer+ plans. Starter returns `min`/`day` bars, so the provider also needs the fallback chain in `MARKET_DATA_DESIGN.md` §10.1 (`quote_from_snapshot`, magnitude-based `to_unix_seconds`).
- **Why the tests didn't catch it:** `test_massive.py:_make_snapshot` builds `MagicMock` snapshots, and a `MagicMock` answers any attribute. Tests should build snapshots with `TickerSnapshot.from_dict(...)` (as the design's §15 specifies) or use `MagicMock(spec=LastTrade)`.
- Combined with §3 item 2, **any** `MASSIVE_API_KEY` in `.env` today silently switches the app to a provider that shows no prices.

### 4.2 HIGH — SSE router is a module-level singleton (`stream.py:17, 26`)

`router = APIRouter(...)` is created once at import, and `create_stream_router()` adds a new route to that same object on every call. Verified: two calls return the **same** router with `/api/stream/prices` registered **twice**. Starlette matches the first route, so a second app or test client built with a fresh `PriceCache` streams the **first** cache's prices. This breaks test isolation as soon as the API layer has an app factory. Fix: create the router inside the function (design §12 does).

### 4.3 HIGH — Removed ticker comes back after an in-flight Massive poll (`massive_client.py:72-76, 97-108`)

`remove_ticker` removes the ticker from `_tickers` and the cache, but a poll already running in `asyncio.to_thread` still returns that ticker's snapshot, and `_poll_once` writes it back with `cache.update()`. Verified: after `remove_ticker("AAPL")` during a slow poll, `"AAPL" in cache` is `True` while `get_tickers()` is `[]`. The ghost entry then stays in every SSE event indefinitely, because nothing ever updates or removes it again. The plan's model avoids this: `cache.update()` rejects untracked tickers, and only reconciliation calls `untrack`. Until then, `_poll_once` should skip tickers that are no longer in `self._tickers`.

### 4.4 MEDIUM — `PriceCache.remove()` does not bump `version` (`cache.py:59-62`)

The SSE loop only emits when `version` changes, so a removal is not shown to clients until some other ticker updates. With the simulator that happens within 500ms. With Massive (15s polls), or when the last ticker is removed, the removed ticker stays on screen. PLAN §6 says membership changes bump the version.

### 4.5 MEDIUM — Precision and "unknown is never zero" violations

- `cache.py:36-37` and `simulator.py:116` round unit prices to cents. PLAN §6/§8 require accepted quote precision for fills and valuation (the design uses 4 dp in the simulator and no rounding in the cache).
- `cache.py:30`: `ts = timestamp or time.time()` treats a legitimate `0.0` as missing and silently stamps the receive time as the source time. Use `if timestamp is None`.
- `cache.update()` accepts `0`, negative, `NaN` and `inf` prices. Verified: `update("X", 0.0)` stores `0.0`. A Massive snapshot with `price: 0` (common before the 03:30 ET reset) would be stored and could be traded at $0. `NaN` would make `json.dumps` emit invalid JSON for `EventSource`. Reject non-finite and non-positive prices (design §6.3).
- `models.py:26-28`: `change_percent` returns `0.0` when `previous_price == 0`. It should be `None`.

### 4.6 MEDIUM — Massive startup and shutdown behaviour

- `start()` awaits a first poll inline. `RESTClient` defaults to 10s connect/read timeouts with 3 retries, so an unreachable API can block FastAPI startup for a minute or more. PLAN §6 requires a **5s timeout** on every REST call and says the app must start and report `disconnected`. Pass `connect_timeout=5, read_timeout=5` and wrap the call in `asyncio.wait_for`.
- `stop()` sets `_client = None` while a `to_thread` fetch may still be running. That call keeps its reference, so it doesn't crash, but its results are still written to the cache after `stop()` returns. This breaks the interface's promise: "After stop(), the source will not write to the cache again." Check a stopped flag after the `await`.
- `_fetch_snapshots` passes `self._tickers` (the live list) to a worker thread while `add_ticker` may `append` to it on the loop thread. Pass a copy: `tickers=list(self._tickers)`.

### 4.7 LOW — Inconsistencies between the two providers

- **Normalisation:** `MassiveDataSource.add/remove_ticker` uppercase and strip, but `SimulatorDataSource` does not. Verified: `start(["aapl"])` tracks `"aapl"`. PLAN puts canonicalisation in one place (`normalize_ticker`) before anything reaches a provider. Providers should receive canonical tickers and not re-normalise.
- **`add_ticker` before `start()`:** the simulator silently drops it (`if self._sim:`). Verified: `add_ticker("PYPL")` followed by `start(["AAPL"])` tracks only `AAPL`. Massive keeps it. One rule is needed: the design makes the desired set exist from construction.
- **Restarting:** neither source guards against a second `start()`. The interface calls that "undefined", but a leaked background task is the likely result. A cheap guard is worth adding.

### 4.8 LOW — Simulator robustness

- `_rebuild_cholesky` has no `LinAlgError` fallback. The current correlation constants (0.6/0.5/0.3) are positive-definite, but anyone tuning `seed_prices.py` can crash `add_ticker`. The design adds a fallback to independent draws.
- `np.random` / `random` module globals make the simulator impossible to seed per instance. The design injects `rng: np.random.Generator`, which also makes the statistical tests deterministic instead of relying on large-sample tolerances.
- `_run_loop` catches all exceptions per step, which is good. It sleeps a fixed interval after the work, so the cadence drifts by the step duration. That's negligible at 10–50 tickers.

---

## 5. Test-suite quality

Strengths: tests are small, readable and fast. GBM behaviour (positivity, drift sign, correlation), the cache API and the source lifecycle are covered, and async tests use `asyncio_mode = "auto"` correctly.

Weaknesses:

1. **Mocks without `spec`** (`test_massive.py`): they made the §4.1 bug invisible. Real model objects (`TickerSnapshot.from_dict`) should be used for parsing tests.
2. **SSE is untested** (`stream.py` 33%). There is no test of the event format, the `retry:` directive, change detection or disconnects. The design's `sse_events(cache, is_disconnected, clock=...)` signature makes the generator directly testable without a server. Adopt it.
3. **No interface-conformance test** checks that every source behaves the same for add-before-start, duplicate adds, removing unknown tickers, `stop()` twice and lowercase input. §4.7 would have shown up immediately.
4. **No concurrency tests.** The remove-during-poll race (§4.3) and stop-during-poll (§4.6) are the kind of interleavings PLAN §12 asks for under "Tracking and consistency".
5. **Tests encode superseded behaviour.** `test_factory.py` (Massive selected by key), `test_cache.py::test_price_rounding`, `test_simulator_source.py` (removal deletes from cache) will all need rewriting, not just extending. That is expected; design steps 5, 7 and 9 call it out.
6. `tests/conftest.py` sets no environment. PLAN §12 and `backend/CLAUDE.md` require it to set `SIMULATOR_LIVE_SEEDS=false` and `LLM_MOCK=true` so tests can never touch the network once live seeds exist. Its `event_loop_policy` override duplicates pytest-asyncio's default and can be removed.
7. Formatting drift in 3 test files (`ruff format`).

---

## 6. What to keep, and what the rewrite must not lose

**Keep:**

- The strategy pattern and "providers write, consumers read the cache" split. The new design builds on it.
- `GBMSimulator` maths, correlation structure and `seed_prices.py`. The design keeps these with small changes (injected RNG, start price parameter, 4 dp, Cholesky fallback).
- Immutable value objects (`frozen=True, slots=True`) swapped whole under a lock.
- `asyncio.to_thread` for the synchronous Massive client, and the never-raise poll loop.
- SSE response headers (`no-cache`, `X-Accel-Buffering: no`) and the `retry: 1000` first frame.

**Carry into the rewrite explicitly** (the design fixes most of these in code, but none has a dedicated regression test yet):

- [ ] §4.1: parse real `TickerSnapshot` objects. Test with `from_dict` fixtures, including ns timestamps and Starter-plan snapshots without `lastTrade`.
- [ ] §4.2: router created per call. Add a test that builds two apps with separate caches.
- [ ] §4.3 / §4.6: no cache writes for untracked tickers or after `stop()`. Add a test that removes or stops during a slow fetch.
- [ ] §4.4: membership changes bump `version`. Add an SSE test that a removal appears within one tick.
- [ ] §4.5: reject `0`/negative/non-finite prices; `timestamp is None`, not falsy; `None` instead of `0.0` for unknown percentages; `allow_nan=False` in SSE serialisation.

---

## 7. Recommendations, in order

1. **Implement `MARKET_DATA_DESIGN.md` §16 steps 1–13 in order**, keeping the suite green at each step. That covers PLAN §6 items 1–8 and fixes §4.2, §4.4, §4.5 and §4.7 by construction.
2. **Fix §4.1 in step 12 (Massive adaptation) first, or now.** It is a one-function change (`quote_from_snapshot` + `to_unix_seconds`). Until step 2 (factory) lands, a `MASSIVE_API_KEY` in `.env` selects a provider that shows no prices.
3. **Until the factory is rewritten**, keep `MASSIVE_API_KEY` empty in `.env` for local runs.
4. Add the conformance, concurrency and SSE tests from §5 and §6 alongside the rewrite, using real model objects rather than unspecced mocks.
5. Run `ruff format` on `tests/`, and run CI on Python 3.12 to match the Docker image.
6. After the rewrite, update `backend/CLAUDE.md` "Market Data API", `MARKET_DATA_SUMMARY.md` (it still says "selects Massive based on `MASSIVE_API_KEY`" and "73 tests") and `market_data_demo.py`, then re-run this review against PLAN §12's market-data test list.

---

## 8. Resolution (2026-12-01, branch `feat/market-data-v2`)

`MARKET_DATA_DESIGN.md` §16 steps 1–13 are implemented. Results: **232 tests pass** on Python 3.13 and 3.12, line coverage is **97%** (`stream.py` 94%, up from 33%), and `ruff check` / `ruff format --check` are clean. Step 14 (manual smoke test) was run against live Yahoo during the post-market session: REST validation and the WebSocket stream both worked, including `BRK.B`.

| Finding | Fix | Regression test |
|---|---|---|
| §3 items 1–8 | New `yahoo_client.py`, `yahoo_stream.py`, `yahoo_quotes.py`, `market_hours.py`, `status.py`, `symbols.py`, `errors.py`, `live_seeds.py`; rewritten `cache.py`, `models.py`, `interface.py`, `factory.py`, `stream.py`; Massive adapted | `test_yahoo_*`, `test_market_hours`, `test_status`, `test_cache`, `test_factory`, `test_stream` |
| §4.1 Massive `last_trade.timestamp` | `quote_from_snapshot` + magnitude-aware `to_unix_seconds`; Starter-plan fallback to minute/day bars | `test_massive.py::test_regression_real_last_trade_is_parsed`, all with `TickerSnapshot.from_dict` |
| §4.2 shared SSE router | Router created per call | `test_stream.py::test_router_is_created_per_call`, `test_endpoint_streams_from_its_own_cache` |
| §4.3 ghost ticker after remove | `cache.update()` rejects untracked tickers; the poller skips tickers no longer desired | `test_massive.py::test_removed_during_poll_is_not_resurrected`, `test_conformance.py` |
| §4.4 removal not bumping version | `untrack()` bumps `version` | `test_cache.py::test_untrack_bumps_version`, `test_stream.py::test_removal_is_sent_promptly` |
| §4.5 precision / zero / NaN | No cent rounding (simulator 4 dp); `valid_price()` rejects ≤0/NaN/∞; `timestamp is None` semantics; `None` for unknown percentages; `allow_nan=False` | `test_cache.py::test_invalid_prices_rejected`, `test_precision_preserved`, `test_zero_source_timestamp_is_not_replaced` |
| §4.6 Massive startup / stop / list sharing | First poll runs inside the task; 5s client timeouts with `retries=1`; `wait_for`; cancelling abandons in-flight results; tickers copied | `test_massive.py::test_start_does_not_block_on_network`, `test_stop_during_poll_writes_nothing`, `test_worker_thread_gets_a_copy_of_tickers` |
| §4.7 provider inconsistencies | Canonicalisation in `normalize_ticker` (lookups too); `add_ticker` valid before `start()` for every provider; second `start()` raises | `test_conformance.py::test_contract` (all three providers) |
| §4.8 simulator robustness | `LinAlgError` fallback; injected `np.random.Generator` | `test_simulator.py::test_cholesky_falls_back_on_non_pd_matrix`, `test_seeded_rng_is_deterministic` |
| §5 test quality | Real model objects; SSE, conformance and concurrency tests; `tests/conftest.py` sets `SIMULATOR_LIVE_SEEDS=false`, `LLM_MOCK=true`; formatting fixed | — |
| §7.6 docs | `backend/CLAUDE.md`, `backend/README.md`, `MARKET_DATA_SUMMARY.md`, `market_data_demo.py` updated | demo run headless |

**Deviations from `MARKET_DATA_DESIGN.md`** (all small, all within PLAN.md):

- **Massive error classification:** `massive`'s `BadResponse` message is the response body (`{"status":"NOT_AUTHORIZED",...}`), not the HTTP status. `_classify()` matches the status words as well as codes, instead of the design's digits-only regex.
- **Simulator timestamps** are made strictly increasing, so two ticks within one clock reading are never treated as "not newer" by `update()`.
- **`stop()`** sets the provider status to `disconnected` for every provider, and **`start()`** raises `RuntimeError` if called twice.
- **Lookups** normalise their input with `normalize_ticker` (so `"pypl"` → `PYPL`, and bad grammar raises `InvalidTickerError`).
- **Testability hooks:** `YahooDataSource` accepts `heartbeat_every`, `watchdog_every`, `repair_every` and `sleep`, and exposes `watchdog_tick()`. `SimulatorDataSource` exposes `step_once()`.
- **Dependencies:** `yfinance>=0.2.54,<2` (resolved to 1.8.0), `holidays`, `websockets`; `httpx` added to the dev extra for `TestClient`.
