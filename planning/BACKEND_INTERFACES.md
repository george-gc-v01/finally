# Backend Interfaces (owned by `backend-api`)

Python contracts that `llm-engineer` and `database-engineer` code against. The HTTP/SSE contract is PLAN.md §6 and §8; this file only covers in-process Python APIs. If anything here blocks you, message `backend-api`.

## Running the backend locally (WSL)

`uv` is at `~/.local/bin/uv`. The repo's `backend/.venv` is a **Windows** venv, so do not let Linux `uv` replace it. Use an environment outside the repo:

```bash
cd backend
export UV_PROJECT_ENVIRONMENT=$HOME/.venvs/finally-backend UV_LINK_MODE=copy
~/.local/bin/uv run pytest            # dev tools are a [dependency-groups] dev group, synced by default
```

Dependencies already present: fastapi, uvicorn, numpy, massive, yfinance, holidays, litellm, pydantic, python-dotenv; dev: pytest, pytest-asyncio (`asyncio_mode = "auto"`), pytest-cov, ruff, httpx.

`backend/tests/conftest.py` sets `SIMULATOR_LIVE_SEEDS=false`, `LLM_MOCK=true`, `MARKET_DATA_PROVIDER=simulator` for every test.

## App wiring

- Entrypoint: `uvicorn app.main:app --host 0.0.0.0 --port 8000` (run from `backend/`). `app.main.create_app()` builds a fresh app (used by tests).
- The public API is a **separate FastAPI sub-application mounted at `/api`** (`app/api/__init__.py: create_api_app()`), mounted before the static files. Routes inside it are declared **without** the `/api` prefix.
- Routers included in the sub-app: `app.api.health`, `app.api.portfolio`, `app.api.watchlist`, `app.api.stream` (`/stream/prices`), and **`app.api.chat`** (owned by `llm-engineer`).
  - `app/api/chat.py` must export `router = fastapi.APIRouter()` with `@router.post("/chat")`. `create_api_app()` includes it if the module imports cleanly.
- The static frontend is mounted last at `/` from `backend/static/` (override with `STATIC_DIR`), only if the directory exists.
- SSE payload items also carry `baseline_status` (`ready|pending`); watchlist items carry it too.
- Lifespan order: `load_dotenv(<repo>/.env)` → `init_db(db_path)` → build `PriceCache`, provider, `SymbolLookup` → `TrackingCoordinator.startup()` (starts the provider with watchlist ∪ positions) → chat service (`app.llm.create_chat_service(ctx)` if importable) → snapshot task → log `FinAlly running at http://localhost:8000`. Shutdown reverses it (`await ctx.chat.aclose()` if the object has that method).

### `AppContext` (`app/context.py`)

```python
@dataclass
class AppContext:
    settings: Settings                 # app/config.py, parsed env (see below)
    db_path: Path
    db: Database                       # app.db.Database (DB_INTERFACES.md)
    cache: PriceCache                  # app.market.cache
    source: MarketDataSource           # app.market.interface
    lookup: SymbolLookup               # app.market.interface
    coordinator: TrackingCoordinator   # app.coordinator
    chat: Any | None = None            # set by llm-engineer's factory

def get_ctx(request: Request) -> AppContext          # FastAPI dependency: Depends(get_ctx)
```

The same `AppContext` instance is on `request.app.state.ctx` for both the root app and the `/api` sub-app.

`Settings` (`app/config.py`): `market_data_provider: str`, `simulator_live_seeds: bool`, `massive_api_key: str`, `llm_mock: bool`, `openrouter_api_key: str`, `db_path: Path`, `static_dir: Path`. Built by `load_settings()` from the environment at startup.

## Errors (`app/errors.py`)

```python
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str,
                 details: list[dict] | None = None, headers: dict[str, str] | None = None): ...
    status: int; code: str; message: str; details: list[dict] | None
    def to_dict(self) -> dict          # {"code", "message"} -- for chat action "error" fields
    def envelope(self) -> dict         # {"error": {"code", "message", "details"}}

class ChatInvalidatedError(ApiError)   # 409 "chat_invalidated_by_reset"

def validation_error(field: str, problem: str) -> ApiError      # 422 validation_error with details
def install_error_handlers(app: FastAPI) -> None
```

Raise `ApiError` from any route or service; the handler renders the §8 envelope. Request-body validation (Pydantic / FastAPI) is converted to `422 validation_error`, malformed JSON / non-object body to `400 invalid_request`.

## Ticker normalization (`app/market/symbols.py`)

```python
def normalize_ticker(raw: object, field: str = "ticker") -> str
    # trim, uppercase, BRK-B -> BRK.B, must match ^[A-Z][A-Z0-9.]{0,9}$ else raises validation_error(field, ...)
def to_yahoo(ticker: str) -> str      # BRK.B -> BRK-B
def from_yahoo(symbol: str) -> str    # BRK-B -> BRK.B
```

## Tracking coordinator (`app/coordinator.py`)

```python
MAX_TRACKED = 50

class TrackingCoordinator:
    lock: asyncio.Lock
    portfolio_epoch: int                       # in-memory, starts at 0, +1 on each committed reset

    async def capture_epoch(self) -> int       # takes the lock briefly, returns portfolio_epoch

    @asynccontextmanager
    async def locked(self, expected_epoch: int | None = None):
        """Hold the coordinator lock. If expected_epoch is given and differs from
        portfolio_epoch, raises ChatInvalidatedError before yielding."""

    def check_epoch(self, expected_epoch: int | None) -> None   # caller must hold the lock
```

Rules for chat (§9): capture the epoch at acceptance with `capture_epoch()`; load context inside `async with coordinator.locked(expected_epoch=epoch):`; save history inside `async with coordinator.locked(expected_epoch=epoch):` with the DB transaction inside that block. **Never** call `execute_trade` / watchlist services while holding `locked()` (the lock is not reentrant) — they take it themselves and do the epoch check in the same lock scope as their mutation when you pass `expected_epoch`.

## Services (`app/portfolio/service.py`)

All mutation services follow §6/§8 exactly (pre-lock lookup, lock, recheck, commit, reconcile, shielded) and raise `ApiError` with the §8 codes. Pass `expected_epoch` from chat; manual REST routes pass `None`.

```python
async def execute_trade(ctx: AppContext, ticker: object, quantity: object, side: object,
                        *, expected_epoch: int | None = None) -> dict
    # -> {"trade": {"ticker", "side", "quantity": float, "price": float, "executed_at": str},
    #     "portfolio": <GET /api/portfolio shape>}
    # Raises ApiError: validation_error 422, unknown_symbol 404, provider_unavailable 503,
    # insufficient_cash / insufficient_shares / below_minimum_trade_value /
    # price_unavailable_or_stale / tracking_limit_reached 409, ChatInvalidatedError 409.
    # Inputs are validated here too (ticker normalized, quantity finite > 0, side "buy"|"sell"),
    # so LLM actions can pass raw values.

async def add_to_watchlist(ctx: AppContext, ticker: object,
                           *, expected_epoch: int | None = None) -> dict
    # -> watchlist item (GET /api/watchlist item shape). Raises already_exists 409,
    # tracking_limit_reached 409, unknown_symbol 404, provider_unavailable 503, validation_error 422.

async def remove_from_watchlist(ctx: AppContext, ticker: object,
                                *, expected_epoch: int | None = None) -> None
    # Raises not_found 404 if not on the watchlist.

async def reset_portfolio(ctx: AppContext) -> dict      # -> portfolio; bumps portfolio_epoch

def get_portfolio(ctx: AppContext) -> dict              # GET /api/portfolio shape (no lock needed)
def get_watchlist(ctx: AppContext) -> list[dict]        # GET /api/watchlist shape
def get_history(ctx: AppContext) -> list[dict]          # GET /api/portfolio/history shape
def market_summary(ctx: AppContext) -> dict
    # {"provider": {"name", "status"}, "market": {"state": "open"|"closed",
    #  "session": "pre"|"regular"|"post"|None}}
```

For LLM context: call `get_portfolio`, `get_watchlist`, `market_summary` inside `coordinator.locked(expected_epoch=...)`. These are synchronous and do not take the lock themselves.

Chat action results: on success read `result["trade"]["quantity"]` / `["price"]`; on `ApiError` use `err.to_dict()` as the action's `error`; on `ChatInvalidatedError` stop all remaining work.

## Price cache read API (`app/market/cache.py`)

```python
class PriceCache:
    version: int                                   # bumps on any price/membership/status change
    provider_name: str                             # "simulator" | "yahoo" | "massive"
    provider_status: str                           # connected | reconnecting | disconnected | degraded
    def tracked(self) -> list[str]
    def serialize(self, ticker: str, now: float | None = None) -> dict | None   # SSE price object
    def usable_price(self, ticker: str, now: float | None = None) -> float | None
        # price only if status == "live" (eligible for trades/valuation), else None
    def snapshot(self, now: float | None = None) -> dict   # full SSE payload {"provider","market","prices"}
```

## Database usage by `backend-api`

`backend-api` codes against `planning/DB_INTERFACES.md` (owned by `database-engineer`). Requirements sent to `database-engineer`: idempotent `init_db(path)`, a `transaction()` context manager, repository functions for profile cash, positions (cost_basis as decimal TEXT), trades, watchlist, snapshots (periodic insert-or-ignore, trade/reset upsert, history since a timestamp ordered by `(recorded_at, id)`), and an in-transaction `reset_portfolio`. Timestamps passed in are UTC ISO-8601 strings with a `Z` suffix; `bucket_start` is computed by `backend-api`.
