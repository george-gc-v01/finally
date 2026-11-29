# FinAlly — AI Trading Workstation

## Project Specification

## 1. Vision

FinAlly (Finance Ally) is a visually stunning AI-powered trading workstation that streams live market data, lets users trade a simulated portfolio, and integrates an LLM chat assistant that can analyze positions and execute trades on the user's behalf. It looks and feels like a modern Bloomberg terminal with an AI copilot.

This is the capstone project for an agentic AI coding course. It is built entirely by Coding Agents demonstrating how orchestrated AI agents can produce a production-quality full-stack application. Agents interact through files in `planning/`.

## 2. User Experience

### First Launch

The user runs the provided start script (`scripts/start_mac.sh` or `scripts/start_windows.ps1`). It builds and starts the container, prints `http://localhost:8000`, and opens that URL in the default browser. (Starting the container with a plain `docker run` command also works; it prints the URL in its startup logs, and the user opens it manually.) No login, no signup. They immediately see:

- A watchlist of 10 default tickers with live-updating prices in a grid
- $10,000 in virtual cash
- A dark, data-rich trading terminal aesthetic
- An AI chat panel ready to assist

### What the User Can Do

- **Watch prices stream** — prices flash green (uptick) or red (downtick) with subtle CSS animations that fade
- **See data freshness** — the active data provider, connection state and market state (open / closed) are always visible; prices that are stale show their age, and tickers still waiting for a first price show a placeholder
- **View sparkline mini-charts** — price action beside each ticker in the watchlist, accumulated on the frontend from the SSE stream since page load (sparklines fill in progressively)
- **Click a ticker** to see a larger detailed chart in the main chart area (also accumulated since page load — there is no historical price endpoint)
- **Buy and sell shares** — market orders only, instant fill at the current price, no fees, no confirmation dialog. Fractional shares are supported (5 decimal places); every trade must be worth at least $1. Outside market hours, trades fill at the last session price (see §8 Trade Rules)
- **Trade any supported ticker** — typing a ticker that isn't on the watchlist into the trade bar still works; the backend starts tracking its price automatically
- **Monitor their portfolio** — a heatmap (treemap) showing positions sized by weight and colored by P&L, plus a P&L chart tracking total portfolio value over time
- **View a positions table** — ticker, quantity, average cost, current price, unrealized P&L, and P&L % (versus average cost)
- **Chat with the AI assistant** — ask about their portfolio, get analysis, and have the AI execute trades and manage the watchlist through natural language
- **Manage the watchlist** — add/remove tickers manually or via the AI chat
- **Reset the portfolio** — back to $10,000 cash with no positions

### Visual Design

- **Dark theme**: backgrounds around `#0d1117` or `#1a1a2e`, muted gray borders, no pure black
- **Price flash animations**: brief green/red background highlight on price change, fading over ~500ms via CSS transitions
- **Status area** in the header: a colored connection dot (green = connected, yellow = reconnecting or degraded, red = disconnected), the provider name (Simulator / Yahoo / Massive), and a market badge ("Market open", "Pre-market", "After hours", "Market closed")
- **Professional, data-dense layout**: inspired by Bloomberg/trading terminals — every pixel earns its place
- **Responsive but desktop-first**: optimized for wide screens, functional on tablet

### Color Scheme
- Accent Yellow: `#ecad0a`
- Blue Primary: `#209dd7`
- Purple Secondary: `#753991` (submit buttons)

## 3. Architecture Overview

### Single Container, Single Port

```
┌─────────────────────────────────────────────────┐
│  Docker Container (port 8000)                   │
│                                                 │
│  FastAPI (Python/uv)                            │
│  ├── /api/*          REST endpoints             │
│  ├── /api/stream/*   SSE streaming              │
│  └── /*              Static file serving         │
│                      (Next.js export)            │
│                                                 │
│  SQLite database (volume-mounted)               │
│  Background tasks: market data provider         │
│                    (simulator / Yahoo stream),   │
│                    portfolio snapshots (30s)     │
└─────────────────────────────────────────────────┘
```

- **Frontend**: Next.js with TypeScript, built as a static export (`output: 'export'`), served by FastAPI as static files
- **Backend**: FastAPI (Python), managed as a `uv` project
- **Database**: SQLite, single file (default `db/finally.db`), volume-mounted for persistence
- **Real-time data**: Server-Sent Events (SSE) to the browser — simpler than WebSockets, one-way server→client push, works everywhere. (Upstream, the Yahoo provider ingests prices over a WebSocket; this is independent of the browser connection.)
- **AI integration**: LiteLLM → OpenRouter (Cerebras for fast inference), with structured outputs for trade execution
- **Market data**: selected by `MARKET_DATA_PROVIDER` — `simulator` (default), `yahoo` (recommended real data, free), or `massive` (paid Massive plans only)

### Why These Choices

| Decision | Rationale |
|---|---|
| SSE over WebSockets | One-way push is all we need; simpler, no bidirectional complexity, universal browser support |
| Static Next.js export | Single origin, no CORS issues, one port, one container, simple deployment |
| SQLite over Postgres | No auth = no multi-user = no need for a database server; self-contained, zero config |
| Single Docker container | Students run one command; no docker-compose, no service orchestration |
| uv for Python | Fast, modern Python project management; reproducible lockfile; what students should learn |
| Market orders only | Eliminates order book, limit order logic, partial fills — dramatically simpler portfolio math |
| Yahoo as the real-data provider | Free, streams in near real time including extended hours, carries previous close; Massive's free Basic plan has no live snapshots |

---

## 4. Directory Structure

```
finally/
├── frontend/                 # Next.js TypeScript project (static export)
├── backend/                  # FastAPI uv project (Python)
│   └── app/db/               # Schema definitions, seed data, init logic
├── planning/                 # Project-wide documentation for agents
│   ├── PLAN.md               # This document
│   └── ...                   # Additional agent reference docs
├── scripts/
│   ├── start_mac.sh          # Build + launch container + open browser (macOS/Linux)
│   ├── stop_mac.sh           # Stop Docker container (macOS/Linux)
│   ├── start_windows.ps1     # Build + launch container + open browser (Windows PowerShell)
│   └── stop_windows.ps1      # Stop Docker container (Windows PowerShell)
├── test/                     # Playwright E2E tests (run from the host against the container)
├── db/                       # Volume mount target (SQLite file lives here at runtime)
│   └── .gitkeep              # Directory exists in repo; finally.db is gitignored
├── Dockerfile                # Multi-stage build (Node → Python)
├── .env                      # Environment variables (gitignored, .env.example committed)
└── .gitignore
```

There is no `docker-compose.yml`; the start scripts are the supported way to launch the app.

### Key Boundaries

- **`frontend/`** is a self-contained Next.js project. It knows nothing about Python. It talks to the backend via `/api/*` endpoints and `/api/stream/*` SSE endpoints. Internal structure is up to the Frontend Engineer agent.
- **`backend/`** is a self-contained uv project with its own `pyproject.toml`. It owns all server logic including database initialization, schema, seed data, API routes, SSE streaming, market data, and LLM integration. Internal structure is up to the Backend/Market Data agents.
- **`backend/app/db/`** contains schema SQL definitions and seed logic (inside the `app` package, so it is part of the installed backend). The backend initializes the database **at startup** (in the FastAPI lifespan) — see §7.
- **`db/`** at the top level is the default database location for **local development** (`db/finally.db`, gitignored). In Docker, the database lives at `/app/db/finally.db` on the named volume `finally-data` (§11); the project's `db/` folder is not mounted.
- **`planning/`** contains project-wide documentation, including this plan. All agents reference files here as the shared contract.
- **`test/`** contains the Playwright E2E project. Unit tests live within `frontend/` and `backend/` respectively, following each framework's conventions.
- **`scripts/`** contains start/stop scripts that wrap Docker commands.

---

## 5. Environment Variables

```bash
# Required: OpenRouter API key for LLM chat functionality
OPENROUTER_API_KEY=your-openrouter-api-key-here

# Optional: market data provider — simulator (default) | yahoo | massive
#   yahoo   = free real data (recommended for real prices)
#   massive = only for paid Massive plans with live snapshots
MARKET_DATA_PROVIDER=simulator

# Optional: seed the simulator's starting prices from Yahoo's latest prices
# (default true; set false for deterministic tests or offline use)
SIMULATOR_LIVE_SEEDS=true

# Optional: Massive (Polygon.io) API key. Used only by, and required for, MARKET_DATA_PROVIDER=massive
MASSIVE_API_KEY=

# Optional: Set to "true" for deterministic mock LLM responses (testing)
LLM_MOCK=false

# Optional: SQLite file location (default: db/finally.db under the repository root,
# resolved from the code's location, not the working dir; the Docker image sets it to /app/db/finally.db)
DB_PATH=
```

### Behavior

- `MARKET_DATA_PROVIDER` selects exactly one provider; if absent or empty, the simulator is used. An unrecognized value stops startup with a clear error.
- `MARKET_DATA_PROVIDER=massive` without `MASSIVE_API_KEY` stops startup with a clear error ("MASSIVE_API_KEY is required for the massive provider"). The presence of `MASSIVE_API_KEY` alone **never** selects Massive.
- A selected real provider **never** silently falls back to simulated prices. If Yahoo is unreachable at startup, the app still starts, reports `disconnected`, and keeps retrying (§6).
- If `LLM_MOCK=true` → backend returns deterministic mock LLM responses (for E2E tests; see §9)
- **In Docker**, variables come from `docker run --env-file .env`; no `.env` file exists inside the image.
- **In local dev**, the backend loads `.env` from the project root with `python-dotenv` if it exists, and silently continues if it doesn't.
- A missing `OPENROUTER_API_KEY` must not stop the app from starting; chat returns a friendly error message instead (see §9).
- `.env.example` shows `MARKET_DATA_PROVIDER=yahoo` as the recommended setting for real prices.

---

## 6. Market Data

### One Interface, Three Providers

All providers implement the existing `MarketDataSource` interface (`start / stop / add_ticker / remove_ticker / get_tickers`) and write to the shared `PriceCache`. The browser SSE connection is the same regardless of provider; all downstream code is provider-agnostic. *(The simulator and Massive providers already exist — see `planning/MARKET_DATA_SUMMARY.md`. The Yahoo provider and the extensions below are new work; see "Required Changes to the Market Module".)*

| | Simulator | Yahoo (`yahoo`) | Massive (`massive`) |
|---|---|---|---|
| **Role** | Default; tests, offline, demos | **The project's real-data provider** | Paid plans only; not extended by this project |
| **Transport** | In-process GBM | One shared `yfinance.AsyncWebSocket` connection, plus batched yfinance REST lookups for seeding/validation | REST polling of the all-tickers snapshot endpoint |
| **Freshness** | Every ~500ms | Pushed as trades happen (≈ real time), during pre-market, regular and after-hours sessions | Poll interval (15s default) |
| **Batching** | n/a | All tracked symbols on one connection; one batched REST call per reconciliation | One request for all tracked tickers |
| **Limits / budget** | None | No published limits (unofficial API; personal use; may throttle or change). REST for validation/seeding, coverage recovery and daily-baseline refresh/retries; no continuous price polling | Basic (free) plan: 5 requests/min, end-of-day and reference data only, **no live snapshots** — the `massive` provider does not work on Basic |
| **Previous close** | Seed price | REST seed; updated from stream messages when present and non-zero | Snapshot `prevDay.c` |

All providers share a cap of **50 tracked tickers** (one constant; see Tracked Tickers below).

**Massive is used only by the `massive` provider.** The existing `MassiveDataSource` stays in the codebase but gets no new features. It does get the minimal adaptation the shared changes require, and that work is in scope: populate `previous_close` (`prevDay.c`) and `source_timestamp`, report provider status, and support pending entries.

### Simulator

- Generates prices using geometric Brownian motion (GBM) with configurable drift and volatility per ticker
- Updates at ~500ms intervals
- Correlated moves across tickers (e.g., tech stocks move together)
- Occasional random "events" — sudden 2-5% moves on a ticker for drama
- **Starting prices:** when `SIMULATOR_LIVE_SEEDS=true` (default), the simulator fetches the latest Yahoo price and previous close for its tickers in one batched yfinance REST call (5s timeout) and starts from those; dynamically added tickers are seeded the same way. If Yahoo is unreachable or the flag is false, it uses the static seed prices (AAPL ~$190, GOOGL ~$175, …), and unknown tickers start at a random price between $50 and $300 with default parameters (σ = 0.25, μ = 0.05)
- The simulator's market is always open and its prices are never stale
- Runs as an in-process background task

### Yahoo Provider

- Opens **one** backend WebSocket connection to Yahoo and subscribes to the tracked set (watchlist ∪ open positions). The provider holds the **desired set**; `add_ticker`/`remove_ticker` update it and send a best-effort subscribe/unsubscribe.
- **The provider owns the connection loop.** Do **not** rely on `AsyncWebSocket.listen()`'s internal reconnect: in current yfinance it keeps the dead socket (never reconnects), spins on a cleanly closed socket, its 15s re-subscribe task stops for good on the first error, and nothing resubscribes on a new socket. Instead, each (re)connect creates a **new** `yfinance.AsyncWebSocket(verbose=False)` (or uses `websockets` directly with yfinance's `PricingData` protobuf decoder), subscribes the full desired set, and runs the provider's own 15s re-subscribe heartbeat. A clean server close counts as a disconnect. Require a yfinance version that includes `AsyncWebSocket` (≥ 0.2.54).
- **Reconnect:** on disconnect, retry with exponential backoff (1s doubling to a 60s maximum, with jitter); every reconnect resubscribes the **current** desired set, so a subscribe that failed while the socket was down needs no separate retry. Status is `reconnecting` while retrying.
- **Message parsing:** messages carry `price`, `time`, `market_hours` (pre / regular / post), `previous_close` and `change_percent`, but fields equal to their protobuf default are **omitted**. Parse `time` as epoch **milliseconds** (string or int) → float seconds. Treat missing fields as unknown, never zero: keep `previous_close` from the REST seed when a message lacks it or carries 0, and derive the session from the clock when `market_hours` is absent. The provider writes each update to the cache with a `received_at` timestamp.
- **Seeding and validation (REST):** on startup and whenever tickers are added, one batched lookup fetches each new ticker's last price and previous close: `yf.download(tickers, period="5d", interval="1d", prepost=True, progress=False, threads=False)` (or `Tickers(...).fast_info`), run in a thread because yfinance REST is synchronous, with a **5s timeout** on every REST call. Tickers therefore have a price immediately, even overnight or at weekends. `source_timestamp` for a seed is the quote's market time; `received_at` is the seed time.
- **Daily re-seed and catch-up:** associate each baseline with `previous_close_for_trading_date`, the trading session to which that previous close applies. At 04:00 ET on trading days, refresh all tracked baselines. At startup, resume, reconnect, and a periodic clock check (at least once a minute), compare baseline dates with the expected trading date and catch up missed rollovers. Retry failed symbols once a minute until corrected, including after 09:30. Keep old values internally, but publish `daily_change_percent: null` and `baseline_status: "pending"` until the date is correct. Baseline failure alone does not invalidate an otherwise eligible price. A delayed REST result must not overwrite a newer stream price or baseline.
- Cached prices are retained through disconnects (marked stale per the policy below).
- Symbol mapping: canonical class-share tickers use a dot (`BRK.B`); the adapter maps them to Yahoo's hyphen form (`BRK-B`) and back.

### Market Hours

Market state is `open` or `closed`, with a session label for display:

- **Open** — trading days 04:00–20:00 America/New_York: `pre` (04:00–09:30), `regular` (09:30–16:00), `post` (16:00–20:00). On **early-close days** the regular session ends at 13:00 and `post` runs 13:00–17:00. Yahoo's `market_hours` field confirms the session label when present.
- **Closed** — overnight, weekends and NYSE holidays.
- **Calendar (offline):** full-day NYSE holidays come from the `holidays` package (`holidays.financial_holidays("NYSE")`); 13:00 early closes come from a small built-in rule in `market_hours.py` (the day after Thanksgiving, Christmas Eve, and July 3, when each is a trading day). No API key or network is needed.
- The simulator always reports `open` / `regular`.

### Provider Status

Reported separately from market state: `connected | reconnecting | disconnected | degraded`.
- `degraded` = connected, but no activity has arrived on the connection for longer than the session's quiet threshold while the market is open: **60 seconds** in the `regular` session, **10 minutes** in `pre` and `post` (where a small watchlist can legitimately go a minute without any trade). "Activity" is any message received on the socket — a price message for any ticker, or any server heartbeat/acknowledgement frame if Yahoo sends one — not only price updates. The 15s re-subscribe heartbeat the provider *sends* does not count; only frames *received* do.

### Price Freshness Policy

Staleness is about **connection health**, not how long ago a ticker last traded. Yahoo pushes a message only when a trade prints; on a healthy connection, a quiet ticker's last trade is still its current price.

Each cached price has a status:
- `pending` — tracked, but no price yet (`price: null`)
- `live` — usable
- `stale` — a retained real-provider price without established coverage, or, while the market is open, a price whose provider status is not `connected` (`reconnecting`, `disconnected` or `degraded`).
- **Coverage recovery:** maintain a provider coverage generation and each quote's verified generation. Startup begins unverified; each new coverage gap (disconnect or entry into `degraded`) invalidates retained quotes. Reconnect resubscribes and starts a batched REST refresh. A symbol becomes eligible only after a qualifying REST refresh or price frame in the recovery generation. A heartbeat or a return to `connected` alone does not verify any symbol. Ignore obsolete refresh results and never overwrite a newer stream quote with a slower REST response. Apply recovery on leaving `degraded` even if the socket stayed open.
- While the market is **closed**, a last-session price is `live` only with evidence covering the latest completed extended session (including the early-close schedule). Continuous healthy coverage through that close, or a refresh establishing the latest available session price, qualifies. A quote retained across a missed close remains `stale` until verified; successful HTTP transport with older-session data is insufficient. Keep the old price visible with its time and the market-closed badge.
- Simulator prices are always `live`.
- `age_seconds = now − source_timestamp` is always reported for display ("last trade 3m ago"); it never decides staleness on its own.

### Tracked Tickers and Coordination

The **database is authoritative**: tracked tickers = **watchlist ∪ open positions**. A held position must always be tracked (its price may briefly be `pending`).

- All mutations that can change the tracked set — watchlist add/remove, trades, reset — and the periodic portfolio snapshot are **serialized through one tracking coordinator** (an `asyncio.Lock` is sufficient for this single-process app). Because the periodic snapshot also takes the lock, a reset can never interleave with it.
- Order of operations: **commit the database change first, then reconcile** against the committed set. Reconciliation is the **only** caller of `PriceCache.track(ticker)` (creates a `pending` entry) and `PriceCache.untrack(ticker)` (removes the entry), and of the provider's `add_ticker`/`remove_ticker`. Providers only `update()` prices; `remove_ticker` no longer deletes from the cache itself. All of these are idempotent.
- Provider subscribe/unsubscribe is best-effort: the provider keeps the desired set and resubscribes it on every reconnect (§6 Yahoo Provider), so there is no separate retry loop or failure state.
- **Watchlist add order:** normalize → `already_exists` check → cap check → validation/seed lookup (`404 unknown_symbol` / `503 provider_unavailable`) → commit → reconcile → 201 with the seeded price. For Yahoo, the REST lookup may run **before** taking the lock; membership and the cap are then re-checked inside the lock.
- **Buys of untracked tickers:** validate and fetch a request-local provisional quote without subscribing, tracking, or publishing SSE membership. Then take the coordinator lock, recheck cash, capacity, quantity and quote eligibility, and commit the trade. If the ticker became tracked meanwhile, prefer its currently eligible cache quote. After commit, reconcile the new position into the tracked set and install the provisional quote without overwriting a newer quote. Rejected buys never join the tracked set.
- **Cancellation and cleanup:** discard request-local provisional data in `finally` on lookup failure, rejection or cancellation before commit. Once committed, complete reconciliation despite request cancellation before releasing coordinator ownership (e.g. shield and await the reconciliation task). Transport failures retain desired membership for reconnect; they do not undo a committed trade. No temporary reservations or provisional SSE entries exist.
- On startup, the backend reconciles from the database (`source.start(watchlist ∪ positions)`).
- Because everything is serialized, a sell-to-zero, watchlist removal or reset can never untrack a ticker needed by a committed open position.
- **Cap:** at most 50 tracked tickers, for **every** provider. A watchlist add or a buy that would exceed it returns `409 tracking_limit_reached`. Existing holdings are never dropped.

### Ticker Validation

Supported instruments are **US-listed stocks and ETFs** (e.g. SPY, QQQ) available from the selected provider. Crypto, FX, indices, futures and non-US listings are not supported.

- Input (REST path and body, trade bar, LLM actions) is trimmed and uppercased; a hyphen class-share form is normalized to the dot form (`BRK-B` → `BRK.B`). The canonical form must match `^[A-Z][A-Z0-9.]{0,9}$`, otherwise `422 validation_error`.
- Syntactic validity does not guarantee support. For Yahoo, a new ticker is checked with the batched REST seed lookup: it must return data with `quoteType` in {`EQUITY`, `ETF`} on a US exchange, otherwise `404 unknown_symbol` (so e.g. `BTC-USD` is rejected). If the lookup **itself fails** (timeout, network error, rate limit), the result is `503 provider_unavailable`, never `unknown_symbol`. The simulator accepts any well-formed ticker.

**Provider boundary:** introduce a separate provider-agnostic `SymbolLookup` contract for batched validation and provisional quote retrieval, returning canonical symbol, instrument/exchange metadata, price and source time, dated previous close, and coverage evidence. It has no cache/subscription side effects. Keep lifecycle/subscription methods on `MarketDataSource`. Pass a successful pre-lock lookup into reconciliation so `add_ticker` does not repeat it; a refresh is needed only if its evidence is no longer eligible. Simulator lookup accepts the canonical grammar and uses its configured seed policy. Massive lookup verifies US stock/ETF support through its symbol reference metadata and obtains a provisional snapshot: confirmed unsupported symbols return `404 unknown_symbol`, lookup transport/rate-limit failures return `503 provider_unavailable`, and a supported symbol without an eligible price fails trade execution with `409 price_unavailable_or_stale`. These are minimal shared-contract adaptations, not a new Massive feature set.

### Shared Price Cache

The cache holds, per ticker: `price`, `previous_price` (previous tick), `previous_close`, `source`, `source_timestamp`, `received_at`, `status` (`pending | live | stale`), plus derived `change` / `change_percent` (tick-to-tick, used for the flash) and `daily_change_percent` (`price / previous_close − 1`, as a percentage). It also holds the provider status and market state.

"Daily change %" in the UI is always `daily_change_percent`. The cache also stores `previous_close_for_trading_date`, `baseline_status` (`ready | pending`), and quote coverage evidence/generation. A valid positive baseline for the expected trading date is required; otherwise daily change is `null` and the UI shows "—" with a pending-baseline indicator. Do not silently substitute an older baseline or first observed real-provider price. The simulator may use its seed price as the baseline for its current trading date.

`age_seconds` and `status` are computed **when an event or response is serialized**, not when the price is stored.

### SSE Streaming

- Endpoint: `GET /api/stream/prices`; the client uses native `EventSource`
- The first message is `retry: 1000` (the browser reconnects 1s after a drop)
- Every 500ms the server sends a **full snapshot** of the tracked set if anything changed (prices, membership, provider status or market state — each of these bumps the cache version). It also sends one **at least every 5 seconds** regardless (heartbeat), so time-derived fields (`age_seconds`, `stale`, `degraded`, market session) stay current. An empty tracked set still produces an event with `"prices": {}`.

```
data: {
  "provider": {"name": "yahoo", "status": "connected"},
  "market": {"state": "open", "session": "regular"},
  "prices": {
    "AAPL": {"ticker": "AAPL", "price": 190.52, "previous_price": 190.41,
             "change": 0.11, "change_percent": 0.0578, "direction": "up",
             "previous_close": 189.10, "daily_change_percent": 0.7509,
             "source": "yahoo", "source_timestamp": 1764000000.1, "received_at": 1764000000.3,
             "age_seconds": 0.4, "status": "live"},
    "PYPL": {"ticker": "PYPL", "price": null, "status": "pending", ...},
    ...
  }
}
```

- Timestamps are Unix seconds (float). `direction` is `"up" | "down" | "flat"`.
- **Every tracked ticker is present in every event**, including `pending` ones. A ticker is omitted **only** when it has genuinely left watchlist ∪ open positions — never because of a temporary fetch failure.
- The client **replaces** its live price map with each event's `prices`, but never overwrites a known price with `null` (§10 Data Flow).

### Required Changes to the Market Module

The market module was built for the simulator and Massive only. This plan requires the following work in `backend/app/market/` (and its tests):

1. **Yahoo provider** (new module) — provider-owned connection loop (new client per reconnect, own heartbeat), desired-set subscribe/unsubscribe, reconnect with backoff and resubscription, message parsing with missing-field handling, batched REST seeding and validation (5s timeout, `quoteType` check), daily 04:00 ET re-seed of `previous_close`, session-dependent `degraded` threshold, dot/hyphen symbol mapping. Add `yfinance>=0.2.54` as a dependency.
2. **Provider factory** — switch on `MARKET_DATA_PROVIDER`; error on unknown values and on `massive` without a key; no fallback. (This replaces the current selection-by-key behaviour.)
3. **Simulator live seeds** — optional Yahoo seeding behind `SIMULATOR_LIVE_SEEDS`.
4. **Price model and cache** — new fields: `previous_close`, `previous_close_for_trading_date`, `baseline_status`, `daily_change_percent`, `source`, `source_timestamp`, `received_at`, coverage evidence/generation, `status` (`pending | live | stale`), `age_seconds`; `track`/`untrack` for `pending` entries; provider status and market state; status/age computed at serialization. Preserve quote precision rather than rounding cached unit prices to cents.
5. **Market hours** — clock-based session logic in America/New_York with the offline NYSE calendar and early closes. Add `holidays` as a dependency.
6. **SSE payload** — the new full-snapshot shape above, with the 5s heartbeat. This is a **breaking change** to the current `stream.py` format (`{ticker: {...}}`), and existing tests that assert the old shape must be updated.
7. **Massive adaptation** — the minimal shared-field changes listed above.
8. **Tests** for all of the above (see §12).

---

## 7. Database

### SQLite, Initialized at Startup

On startup (FastAPI lifespan, before the market data source starts), the backend opens the SQLite file at `DB_PATH` (creating the file and its directory if needed) and runs an **idempotent** initialization:
- `CREATE TABLE IF NOT EXISTS` for every table, so a missing or partly created schema is completed.
- Seed rows are inserted only if absent (`INSERT OR IGNORE`): the default profile if there is no `default` row, and the ten default watchlist tickers **only when the profile is first created** (so a user who emptied their watchlist doesn't get it refilled). Existing balances, positions and watchlist rows are never overwritten.
- If an existing table is missing a required column (an incompatible schema), startup stops with a clear error naming the table and suggesting deleting the database file. There are no migrations in v1.

This means:

- No separate migration step
- No manual database setup
- Fresh Docker volumes start with a clean, seeded database automatically

### Schema

Every table **except `users_profile`** includes a `user_id` column defaulting to `"default"` (`users_profile` uses `id` as the user key). This is hardcoded for now (single-user) but enables future multi-user support without schema migration. All timestamps are UTC ISO 8601 strings.

**users_profile** — User state (cash balance)
- `id` TEXT PRIMARY KEY (default: `"default"`)
- `cash_balance` REAL (default: `10000.0`; always rounded to cents on write)
- `created_at` TEXT (ISO timestamp)

**watchlist** — Tickers the user is watching
- `id` TEXT PRIMARY KEY (UUID)
- `user_id` TEXT (default: `"default"`)
- `ticker` TEXT (canonical form)
- `added_at` TEXT (ISO timestamp)
- UNIQUE constraint on `(user_id, ticker)`

**positions** — Current holdings (one row per ticker per user)
- `id` TEXT PRIMARY KEY (UUID)
- `user_id` TEXT (default: `"default"`)
- `ticker` TEXT
- `quantity` REAL (fractional shares, rounded to 5 decimal places)
- `cost_basis` TEXT (authoritative nonnegative decimal; settled buy debits added exactly; partial-sale residuals rounded half-up to 12 decimal places)
- `avg_cost` is derived from `cost_basis / quantity`, not stored; transmitted as a decimal string rounded half-up to 12 decimal places
- `updated_at` TEXT (ISO timestamp)
- UNIQUE constraint on `(user_id, ticker)`
- The row is **deleted** when a sell leaves quantity < 0.00001

**trades** — Trade history (append-only log)
- `id` TEXT PRIMARY KEY (UUID)
- `user_id` TEXT (default: `"default"`)
- `ticker` TEXT
- `side` TEXT (`"buy"` or `"sell"`)
- `quantity` REAL (5 decimal places)
- `price` REAL
- `executed_at` TEXT (ISO timestamp)

**portfolio_snapshots** — Portfolio value over time (for P&L chart); rules in §8 Portfolio Valuation and History
- `id` TEXT PRIMARY KEY (UUID)
- `user_id` TEXT (default: `"default"`)
- `total_value` REAL (rounded to cents)
- `bucket_start` TEXT (start of the 30-second UTC bucket, ISO timestamp)
- `recorded_at` TEXT (ISO timestamp)
- UNIQUE constraint on `(user_id, bucket_start)`

**chat_messages** — Conversation history with LLM
- `id` TEXT PRIMARY KEY (UUID)
- `user_id` TEXT (default: `"default"`)
- `role` TEXT (`"user"` or `"assistant"`)
- `content` TEXT
- `actions` TEXT (JSON — the ordered `actions` array from the chat response, including original index and per-action status; null for user messages)
- `created_at` TEXT (ISO timestamp)

### Default Seed Data

- One user profile: `id="default"`, `cash_balance=10000.0`
- Ten watchlist entries: AAPL, GOOGL, MSFT, AMZN, TSLA, NVDA, META, JPM, V, NFLX

---

## 8. API Endpoints

### Market Data
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/stream/prices` | SSE stream of live price snapshots (format in §6) |

### Portfolio
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/portfolio` | Current positions, cash balance, total value, unrealized P&L |
| POST | `/api/portfolio/trade` | Execute a trade: `{ticker, quantity, side}` |
| GET | `/api/portfolio/history` | Portfolio value snapshots from the last 24h (for P&L chart) |
| POST | `/api/portfolio/reset` | Reset the portfolio to the starting state ($10k cash, no positions) |

### Watchlist
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/watchlist` | Current watchlist tickers with latest prices |
| POST | `/api/watchlist` | Add a ticker: `{ticker}` |
| DELETE | `/api/watchlist/{ticker}` | Remove a ticker |

### Chat
| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/chat` | Send a message, receive complete JSON response (message + executed actions) |

### System
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/health` | Health check (for Docker/deployment) |

### Errors

Every error response uses one envelope:

```json
{"error": {"code": "insufficient_cash", "message": "Insufficient cash: need $1,905.00, have $1,200.00", "details": null}}
```

| Status | When | `code` |
|---|---|---|
| 400 | Malformed JSON, or the body is not a JSON object | `invalid_request` |
| 422 | Missing/extra-invalid/wrong-type fields; NaN or infinite numbers; quantity ≤ 0 or rounding to < 0.00001; side not exactly `buy`/`sell`; empty or whitespace chat message; ticker failing the canonical grammar | `validation_error` |
| 404 | Ticker not supported by the provider (not a US stock/ETF, or no data) | `unknown_symbol` |
| 404 | Removing a ticker that isn't on the watchlist; any unknown `/api/*` path | `not_found` |
| 405 | Wrong HTTP method on a known `/api/*` path | `method_not_allowed` |
| 409 | Adding a ticker already on the watchlist (after normalization) | `already_exists` |
| 409 | Reset invalidated an accepted or queued chat request | `chat_invalidated_by_reset` |
| 409 | A validly shaped request that breaks a portfolio rule | `insufficient_cash`, `insufficient_shares`, `below_minimum_trade_value`, `price_unavailable_or_stale`, `tracking_limit_reached` |
| 500 | Unhandled server error | `internal_error` |
| 503 | The provider's symbol lookup failed (timeout, network error, rate limit) | `provider_unavailable` ("Couldn't reach the market data provider — try again") |

For `validation_error`, `details` is a list: `[{"field": "quantity", "problem": "must be > 0"}]`; for every other code it is `null`. Validation, HTTP and unhandled-exception handlers produce this envelope. Use an isolated `/api` application boundary, registered before the static mount, with JSON handlers for unmatched paths and method mismatches. Preserve route method matching: unknown API paths return `404 not_found`, wrong methods on known API routes return `405 method_not_allowed` with the appropriate `Allow` header. Do not use a catch-all route that masks a known route's method mismatch. The same codes and messages are used for failed chat actions (§9).

### API Contract

Successful responses use the shapes below. Numbers are JSON numbers except `cost_basis` and `avg_cost`, which are exact-decimal strings. REST timestamps are UTC ISO 8601 strings. Cash, settlements and displayed portfolio totals/P&L are rounded to cents half-up; unit/fill prices preserve accepted quote precision. Quantities retain 5 decimal places. Percentage displays are rounded half-up to 4 decimal places.

**`GET /api/portfolio`** → 200
```json
{
  "cash_balance": 8095.00,
  "total_value": 10012.40,
  "market_value": 1917.40,
  "unrealized_pnl": 12.40,
  "valuation_complete": true,
  "positions": [
    {"ticker": "AAPL", "quantity": 10.0, "cost_basis": "1905.00", "avg_cost": "190.500000000000", "current_price": 191.74,
     "price_status": "live", "market_value": 1917.40, "unrealized_pnl": 12.40,
     "unrealized_pnl_pct": 0.6509}
  ]
}
```
If any held ticker has no price (`pending`), its `current_price` and derived fields are `null`, the portfolio-level `total_value`, `market_value` and `unrealized_pnl` are `null`, and `valuation_complete` is `false`. A missing price is **never** valued as zero.

**`POST /api/portfolio/trade`** — body `{"ticker": "AAPL", "quantity": 10, "side": "buy"}`
→ 200 with the filled trade and the **updated portfolio** (same shape as `GET /api/portfolio`), so the client needs no refetch:
```json
{"trade": {"ticker": "AAPL", "side": "buy", "quantity": 10.0, "price": 191.74,
           "executed_at": "2026-11-24T10:00:03Z"},
 "portfolio": { ... }}
```
`trade.quantity` is the quantity actually filled (after rounding to 5 decimal places).
→ errors per the table above.

**`GET /api/portfolio/history`** → 200, last 24h, ordered by `(recorded_at, id)`
```json
[{"total_value": 10000.0, "recorded_at": "2026-11-24T10:00:00Z"}, ...]
```

**`POST /api/portfolio/reset`** — no body → 200 with the **updated portfolio**. Inside the tracking coordinator (so it can't interleave with a periodic snapshot), in **one SQLite transaction**, it:
- sets `cash_balance` to 10000.0
- deletes all rows from `positions`, `trades`, `portfolio_snapshots` and `chat_messages`
- records exactly one $10,000 snapshot, so the P&L chart restarts from the starting value

The **watchlist is kept**. After commit, subscriptions are reconciled, which untracks tickers that were held but aren't on the watchlist. Reset is idempotent.

Reset increments the in-memory `portfolio_epoch` under the coordinator lock when the reset transaction commits. This invalidates all previously accepted/queued chat requests (§9). The periodic-snapshot lock remains required; the chat epoch addresses a separate inference/history race.

**`GET /api/watchlist`** → 200, in the order the tickers were added
```json
[{"ticker": "AAPL", "price": 190.52, "previous_price": 190.41, "previous_close": 189.10,
  "daily_change_percent": 0.7509, "direction": "up", "status": "live", "age_seconds": 0.4}, ...]
```
Price fields are `null` while `status` is `pending`.

**`POST /api/watchlist`** — body `{"ticker": "pypl"}` (normalized to `PYPL`) → 201 with the new watchlist entry (same shape as an item above).

**`DELETE /api/watchlist/{ticker}`** → 204. The path ticker is normalized like body tickers (`brk-b` → `BRK.B`). Removing a held ticker also returns 204; it stays tracked (in SSE and positions) because it is still an open position.

**`POST /api/chat`** — body `{"message": "Buy 5 NVDA"}` → 200
```json
{
  "message": "Done — bought 5 NVDA at $875.20.",
  "actions": [
    {"index": 0, "type": "trade", "ticker": "NVDA", "side": "buy", "quantity": 5,
     "price": 875.20, "status": "executed", "error": null},
    {"index": 1, "type": "watchlist_add", "ticker": "PYPL", "status": "failed",
     "error": {"code": "already_exists", "message": "PYPL is already on the watchlist"}}
  ],
  "error": false
}
```
On LLM failure, the response is still 200 with `"error": true`, a friendly `message`, and `actions: []` (see §9). Reset invalidation instead returns the standard `409 chat_invalidated_by_reset` envelope; no history from the invalidated request is saved.

**`GET /api/health`** → 200 `{"status": "ok"}`

### Trade Rules

These rules apply identically to manual trades and to trades the AI places through chat. All run inside the tracking coordinator (§6).

1. **Input**: ticker canonicalized per §6 Ticker Validation; quantity finite and > 0, rounded half-up to **5 decimal places (0.00001 shares)**; side exactly `buy` or `sell`. Reject a quantity that rounds to zero. Violations → `422 validation_error`.
2. **Price**: an untracked ticker uses side-effect-free provisional validation/lookup (§6); it joins tracking only after a successful commit (`404 unknown_symbol` if unsupported; `503 provider_unavailable` if lookup fails; `409 tracking_limit_reached` at the cap). Recheck eligibility inside the coordinator lock.
   - **Simulator**: fill at the current simulated price.
   - **Real provider, market open**: fill only at a verified current-generation quote while the provider is `connected`. A stale or pending price returns `409 price_unavailable_or_stale` ("No fresh price for X right now — try again in a moment").
   - **Real provider, market closed**: fill at the last session price (including after-hours) only when coverage of the latest completed extended session is established (§6). Pending or stale quotes return `409 price_unavailable_or_stale`. Instant closed-market execution remains a deliberate simulation simplification.
3. **Settlement and minimum:** calculate exact notional = rounded quantity × accepted fill price using Decimal. Settlement is exact notional rounded half-up to cents. The **exact notional** must be ≥ $1.00, or `409 below_minimum_trade_value`; a notional of $0.99999 fails even if settlement rounds to $1.00. **Exception:** selling the entire remaining position is allowed below $1.
4. **Buys**: compare the **cent-rounded settlement** with available cash, or `409 insufficient_cash`; debit that same settlement and add it to authoritative `cost_basis`. Derived average cost = new basis / new quantity. Preserve quote precision for the recorded fill price.
5. **Sells**: quantity ≤ shares held, or `409 insufficient_shares`. Credit the cent-rounded settlement. For a partial sale, remaining basis = old basis × remaining quantity / old quantity, rounded half-up to 12 decimal places. A full sale removes all remaining basis with the position. Average cost is conceptually unchanged by a partial sale, subject only to the specified residual precision. Realized P&L is neither tracked nor displayed.
6. **Atomicity**: the cash update, position upsert/delete, trade insert, and portfolio snapshot (when one is written — see Snapshots below) all happen in **one SQLite transaction**. Subscriptions are reconciled after commit.
7. **Cleanup**: if a sell leaves quantity < 0.00001, the position row is deleted; reconciliation untracks the ticker if it isn't on the watchlist.
   - **Comparisons on stored REAL values** (`insufficient_shares`, the delete threshold, "entire position") are done after converting with `Decimal(str(x))` and rounding to 5 decimal places, so e.g. selling 0.3 of a position built from 0.1 + 0.2 shares is not rejected.
8. **Batches** (from chat) use one ordered action array (§9). Trades and watchlist mutations execute in that order against the state left by preceding actions. A failed action of either type does not stop later actions; reset invalidation stops remaining work. At the 50-symbol cap, removing an unheld X before buying Y frees a slot; removing held X does not free a slot and Y fails with `tracking_limit_reached`.

### Portfolio Valuation and History

**Formulas** — the backend is authoritative for trades, REST responses and persisted snapshots:
- Market value = `Σ(quantity × current price)`
- Total value = `cash_balance + market value`
- Unrealized P&L = `Σ(quantity × current price − cost_basis)`; P&L % per position = `(quantity × current price − cost_basis) / cost_basis × 100`. A zero basis has a null percentage. Do not reconstruct basis from the rounded transmitted average cost.
- Use Decimal arithmetic (at least 50 significant digits for intermediate division), with the explicit 12-place partial-sale basis boundary above. Sum unrounded position values before rounding portfolio totals/P&L to cents **half-up**. Quantities keep 5 decimal places. Parse stored REAL values with `Decimal(str(value))`; basis is parsed directly from its decimal TEXT.

**Fractional-share example:** starting with $10.00, buy 0.33333 shares at $3.01. Exact notional is $1.0033233, so the minimum passes and settlement is $1.00. Cash becomes $9.00, basis is `"1.00"`, and derived `avg_cost` is `"3.000030000300"`. At an unchanged quote, unrounded market value is $1.0033233 and P&L is $0.0033233; both frontend and backend display $1.00 market value, $0.00 P&L, 0.3323% P&L and $10.00 total value. The small percentage gain follows deliberately from cent settlement. With exactly $1.00 available cash the buy succeeds, because the cash check uses settlement.

The frontend may recompute live display values from SSE prices, but must use the same formulas and rounding (§10 Data Flow).

**Snapshots:**
- A periodic background task runs every 30 seconds and every trade writes one inside its transaction when valuation is usable. Each snapshot belongs to a 30-second UTC bucket (`bucket_start`); there is **at most one snapshot per bucket**. Periodic writes use `INSERT ... ON CONFLICT DO NOTHING`; trade writes upsert the value and timestamp in the same transaction. Reset deletes all history and inserts its $10,000 snapshot atomically. A later periodic write cannot replace a trade/reset entry; a later trade may replace either, reflecting subsequent state. Among mutations the latest write wins.
- A snapshot requires a usable `live` price for **every** open position, including verified latest-session coverage while closed. If any price is pending or stale, the periodic snapshot is **skipped** and a diagnostic is logged — no misleading partial totals.
- The same applies to trades: a trade writes a snapshot in its transaction only if every open position (after the trade) has a usable price; otherwise the trade commits **without** a snapshot and a diagnostic is logged. A trade is never rejected because of another ticker's price.
- The periodic task runs inside the tracking coordinator lock (§6), so it can never write a pre-reset value after a reset.
- History is returned ordered by `(recorded_at, id)`.

---

## 9. LLM Integration

When writing code to make calls to LLMs, use the repository skill [cerebras-inference](../.claude/skills/cerebras/SKILL.md). It is available at `.claude/skills/cerebras/SKILL.md` even if absent from an agent's automatically discovered skill catalog. The self-contained integration contract is: LiteLLM via OpenRouter, model `openrouter/openai/gpt-oss-120b`, `extra_body={"provider": {"order": ["cerebras"]}}`, `reasoning_effort="low"`, `OPENROUTER_API_KEY` from the environment, and the strict Pydantic response model supplied as `response_format`. Parse content with that same model's `model_validate_json`; invalid output follows Failure Handling. Include `litellm` and `pydantic` dependencies. Keep synchronous inference off the event loop, or use its asynchronous equivalent; inference must not hold the coordinator lock. Mock mode uses the same response model without a network call.

There is an OPENROUTER_API_KEY in the .env file in the project root.

### How It Works

When the user sends a chat message, the backend:

**Acceptance, ordering and reset:** accepted requests capture `portfolio_epoch` under the coordinator lock and enter a FIFO chat queue. One chat lifecycle runs at a time; it loads context only after the preceding request finishes. Reset bypasses this queue and never waits for inference. Check the captured epoch under the coordinator lock before context loading, before each action (in the same lock scope as its mutation), and before saving history (in the same lock scope as the history transaction). A mismatch stops remaining work, saves no history from that request and returns `409 chat_invalidated_by_reset`. Actions completed before reset are erased by reset. Queue entries accepted before reset are invalidated too. If inference fails after reset, epoch invalidation takes precedence over storing the failure's user message. The counter is in-memory because a process restart terminates all in-flight requests.

1. Loads the user's current portfolio context (cash, positions with P&L, watchlist with live prices, total portfolio value, market state)
2. Loads the **last 20 messages** of conversation history from the `chat_messages` table
3. Constructs a prompt with a system message, portfolio context, conversation history, and the user's new message
4. Calls the LLM via LiteLLM → OpenRouter, requesting structured output, using the cerebras-inference skill
5. Parses the complete structured JSON response
6. Executes the ordered action array (Trade Rules in §8, tracking rules in §6), recording original zero-based index and status for each action; epoch checks guard each mutation
7. Under the coordinator lock, verifies the epoch and atomically stores the user message and assistant message with the ordered `actions` results in `chat_messages`
8. Returns the complete JSON response to the frontend (see §8 API Contract; no token-by-token streaming — Cerebras inference is fast enough that a loading indicator is sufficient)

There is **exactly one LLM call per chat message**. The LLM writes its `message` before the actions run, so it can't report failures itself. Instead, each action carries `status: "executed" | "failed"` and an `error` (`{code, message}`, same codes as §8 Errors), and the frontend shows failures inline under the assistant message. For an executed trade, `quantity` and `price` are the actual fill; for a failed trade, `price` is `null`.

**History sent to the LLM:** the last 20 stored messages, oldest first, as `user` / `assistant` turns. An assistant turn's content is its stored `message` followed, when it had actions, by one line summarizing the results, e.g.:
```
Done — bought 5 NVDA at $875.20.
[Action results: buy 5 NVDA executed @ $875.20; add PYPL failed (already_exists: PYPL is already on the watchlist)]
```
This way the LLM knows the real fills and failures on the next turn ("how many did you buy?", "why did that fail?"). The user-facing text in the UI is just the `message`.

### Structured Output Schema

The LLM is instructed to respond with JSON matching this schema:

```json
{
  "message": "Your conversational response to the user",
  "actions": [
    {"type": "watchlist_remove", "ticker": "X"},
    {"type": "trade", "ticker": "AAPL", "side": "buy", "quantity": 10},
    {"type": "watchlist_add", "ticker": "PYPL"}
  ]
}
```

- `message`: The conversational text shown to the user
- `actions`: One array preserving requested interleaving. Each action is a discriminated union: `trade` requires `type`, `ticker`, `side` (`buy|sell`) and numeric `quantity`; `watchlist_add` and `watchlist_remove` require only `type` and `ticker`. Every trade uses manual-trade validation (§8).
- Both top-level fields are **required** (`actions: []` when there is nothing to do); all objects forbid additional properties and each variant requires all of its declared fields. One Pydantic model supplies both the strict JSON schema and response parser. Execution results add the original zero-based `index`, `status` and `error`; trade results additionally include the actual filled quantity/price (failed trade price is null). Store and return results in input order. Failed actions of either kind do not stop later actions; reset invalidation does.

### Auto-Execution

Trades specified by the LLM execute automatically — no confirmation dialog. This is a deliberate design choice:
- It's a simulated environment with fake money, so the stakes are zero
- It creates an impressive, fluid demo experience
- It demonstrates agentic AI capabilities — the core theme of the course

There is **no size cap** on AI-placed trades (owner decision). They are limited only by the same Trade Rules as manual trades (§8).

### Failure Handling

LLM timeouts, a missing API key, network errors, and responses that don't parse against the schema return HTTP 200 with `"error": true`, a friendly `message` (e.g. "Sorry, I couldn't reach the AI service. Please try again."), and `actions: []`. Only the user message is stored, after a coordinator-protected epoch check; no actions execute. Reset invalidation instead returns `409 chat_invalidated_by_reset` with no history saved. (An empty or whitespace-only chat message is a request error: `422 validation_error`.)

### System Prompt Guidance

The LLM should be prompted as "FinAlly, an AI trading assistant" with instructions to:
- Analyze portfolio composition, risk concentration, and P&L
- Suggest trades with reasoning
- Execute trades when the user asks or agrees
- Manage the watchlist proactively
- Be concise and data-driven in responses
- Respect the trade rules (minimum $1 per trade, no more cash or shares than available) and mention when the market is closed
- Always respond with valid structured JSON

### LLM Mock Mode

When `LLM_MOCK=true`, the backend returns deterministic mock responses instead of calling OpenRouter. This enables fast, free, reproducible E2E tests, development without an API key, and CI/CD pipelines. Mock responses go through the same execution, storage, and response path as real ones.

The mock uses a small **command parser**, not substring matching:

1. Matching is case-insensitive on **whole words**. Tickers are normalized to canonical uppercase and must match the §6 grammar.
2. Find the first explicit command by **textual position**, with no command-type priority. Produce at most one entry in `actions`:
   - `add <TICKER>` → `{type: "watchlist_add", ticker}`, message "Added <TICKER> to your watchlist."
   - `remove <TICKER>` → `{type: "watchlist_remove", ticker}`, message "Removed <TICKER> from your watchlist."
   - `buy [<quantity>] <TICKER>` → `{type: "trade", ticker, side: "buy", quantity}`, message "Buying <quantity> <TICKER>."
   - `sell [<quantity>] <TICKER>` → `{type: "trade", ticker, side: "sell", quantity}`, message "Selling <quantity> <TICKER>."
3. `<quantity>` is optional and defaults to 1 **only** when omitted after an explicit buy/sell command; if present it must be a finite positive number.
4. **Missing or invalid arguments** (e.g. "please add to my watchlist", "buy abc! AAPL") → no actions; the message explains the expected form (e.g. "To add a ticker, say: add <TICKER>").
5. **Negation**: if the first command's clause contains `not`, `don't`, `do not` or `never` (e.g. "I don't want to buy AAPL"), no action is taken; do not skip to a later command. The tokenizer recognizes decimal quantities and dotted ticker tokens before clause delimiters (`.`, `!`, `?`, `;`), so periods inside `0.5` and `BRK.B` never split the clause. `buy 0.5 BRK.B` is one valid command; `buy AAPL; add MSFT` executes only the buy. A malformed first command produces guidance without trying later commands. `add`/`remove` take no quantity: "add 5 AAPL" is invalid and produces no action.
6. **Incidental mentions** don't trigger actions: the command word must be followed by its arguments, so "should I buy or sell?" or "what's a buyback?" produce no actions.
7. Anything else → message "This is a mock response from FinAlly.", no actions.

---

## 10. Frontend Design

### Layout

The frontend is a single-page application with a dense, terminal-inspired layout. The specific component architecture and layout system is up to the Frontend Engineer, but the UI should include these elements:

- **Watchlist panel** — grid/table of watched tickers with: ticker symbol, current price (flashing green/red on change), daily change % (`daily_change_percent`), and a sparkline mini-chart (accumulated from SSE since page load). Stale prices are dimmed and show their age (e.g. "2m ago"); pending tickers show "—".
- **Main chart area** — larger chart for the currently selected ticker, showing price over time accumulated since page load. Clicking a ticker in the watchlist selects it here.
- **Portfolio heatmap** — treemap visualization where each rectangle is a position, sized by portfolio weight, colored by P&L (green = profit, red = loss)
- **P&L chart** — line chart showing total portfolio value over time, using data from `/api/portfolio/history`
- **Positions table** — tabular view of all positions: ticker, quantity, avg cost, current price, unrealized P&L, P&L % (versus avg cost)
- **Trade bar** — simple input area: ticker field, quantity field, buy button, sell button. Market orders, instant fill. Shows the error envelope's `message` inline on any error (e.g. "Minimum trade value is $1").
- **AI chat panel** — docked/collapsible sidebar. Message input, scrolling conversation history, loading indicator while waiting for LLM response. Trade executions and watchlist changes are shown inline as confirmations, and failed actions are shown with their error message. The panel starts empty on each page load (no chat-history endpoint in v1; the backend still keeps history for LLM context).
- **Header** — portfolio total value (updating live), cash balance, the status area (§2 Visual Design: connection dot, provider name, market badge), and a small **Reset** button. Reset uses an inline two-step confirm (the button turns into "Confirm reset?" for ~3 seconds) rather than a browser `confirm()` dialog. On success, the frontend clears the chat panel, advances its local chat-response generation, and refetches the portfolio, watchlist and history. Discard late responses/errors from chat requests belonging to the cleared generation, even if they completed server-side just before reset.

### Data Flow

- **SSE is the source of live prices.** On load, REST values (`/api/portfolio`, `/api/watchlist`) initialize every field. Each SSE event then replaces the live price map, except that a known price is **never** replaced with `null` while a ticker is pending.
- The header total value, position market values and P&L are recomputed on the frontend from positions (from `/api/portfolio`) × the latest SSE prices, plus cash, using **exactly the §8 formulas and half-up cent rounding**. JavaScript has no Decimal and `Math.round(x * 100) / 100` is wrong for values like 1.005, so use a small exact-decimal helper (e.g. `decimal.js-light`) for these calculations. If any held price is unknown, the total shows "—" rather than a partial sum.
- There is no polling for prices or the portfolio. After any trade, watchlist change, reset, or chat response with executed actions, the frontend refetches `/api/portfolio` and `/api/watchlist` (a trade response already contains the updated portfolio, in `portfolio`). The only periodic request is `/api/portfolio/history`, refetched every 30s and after trades.
- **Connection dot:** if the browser's `EventSource` itself is `CONNECTING` → yellow, `CLOSED` → red. While it is `OPEN`, the dot reflects the backend `provider.status`: `connected` → green, `reconnecting`/`degraded` → yellow, `disconnected` → red. The market badge reflects `market.state` and `market.session`.

### Technical Notes

- Use `EventSource` for SSE connection to `/api/stream/prices`
- **Charting:** use **Lightweight Charts** (canvas) for the main price chart and the P&L line chart. Lightweight Charts has no treemap, so build the heatmap as a small custom flexbox/CSS treemap (or use Recharts `Treemap`, which is SVG). Sparklines are hand-rolled inline SVG; they don't need a chart library.
- Price flash effect: when a ticker's price **differs from the price the client last displayed**, briefly apply a CSS class with background color transition, then remove it. Full snapshots repeat unchanged prices every event, so never flash based on `direction` or `change` alone (they are informational)
- **Test selectors:** the frontend exposes these `data-testid`s for the E2E tests (§12): `watchlist-row-{TICKER}`, `price-{TICKER}`, `cash-balance`, `total-value`, `status-dot` (with `data-state="connected|reconnecting|degraded|disconnected"`), `provider-name`, `market-badge`, `trade-ticker`, `trade-quantity`, `trade-buy`, `trade-sell`, `trade-error`, `position-row-{TICKER}`, `heatmap-cell-{TICKER}` (with `data-pnl="pos|neg|flat"`), `pnl-chart`, `reset-button`, `chat-input`, `chat-send`, `chat-message`, `chat-action` (with `data-status="executed|failed"`)
- All API calls go to the same origin (`/api/*`) — no CORS configuration needed
- Tailwind CSS for styling with a custom dark theme
- **Static export constraints:** the app must work with `output: 'export'`. That means no server actions, no Next.js API routes, no server-side rendering at request time, and `images: { unoptimized: true }` if `next/image` is used.

---

## 11. Docker & Deployment

### Multi-Stage Dockerfile

```
Stage 1: Node 20 slim
  - Copy frontend/
  - npm install && npm run build (produces static export in out/)

Stage 2: Python 3.12 slim
  - Install uv
  - Copy backend/
  - uv sync (install Python dependencies from lockfile)
  - Copy frontend build output into a static/ directory
  - ENV DB_PATH=/app/db/finally.db
  - Expose port 8000
  - CMD: uvicorn serving FastAPI app
```

FastAPI serves the static frontend files and all API routes on port 8000. **The static files are mounted last**, after all `/api` routers, with `StaticFiles(directory="static", html=True)` at `/`. Since the app is a single page, no client-side route fallback is needed. On startup the backend logs `FinAlly running at http://localhost:8000`.

### Docker Volume

The SQLite database persists via a named Docker volume:

```bash
docker run -v finally-data:/app/db -p 8000:8000 --env-file .env finally
```

The backend writes `finally.db` to `/app/db` inside the container, which is the named volume `finally-data` (Docker manages it; it works the same on Windows, macOS and Linux). The project's own `db/` folder is only used by local development and is not mounted. With a plain `docker run`, the user opens the logged URL manually.

### Start/Stop Scripts

**`scripts/start_mac.sh`** (macOS/Linux):
- **Always** runs `docker build` (fast when nothing changed thanks to layer caching, and the image can never be stale)
- Stops/removes any existing `finally` container, then runs a new one with the volume mount, port mapping, and `.env` file
- Waits until `GET /api/health` responds, prints `http://localhost:8000`, and **opens it in the default browser** (`open` on macOS, `xdg-open` on Linux)

**`scripts/stop_mac.sh`** (macOS/Linux):
- Stops and removes the running container
- Does NOT remove the volume (data persists)

**`scripts/start_windows.ps1`** / **`scripts/stop_windows.ps1`**: PowerShell equivalents for Windows (`Start-Process` to open the browser).

All scripts should be idempotent — safe to run multiple times. If `.env` is missing, the start scripts copy `.env.example` to `.env` and print a warning (otherwise `docker run --env-file .env` fails). A `.gitattributes` keeps `*.sh` files at LF line endings so they run inside Linux and macOS shells even when checked out on Windows.

### Optional Cloud Deployment

The container is designed to deploy to AWS App Runner, Render, or any container platform. A Terraform configuration for App Runner may be provided in a `deploy/` directory as a stretch goal, but is not part of the core build.

---

## 12. Testing Strategy

### Unit Tests (within `frontend/` and `backend/`)

Unit tests never touch the network: Yahoo, Massive and LiteLLM are mocked, and the test configuration sets `SIMULATOR_LIVE_SEEDS=false`.

**Backend (pytest)**:
- **Market data (existing):** the simulator generates valid prices, GBM math is correct, Massive response parsing works, all providers conform to the interface
- **Market data (new):**
  - Provider factory: each `MARKET_DATA_PROVIDER` value, unknown values, `massive` without a key, and no silent fallback
  - Yahoo provider (with a fake WebSocket): message parsing (`time` in epoch ms; messages missing `market_hours` or `previous_close`), subscribe/unsubscribe, reconnect with backoff and resubscription of the current desired set — after an error, after a clean server close, and after a heartbeat failure; REST seeding with timeout; `quoteType` check (ETF accepted, crypto rejected); lookup failure → `provider_unavailable`; dot/hyphen mapping; `degraded` after 60s of no received frames in `regular` but not before 10 minutes in `pre`/`post`; the 04:00 ET re-seed refreshes `previous_close` (and on failure keeps the old values and retries)
  - Simulator live seeds, including the fallback to static seeds
  - Market hours: session boundaries in America/New_York, weekends, NYSE holidays, and 13:00 early closes (e.g. 2026-11-27)
  - Freshness: pending → live; a quiet ticker stays live on continuously healthy coverage; disconnect/degraded invalidates retained quotes; reconnect without a new symbol frame keeps that symbol stale until qualifying refresh; heartbeat-only recovery does not qualify; old-generation/late REST results cannot replace newer quotes; closed-market fills reject coverage that missed the latest close until verified
  - SSE: full snapshots including pending tickers; last-known prices retained across temporary gaps; omission only on genuine removal; status block; heartbeat every ≤5s with no ticks (e.g. a disconnect while open → a later event shows `stale`); an empty tracked set still sends events
- **Tracking and consistency:**
  - Overlapping buy, sell-to-zero, watchlist removal, reset and the periodic snapshot (serialized; a held ticker is never untracked)
  - A subscribe that fails while the socket is down is applied by the next reconnect's resubscription
  - Failed/cancelled untracked buys never create subscriptions, cache entries or SSE membership; reuse provisional lookups; concurrent tracking prefers an eligible cache quote; cancellation after commit still completes reconciliation
  - Tracking cap (`409 tracking_limit_reached`) for every provider; holdings never dropped
- **Portfolio:**
  - Trade execution, P&L formulas, Decimal half-up rounding
  - Selling more than owned, buying with insufficient cash, selling at a loss
  - $1 minimum trade value, including the exemption for selling an entire position worth under $1
  - Rounding quantities to 5 decimal places
  - Stale-price rejection while open; last-price fills while closed
  - Deleting the position row once it is fully sold; float-safe comparisons (selling 0.3 of 0.1 + 0.2 shares)
  - Trade response contains the filled `trade` (rounded quantity, fill price) and the `portfolio`
  - Reset: restores $10k, clears positions/trades/snapshots/chat, keeps the watchlist, writes exactly one snapshot, is idempotent
- **Valuation and snapshots:** a missing or stale holding price skips the periodic snapshot (never valued at zero); a trade while another holding is pending commits without a snapshot; one snapshot per 30-second bucket, with trade snapshots replacing periodic ones; deterministic `(recorded_at, id)` ordering
- **Database init:** fresh file; partly created schema is completed; seed rows not duplicated; user data never overwritten; incompatible schema stops startup with a clear error
- **LLM:** structured output parsing handles all valid schemas; malformed responses and failures return `error: true`; per-action status and error codes within the chat flow; history serialization includes action results
- **Mock parser:** valid add/remove/buy/sell, optional and malformed quantities, missing ticker, lowercase symbols, word boundaries, negated buy/sell, incidental keyword mentions, multi-sentence messages (only the first command runs)
- **API routes:** status codes and response shapes per §8; request schemas; NaN/infinite numbers; normalized duplicate tickers (body and DELETE path); unknown symbols; unknown `/api/*` paths → `404 not_found` JSON; the error envelope on every error path
- **REVIEW-2 regression cases:**
  - Pause inference, reset, resume: no actions/history survive; invalidate pre-reset queued chats; reset between actions stops remaining work; reset during LLM failure cannot restore a user message; FIFO chats load the preceding chat's committed context
  - Fractional-share example in §8 matches frontend/backend; exact notional below $1 is rejected even when settlement is $1; exactly $1 cash funds a $1 settlement; half-up quantity ties; repeated buys/partial sales preserve authoritative basis and full liquidation removes residual basis
  - Miss 04:00 through suspension/startup; failed baseline refresh continues after 09:30 with null daily change; per-symbol recovery restores the correctly dated baseline without replacing newer stream data
  - Ordered interleaved chat actions at the 50-symbol cap; unheld removal frees capacity, held removal does not; failed watchlist mutations and trades allow subsequent actions
  - Snapshot collision orders: periodic→trade, trade→periodic, periodic→reset, reset→periodic, reset→trade; assert expected value and recorded timestamp
  - Mock textual command ordering, negated/malformed first command, `buy 0.5 BRK.B`; wrong methods on every known API route return 405 with `Allow`, unknown API paths return JSON 404
  - Each SymbolLookup adapter distinguishes unsupported symbols, transport failure and missing eligible quotes; validated pre-lock lookup is reused without redundant subscription lookup

**Frontend (React Testing Library or similar)**:
- Component rendering with mock data
- Price flash animation triggers on price changes, and not on repeated snapshots with an unchanged price
- Stale, pending and market-closed display; status dot mapping
- Watchlist CRUD operations
- Portfolio display calculations (live recomputation matching backend rounding; "—" when a price is unknown; a known price never replaced by `null`)
- Chat message rendering, loading state, and inline display of failed actions
- Exact-decimal basis strings drive live P&L (not rounded average cost); pending daily baseline displays unavailable; late chat responses/errors cannot repopulate the panel after reset

### E2E Tests (in `test/`)

**Infrastructure**: a Playwright project in `test/`, run from the host (`npx playwright test`) against the app container at `http://localhost:8000`. Browser dependencies stay out of the production image, and no extra compose file is needed.

**Environment**: the test run starts the container with `LLM_MOCK=true`, `MARKET_DATA_PROVIDER=simulator`, `SIMULATOR_LIVE_SEEDS=false` (no network), and a **fresh database each run** (no named volume, or an anonymous one). Tests locate elements by the `data-testid`s in §10. Simulated prices still move randomly, so price-dependent assertions use clear margins (e.g. the below-$1 test trades 0.001 shares).

**Key Scenarios**:
- Fresh start: default watchlist appears, $10k balance shown, prices are streaming, status shows Simulator / connected / market open
- Add and remove a ticker from the watchlist
- Buy shares: cash decreases, position appears, portfolio updates
- Sell shares: cash increases, position updates or disappears
- Trade below $1 is rejected with an inline error
- Reset: after trading, the Reset button (with its inline confirm) restores $10k cash and empties the positions table
- Portfolio visualization: heatmap renders with correct colors, P&L chart has data points
- AI chat (mocked): "buy 1 AAPL" executes and appears inline; "I don't want to buy AAPL" executes nothing
- SSE resilience: abort `/api/stream/prices` with `page.route` (or `context.setOffline(true)`), check that `status-dot` leaves `connected`, restore the connection, and check that it returns to `connected` and prices resume

---

## 13. Review Log

**2026-11-24 — first doc review.** A review raised 28 questions, gaps and simplifications. The project owner accepted all recommendations and refined the share rules (5-decimal precision, $1 minimum trade value). Later decisions: no size cap on AI trades; a portfolio reset endpoint.

**2026-11-25 — second review (`planning/REVIEW.md`).** The owner's answers were first added as an appended amendment, then merged into §2–§12. Decisions:
- **Yahoo is the project's real-data provider** (`MARKET_DATA_PROVIDER=yahoo`), via one shared `yfinance.AsyncWebSocket` connection. The owner has no paid Massive plan, so Massive is used only where Yahoo can't help: the market holiday calendar *(later superseded: offline NYSE calendar, see the third review below)*. The simulator stays the default and seeds its starting prices from Yahoo (§5, §6).
- Data outside market hours: Yahoo streams pre-market and after-hours; overnight and weekends, REST seeding supplies the last price, and trades fill at the last session price while the market is closed (§6, §8).
- Daily change % is measured against the previous close, supplied by each provider (§6).
- Provider limits are documented per provider, with a 50-ticker tracking cap (§6).
- `MARKET_DATA_PROVIDER=massive` without a key stops startup; a key alone never selects Massive (§5).
- Full-snapshot SSE with pending/stale states; database-authoritative tracking through a coordinator with a reset generation counter *(later superseded: the periodic snapshot takes the coordinator lock instead, see the third review below)* (§6).
- Backend-authoritative Decimal valuation, 30-second snapshot buckets, no zero-valued missing prices (§8).
- Start scripts open the browser; plain `docker run` prints the URL (§2, §11).
- One error envelope with distinct validation (422) and business-rule (409) errors (§8).
- A deterministic mock command parser with negation handling (§9).
- The market module needs further work; the list is in §6 "Required Changes to the Market Module".

**2026-11-25 — third review (`planning/REVIEW.md`) and Codex review (`planning/CODEX-REVIEW.md`).** The two reviews were reconciled (Codex's findings largely overlapped with the third review) and merged into §4–§12. Owner decisions:
- **Staleness = connection health**, not per-ticker trade age: a quiet ticker on a healthy Yahoo connection stays live and tradable (§6, §8).
- **Offline NYSE calendar** (`holidays` package plus built-in 13:00 early closes) replaces the Massive holiday calendar; `MASSIVE_API_KEY` is now used only by the `massive` provider (§5, §6).
- **US stocks and ETFs** are supported; crypto, FX, indices and non-US listings are rejected (§6).
- **Simplified coordination:** no reconciliation retry loop (reconnect resubscribes the desired set) and no reset generation counter (the periodic snapshot takes the coordinator lock) (§6, §8).

Other changes from the reviews: SSE 5s heartbeat with serialization-time age/status; a provider-owned Yahoo connection loop and robust message parsing; trade snapshots skipped (not failed) when another holding has no usable price; `503 provider_unavailable` and 5s REST timeouts; `PriceCache.track/untrack` owned by reconciliation; a 50-ticker cap for every provider; `{trade, portfolio}` trade response; strict structured-output schema and a defined chat-history format; idempotent DB init; named Docker volume only; DB code moved to `backend/app/db/`; exact-decimal frontend rounding; flash on actual price change; E2E `data-testid` contract; and smaller error-envelope, parser and script clarifications.

**2026-11-25 — review follow-up.** A cross-check of all review files against this plan found two remaining gaps. Owner decisions:
- **Session-dependent `degraded` threshold:** 60s without received frames in the regular session, 10 minutes in pre-market and after-hours; any received frame counts as activity (§6 Provider Status).
- **Daily `previous_close` re-seed** for all tracked tickers at the 04:00 ET rollover, best-effort with retry (§6 Yahoo Provider).

**2026-11-25 — REVIEW-2 decisions accepted.** The owner approved all recommended resolutions from `planning/REVIEW-2.md`: FIFO chat lifecycles with a reset epoch and late-response suppression; cent settlement with exact-notional minimums and authoritative decimal-TEXT cost basis; side-effect-free provisional quotes and a separate SymbolLookup boundary; per-symbol coverage recovery and verified closed-session fills; dated daily baselines with missed-rollover catch-up and retries after open; one ordered chat action array; periodic insert-on-conflict-do-nothing with trade upsert and explicit reset precedence; textual mock command order preserving decimals/dotted tickers; isolated API routing preserving 405; and a resolvable repository LLM skill plus self-contained integration contract. These decisions supersede older log statements about no reset generation counter, unconditional closed-market eligibility and two action arrays. The epoch protects chat inference/history; periodic snapshots still take the coordinator lock. Provider choices, single-container architecture and quiet-symbol eligibility during uninterrupted healthy coverage remain unchanged.

There are no open questions remaining.
