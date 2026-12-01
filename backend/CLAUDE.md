# Backend — Developer Guide

## Project Setup

```bash
cd backend
uv sync --extra dev   # Install all dependencies including test/lint tools
```

Environment variables come from `.env` at the project root (PLAN.md §5):

- **Local dev:** `app/main.py` calls `load_dotenv(<repo root>/.env, override=False)` once at import, with the path resolved from the code's location (not the working dir). A missing file is silently ignored; shell variables win over the file. Add `python-dotenv` as a dependency when creating `app/main.py`.
- **Load it only there.** Market modules, other library code and tests must not load `.env`. `tests/conftest.py` sets test values explicitly (e.g. `SIMULATOR_LIVE_SEEDS=false`, `LLM_MOCK=true`) so tests never hit the network.
- **Docker:** passed with `docker run --env-file .env`; the image contains no `.env`, so `load_dotenv` is a no-op.

Run the server (once `app/main.py` exists):

```bash
uv run uvicorn app.main:app --reload --port 8000
```

## Market Data API

The market data subsystem lives in `app/market/` (design: `planning/MARKET_DATA_DESIGN.md`). Import from the package, not submodules:

```python
from app.market import (
    create_market_data, MarketData, PriceCache, normalize_ticker, create_stream_router,
    PriceStatus, ProviderStatus, LookupResult, MAX_TRACKED_TICKERS,
    InvalidTickerError, UnknownSymbolError, ProviderUnavailableError, MarketConfigError,
)
```

### Provider selection

`create_market_data(env=os.environ) -> MarketData(cache, source, lookup, calendar)` switches on `MARKET_DATA_PROVIDER`: unset/`simulator` (default), `yahoo`, or `massive` (requires `MASSIVE_API_KEY`). An unknown value or `massive` without a key raises `MarketConfigError`, so startup must fail. A `MASSIVE_API_KEY` alone never selects Massive. `SIMULATOR_LIVE_SEEDS` (default true) seeds the simulator from Yahoo.

### Rules for callers

- **Membership is the database's.** Tracked = watchlist ∪ open positions. Only reconciliation (in the tracking coordinator, after the DB commit) calls `cache.track(t)` / `cache.untrack(t)` and `source.add_ticker(t, seed=...)` / `source.remove_ticker(t)`. Providers only write prices, and `cache.update()` rejects untracked tickers.
- **Canonicalise first.** `normalize_ticker(raw)` (trim, upper, `BRK-B`→`BRK.B`, grammar check → `InvalidTickerError`, i.e. 422). Everything downstream uses canonical tickers.
- **Read through views.** `cache.view(t)` / `cache.views()` return `QuoteView` with `status` (`pending|live|stale`), `age_seconds`, `daily_change_percent` (`None` while `baseline_status` is pending), computed at read time. `view.to_watchlist_dict()` is the `GET /api/watchlist` item shape. Prices keep quote precision (no cent rounding); unknown is `None`, never 0.
- **Trading/valuation eligibility:** only `PriceStatus.LIVE` prices may fill a trade, value a snapshot, or count as complete valuation.
- **Lookups are side-effect free:** `await md.lookup.lookup([t])` → `LookupBatch(found, unknown)`. `t in batch.unknown` → 404 `unknown_symbol`; `ProviderUnavailableError` → 503; a found result with `price is None` → 409 when trading. Judge a provisional quote with `cache.evaluate(result.as_quote())`, and pass the result to `source.add_ticker(t, seed=result)` after commit, so the symbol is not looked up twice.
- Cap: `MAX_TRACKED_TICKERS = 50` for every provider (enforced by the coordinator).

### Lifespan sketch

```python
md = create_market_data()                       # MarketConfigError → fail startup
tracked = list(dict.fromkeys(watchlist + positions))
for t in tracked:
    md.cache.track(t)                           # pending entries first
await md.source.start(tracked)                  # returns promptly, never raises for network
app.include_router(create_stream_router(md.cache))   # GET /api/stream/prices, before static mount
...
await md.source.stop()
```

### SSE

`GET /api/stream/prices` sends `retry: 1000`, then full snapshots `{"provider": {name, status}, "market": {state, session}, "prices": {TICKER: {...}}}` on any change (checked every 500ms) and at least every 5s. Every tracked ticker is present (pending ones with `price: null`); an empty set sends `"prices": {}`.

### Seed Data

Default tickers: AAPL, GOOGL, MSFT, AMZN, TSLA, NVDA, META, JPM, V, NFLX. Static seed prices and per-ticker volatility/drift params are in `app/market/seed_prices.py`.

## Running Tests

```bash
uv run --extra dev pytest -v              # All tests
uv run --extra dev pytest --cov=app       # With coverage
uv run --extra dev ruff check app/ tests/ # Lint
```

## Demo

```bash
uv run market_data_demo.py                              # Live dashboard, simulator
MARKET_DATA_PROVIDER=yahoo uv run market_data_demo.py   # Real prices (network)
```
