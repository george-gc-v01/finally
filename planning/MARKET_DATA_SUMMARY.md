# Market Data Backend — Summary

**Status:** Complete for PLAN.md §6 "Required Changes to the Market Module" (items 1–8), implemented from `MARKET_DATA_DESIGN.md`. All defects from `MARKET_DATA_REVIEW.md` (2026-12-01) are fixed and covered by regression tests. **232 tests pass** (Python 3.12 and 3.13), 97% line coverage, `ruff check` and `ruff format --check` are clean.

Not part of this module (owned by the portfolio/API layer, see design §13): the tracking coordinator and reconciliation, trade execution, valuation/snapshots, HTTP error envelopes, `app/main.py` lifespan.

## Architecture

```
env ──► create_market_data() ──► MarketData(cache, source, lookup, calendar)

MarketDataSource (lifecycle)            SymbolLookup (side-effect free)
├── SimulatorDataSource  GBM, 500ms     ├── SimulatorLookup
├── YahooDataSource      WS + REST      ├── YahooLookup   (v7 quote: quoteType / US market)
└── MassiveDataSource    REST poll      └── MassiveLookup (ticker details + snapshot)
            │ update / status                    │ LookupResult (request-local)
            ▼                                    ▼
PriceCache: Quote per tracked ticker, provider status, coverage generation, version
            │  status.py (pure)  ◄── MarketCalendar (NyseCalendar / AlwaysOpenCalendar)
            ├──► /api/stream/prices  (SSE full snapshots, 500ms check, 5s heartbeat)
            ├──► watchlist / portfolio valuation (QuoteView)
            └──► trade eligibility (PriceStatus.LIVE only)

Tracking coordinator (portfolio layer) ── reconcile ──► cache.track/untrack, source.add/remove_ticker
```

## Modules (`backend/app/market/`)

| File | Purpose |
|---|---|
| `factory.py` | `create_market_data(env)`: `MARKET_DATA_PROVIDER` = simulator (default) / yahoo / massive; `MarketConfigError` on unknown values or `massive` without a key; no fallback |
| `cache.py` | `PriceCache`: membership (`track`/`untrack`), `update()` rules (rejects untracked, ≤0, NaN, obsolete generations; never overwrites newer quotes), dated baselines, provider status, degraded detection, coverage generations, `view`/`views`/`snapshot`/`evaluate` |
| `status.py` | Pure `compute_status` (pending / live / stale), `daily_change`, half-up 4 dp rounding |
| `models.py` | `Quote`, `QuoteView`, `LookupResult`, `LookupBatch`, `MarketState`, enums, `MAX_TRACKED_TICKERS = 50` |
| `market_hours.py` | Offline NYSE calendar (`holidays`), sessions pre/regular/post, 13:00 early closes, trading dates rolling at 04:00 ET |
| `interface.py` | `MarketDataSource`, `SymbolLookup`, `install_lookup`, `cancel_tasks` |
| `symbols.py`, `errors.py` | `normalize_ticker` (grammar, `BRK-B`→`BRK.B`), Yahoo mapping; `InvalidTickerError` (422), `UnknownSymbolError` (404), `ProviderUnavailableError` (503), `MarketConfigError` |
| `simulator.py`, `live_seeds.py`, `seed_prices.py` | GBM with Cholesky correlation, injectable RNG, 4 dp; live Yahoo seeds with static/random fallback; daily simulated baseline |
| `yahoo_client.py` | Provider-owned WebSocket loop (new socket per connect, 15s re-subscribe heartbeat, backoff 1s→60s with jitter), REST refreshes, watchdog (degraded 60s regular / 10 min pre-post, suspend detection, 04:00 rollover, minute repair) |
| `yahoo_stream.py`, `yahoo_quotes.py` | Protobuf frame decoding (ms time, missing fields = unknown); batched v7 REST quotes with 5s timeout |
| `massive_client.py` | Massive poller and lookup: real `TickerSnapshot` parsing (lastTrade ns → minute bar → day bar), `prevDay.c`, auth vs transient failures |
| `stream.py` | `create_stream_router(cache)` (new router per call) and the testable `sse_events()` generator |

## Verified against live services (2026-12-01, post-market session)

- Yahoo REST: AAPL/SPY/BRK.B accepted, BTC-USD rejected as `CRYPTOCURRENCY`, unknown symbol absent.
- Yahoo WebSocket: connected, streamed post-market trades for 5 tickers including `BRK.B`, all `live` with `ready` baselines.

## Test Suite

| Module | Covers |
|---|---|
| `test_market_hours.py` | Design §4.2 table, holidays, early closes (2026-11-27), session starts |
| `test_status.py`, `test_cache.py` | Decision table, update rules, baselines, coverage gaps, degraded thresholds, closed-market evidence, snapshot shape |
| `test_simulator.py`, `test_simulator_source.py` | GBM statistics and correlation, Cholesky fallback, live seeds and fallback, rollover, seeded adds |
| `test_yahoo_stream.py`, `test_yahoo_quotes.py`, `test_yahoo_source.py` | Frame parsing, REST classification/timeouts, reconnect after error / clean close / heartbeat failure, backoff, resubscription, recovery, late REST, rollover retries |
| `test_massive.py` | Real `TickerSnapshot.from_dict` parsing, remove/stop during an in-flight poll, auth vs transient failures, lookup classification |
| `test_lookups.py`, `test_conformance.py` | Lookup adapters (unknown / 503 / no price), provisional eligibility; identical lifecycle contract across all three providers |
| `test_stream.py`, `test_factory.py`, `test_symbols.py`, `test_models.py` | SSE heartbeat/pending/empty/removal/per-app routers; provider selection; ticker grammar; serialization shapes |

```bash
cd backend
uv run --extra dev pytest --cov=app
uv run market_data_demo.py                              # simulator dashboard
MARKET_DATA_PROVIDER=yahoo uv run market_data_demo.py   # real prices
```

## Usage for Downstream Code

See `backend/CLAUDE.md` "Market Data API" for the caller rules and a lifespan sketch, and `MARKET_DATA_DESIGN.md` §13 for the coordinator, watchlist-add, trade-eligibility and valuation patterns.
