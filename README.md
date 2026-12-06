# FinAlly — AI Trading Workstation

An AI-powered trading workstation: live market data, a simulated $10k portfolio, and an LLM chat assistant that can analyze positions and execute trades in natural language. Bloomberg-terminal look, single Docker container.

Built entirely by coding agents as the capstone project for an agentic AI coding course. The full specification is in [`planning/PLAN.md`](planning/PLAN.md).

## Features

- Live prices over SSE with green/red flash animations and sparklines
- Market orders with instant fills, fractional shares, $1 minimum trade
- Portfolio heatmap, P&L chart and positions table
- AI chat (LiteLLM → OpenRouter → Cerebras) that trades and manages the watchlist
- Data freshness at a glance: provider, connection state and market session

## Architecture

| Layer | Choice |
|---|---|
| Frontend | Next.js + TypeScript + Tailwind, static export |
| Backend | FastAPI (Python 3.12, `uv`), SSE streaming |
| Database | SQLite, auto-initialized and seeded at startup |
| Market data | `simulator` (default, GBM) · `yahoo` (free real data) · `massive` (paid plans) |
| Deployment | One container, one port (8000) |

## Quick Start

Requirements: [Docker](https://www.docker.com/products/docker-desktop/) (Desktop on macOS/Windows, Engine on Linux).

```bash
cp .env.example .env          # Windows: Copy-Item .env.example .env
# set OPENROUTER_API_KEY (or LLM_MOCK=true to run without one)
```

**Start** (builds the image, starts the container, waits for it and opens the browser):

```bash
./scripts/start_mac.sh                 # macOS / Linux
.\scripts\start_windows.ps1             # Windows PowerShell
```

If `.env` is missing, the start script creates it from `.env.example` and prints a warning. The scripts are safe to re-run: each run rebuilds the image (fast thanks to layer caching) and replaces the running container.

**Stop** (your portfolio is kept in the `finally-data` volume):

```bash
./scripts/stop_mac.sh                  # macOS / Linux
.\scripts\stop_windows.ps1              # Windows PowerShell
```

If PowerShell blocks the scripts, run them with `powershell -ExecutionPolicy Bypass -File .\scripts\start_windows.ps1`.

**Plain Docker** (open the URL from the logs yourself):

```bash
docker build -t finally .
docker run -d --name finally -v finally-data:/app/db -p 8000:8000 --env-file .env finally
```

Then open http://localhost:8000. To start over with an empty database, stop the app and run `docker volume rm finally-data` (or use the Reset button in the app, which keeps your watchlist).

**Backend development**:

```bash
cd backend
uv sync                       # includes the dev group
uv run pytest                 # run tests
uv run market_data_demo.py    # live terminal dashboard of simulated prices
```

**E2E tests** run from the host against a throwaway container (`finally-e2e`, mock LLM, offline simulator, fresh database each start):

```bash
./scripts/e2e_container.sh start       # build + start on port 8000 (E2E_PORT to change)
cd test && npx playwright test
./scripts/e2e_container.sh stop
```

## Configuration

Set in `.env` at the project root; full behaviour in [PLAN.md §5](planning/PLAN.md#5-environment-variables).

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | — | AI chat; the app still starts without it |
| `MARKET_DATA_PROVIDER` | `simulator` | `simulator`, `yahoo` or `massive` |
| `SIMULATOR_LIVE_SEEDS` | `true` | Seed simulator prices from Yahoo |
| `MASSIVE_API_KEY` | — | Required only for `massive` |
| `LLM_MOCK` | `false` | Deterministic mock chat responses (tests) |
| `DB_PATH` | `db/finally.db` | SQLite file location |

## Project Layout

```
backend/     FastAPI uv project (market data, API, DB, LLM)
frontend/    Next.js static export
planning/    Specification and agent contracts
scripts/     Start/stop helpers for Docker (and the E2E container)
test/        Playwright E2E tests
db/          Local SQLite location (gitignored)
```

## License

[MIT](LICENSE)
