# FinAlly Backend

FastAPI backend for the FinAlly AI Trading Workstation.

## Structure

- `app/` - Application code
  - `market/` - Market data subsystem (see `planning/MARKET_DATA_DESIGN.md`)
    - `factory.py` - `create_market_data()`: provider selection on `MARKET_DATA_PROVIDER`
    - `cache.py` - Thread-safe price cache: membership, coverage generations, provider status
    - `status.py` - Pure freshness rules (pending / live / stale), daily change, rounding
    - `models.py` - `Quote`, `QuoteView`, `LookupResult`, enums, `MAX_TRACKED_TICKERS`
    - `market_hours.py` - Offline NYSE calendar, sessions, early closes
    - `interface.py` - `MarketDataSource` and `SymbolLookup` contracts
    - `simulator.py` - GBM simulator, data source and lookup; `live_seeds.py` - Yahoo seeding
    - `yahoo_client.py` / `yahoo_stream.py` / `yahoo_quotes.py` - Yahoo WebSocket + REST provider
    - `massive_client.py` - Massive (Polygon.io) poller and lookup (paid plans only)
    - `stream.py` - SSE endpoint (full snapshots, 5s heartbeat)
    - `symbols.py`, `errors.py`, `seed_prices.py` - Ticker grammar, error types, seed data

- `tests/` - Unit and integration tests
  - `market/` - Market data tests

## Running Tests

```bash
# Install dependencies, including test/lint tools (dev is an optional extra)
uv sync --extra dev

# Run all tests
uv run --extra dev pytest

# Run with coverage
uv run --extra dev pytest --cov=app --cov-report=html

# Run specific test file
uv run --extra dev pytest tests/market/test_simulator.py

# Run with verbose output
uv run --extra dev pytest -v
```

## Environment Variables

Variables live in `.env` at the **project root** (gitignored; copy from `.env.example`). See `planning/PLAN.md` §5 for the full list and behaviour.

- `OPENROUTER_API_KEY` - Required for LLM chat (not needed when `LLM_MOCK=true`).
- `MARKET_DATA_PROVIDER` - `simulator` (default), `yahoo` or `massive`. Unknown values stop startup. A `MASSIVE_API_KEY` alone never selects Massive.
- `SIMULATOR_LIVE_SEEDS` - Seed simulator prices from Yahoo (default `true`; `false` for offline/deterministic runs).
- `MASSIVE_API_KEY` - Required only for `MARKET_DATA_PROVIDER=massive`.
- `LLM_MOCK` - `true` returns deterministic mock LLM responses.
- `DB_PATH` - SQLite file; default `db/finally.db` under the repository root.

### Loading `.env` locally

Per PLAN.md §5, the server loads the root `.env` itself with `python-dotenv` (`override=False`, so shell variables win), so no flag is needed:

```bash
uv run uvicorn app.main:app --reload --port 8000   # once app/main.py exists
```

Only `app/main.py` loads it; tests and library modules don't. In Docker, the file is passed with `docker run --env-file .env`. For other scripts, `uv run --env-file ../.env <script>` works as an alternative.

## Demo

```bash
uv run market_data_demo.py                              # Simulated prices (no .env needed)
MARKET_DATA_PROVIDER=yahoo uv run market_data_demo.py   # Real prices from Yahoo
```

## Development

```bash
# Install dependencies
uv sync --extra dev

# Run linter
uv run --extra dev ruff check .

# Format code
uv run --extra dev ruff format .
```
