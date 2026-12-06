# Backend — Developer Guide

## Project Setup

```bash
cd backend
uv sync               # installs runtime deps + the [dependency-groups] dev group (pytest, ruff, httpx, ...)
uv sync --no-dev      # runtime only (Docker)
```

WSL note: `backend/.venv` may be a Windows venv. Use a Linux env outside the repo instead of letting Linux `uv` replace it: `export UV_PROJECT_ENVIRONMENT=$HOME/.venvs/finally-backend UV_LINK_MODE=copy`.

Environment variables come from `.env` at the project root (PLAN.md §5):

- **Local dev:** `app/main.py` calls `load_dotenv(<repo root>/.env, override=False)` once at import, with the path resolved from the code's location (not the working dir). A missing file is silently ignored; shell variables win over the file.
- **Load it only there.** Market modules, other library code and tests must not load `.env`. `tests/conftest.py` sets every relevant variable explicitly (e.g. `SIMULATOR_LIVE_SEEDS=false`, `LLM_MOCK=true`, empty `MASSIVE_API_KEY`) and blocks non-loopback sockets, so tests never hit the network.
- **Docker:** passed with `docker run --env-file .env`; the image contains no `.env`, so `load_dotenv` is a no-op.

Run the server:

```bash
uv run uvicorn app.main:app --reload --port 8000
```

## Layout

- `app/main.py` — `create_app()` + lifespan (DB init → provider → coordinator startup → chat service → 30 s snapshot task). The API is a FastAPI sub-app mounted at `/api` (`app/api/`); static files from `static/` (or `STATIC_DIR`) are mounted last.
- `app/errors.py` — `ApiError` and the §8 error envelope handlers (404/405 with `Allow`).
- `app/coordinator.py` — tracking coordinator (lock, reconciliation, `portfolio_epoch`).
- `app/portfolio/` — trade rules, Decimal valuation, snapshots (`service.py` is the public API).
- `app/market/` — providers and the price cache (below).
- Contracts for other modules: `planning/BACKEND_INTERFACES.md`.

## Market Data API

```python
from app.market import PriceCache, create_market_provider, LookupResult
```

- **`create_market_provider(cache)`** — switches on `MARKET_DATA_PROVIDER` (`simulator` default, `yahoo`, `massive`); returns `MarketProvider(source, lookup)`. Unknown values and `massive` without `MASSIVE_API_KEY` raise `MarketConfigError`. No fallback.
- **`MarketDataSource`** — `start / stop / add_ticker(ticker, lookup=None) / remove_ticker / get_tickers`. Providers only write prices for tracked tickers; `remove_ticker` does not touch the cache.
- **`SymbolLookup.lookup(tickers)`** — side-effect-free validation + provisional quotes; raises `ProviderUnavailableError` on transport failure.
- **`PriceCache`** — `track/untrack` (reconciliation only), `update(...)`, `apply_refresh(LookupResult)`, `set_provider_status(...)`, `serialize(ticker)`, `usable_price(ticker)` (live only), `snapshot()` (full SSE payload). Status (`pending|live|stale`), `age_seconds` and baseline readiness are computed at serialization.
- `market_hours.py` — America/New_York sessions, offline NYSE calendar, early closes.
- `yahoo.py` / `yahoo_rest.py` — Yahoo websocket provider (own reconnect loop, heartbeat, degraded detection, baseline catch-up) and the batched REST quote lookup.
- `stream.py` — `GET /api/stream/prices`: `retry: 1000`, then full snapshots on change (500 ms poll) and at least every 5 s.

## Running Tests

```bash
uv run pytest -v                 # All tests
uv run pytest --cov=app          # With coverage
uv run ruff check app/ tests/    # Lint
```

## Demo

```bash
uv run market_data_demo.py   # Live terminal dashboard with simulated prices
```
