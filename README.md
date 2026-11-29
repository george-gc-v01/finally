# FinAlly — AI Trading Workstation

An AI-powered trading workstation: live market data, a simulated $10k portfolio, and an LLM chat assistant that can analyze positions and execute trades in natural language. Bloomberg-terminal look, single Docker container.

Built entirely by coding agents as the capstone project for an agentic AI coding course. The full specification is in [`planning/PLAN.md`](planning/PLAN.md).

> **Status:** the market data subsystem (simulator + Massive) is complete — see [`planning/MARKET_DATA_SUMMARY.md`](planning/MARKET_DATA_SUMMARY.md). The Yahoo provider, portfolio/chat API, frontend, Docker image and start scripts are still in development.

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

```bash
cp .env.example .env          # Windows: Copy-Item .env.example .env
# set OPENROUTER_API_KEY (or LLM_MOCK=true to run without one)
```

**Docker** (once the Dockerfile lands):

```bash
./scripts/start_mac.sh        # Windows: .\scripts\start_windows.ps1
# or manually:
docker build -t finally .
docker run -v finally-data:/app/db -p 8000:8000 --env-file .env finally
```

Then open http://localhost:8000.

**Backend development** (works today):

```bash
cd backend
uv sync --extra dev
uv run --extra dev pytest     # run tests
uv run market_data_demo.py    # live terminal dashboard of simulated prices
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
scripts/     Start/stop helpers for Docker
test/        Playwright E2E tests
db/          Local SQLite location (gitignored)
```

## License

[MIT](LICENSE)
