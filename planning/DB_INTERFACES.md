# DB Interfaces (`backend/app/db/`)

Owner: `database-engineer`. Spec: PLAN.md §4, §5 (`DB_PATH`), §7, §8 (trade, reset, snapshots), §9 (chat history).

The package uses only the standard-library `sqlite3` module (no new dependencies). Everything is importable from `app.db`.

## 1. Connection model

- **One short-lived connection per operation.** Each `db.transaction()` / `db.read()` opens a fresh `sqlite3` connection, sets pragmas, and closes it on exit. There is no shared connection object, so the API is safe to call from any thread (including `asyncio.to_thread`).
- Pragmas on every connection: `journal_mode=WAL` (falls back to the default journal if the filesystem refuses WAL), `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`. `sqlite3.Row` row factory.
- Transactions use `BEGIN IMMEDIATE`, so the write lock is taken at the start (no mid-transaction upgrade deadlocks). Exit without an exception commits; any exception rolls back and is re-raised.
- The calls are **synchronous** and fast (local file, a few ms). Callers in async code may either call them directly or use `await db.run(fn, *args)`, which runs `fn(conn, *args)` inside one transaction in a worker thread. Note: if the awaiting task is cancelled, the worker thread still finishes and commits. Callers that must know the outcome (e.g. trade → reconcile) should `asyncio.shield` the call, as PLAN §6 requires anyway.
- Serialization of mutations is the coordinator's job (`backend-api`). The DB layer guarantees atomicity of each transaction only.

```python
from app.db import Database, init_db, resolve_db_path

db: Database = init_db()          # lifespan, before the market source starts; uses DB_PATH
db = init_db("/tmp/test.db")      # explicit path (tests)

with db.transaction() as conn:    # BEGIN IMMEDIATE ... COMMIT / ROLLBACK
    ...repository calls with conn...

with db.read() as conn:           # plain connection for reads (no explicit transaction)
    ...

result = await db.run(fn, *args)  # fn(conn, *args) in one transaction, in a thread
result = db.run_sync(fn, *args)   # same, synchronously
```

### Path resolution — `resolve_db_path(path: str | os.PathLike | None = None) -> Path`
1. Explicit `path` argument, else
2. env `DB_PATH` if set and non-empty (a relative value is resolved against the current working directory), else
3. `<repo root>/db/finally.db`, where repo root is derived from the module's file location (`backend/app/db/connection.py` → three parents up), never the working dir.

`init_db` creates the parent directory and the file if needed.

## 2. Initialization — `init_db(path=None) -> Database`

Idempotent; safe on every startup:
1. `CREATE TABLE IF NOT EXISTS` for all six tables (plus indexes).
2. Schema check: every required column (and the UNIQUE constraints on `watchlist(user_id, ticker)`, `positions(user_id, ticker)`, `portfolio_snapshots(user_id, bucket_start)`) must exist. Otherwise raises `IncompatibleSchemaError` (subclass of `RuntimeError`) with a message like:
   `Incompatible database schema: table 'positions' is missing column(s) cost_basis. Delete the database file (/app/db/finally.db) and restart to recreate it.`
   The lifespan should let this propagate (startup stops).
3. `INSERT OR IGNORE` the `default` profile with `cash_balance=10000.0`. **Only if that insert created the row**, insert the 10 default watchlist tickers (AAPL, GOOGL, MSFT, AMZN, TSLA, NVDA, META, JPM, V, NFLX) in that order. Existing balances, positions and watchlist rows are never touched.

Constants: `DEFAULT_USER_ID = "default"`, `STARTING_CASH = 10000.0`, `DEFAULT_WATCHLIST: tuple[str, ...]`, `SNAPSHOT_BUCKET_SECONDS = 30`.

## 3. Schema (exactly PLAN §7)

```sql
users_profile(id TEXT PRIMARY KEY DEFAULT 'default', cash_balance REAL NOT NULL DEFAULT 10000.0, created_at TEXT NOT NULL)
watchlist(id TEXT PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', ticker TEXT NOT NULL, added_at TEXT NOT NULL, UNIQUE(user_id, ticker))
positions(id TEXT PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', ticker TEXT NOT NULL, quantity REAL NOT NULL,
          cost_basis TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(user_id, ticker))
trades(id TEXT PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', ticker TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('buy','sell')),
       quantity REAL NOT NULL, price REAL NOT NULL, executed_at TEXT NOT NULL)
portfolio_snapshots(id TEXT PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', total_value REAL NOT NULL,
                    bucket_start TEXT NOT NULL, recorded_at TEXT NOT NULL, UNIQUE(user_id, bucket_start))
chat_messages(id TEXT PRIMARY KEY, user_id TEXT NOT NULL DEFAULT 'default', role TEXT NOT NULL CHECK(role IN ('user','assistant')),
              content TEXT NOT NULL, actions TEXT, created_at TEXT NOT NULL)
```

Ids are `uuid4()` strings. All timestamps are UTC ISO 8601 with a fixed format so they sort lexicographically:
`YYYY-MM-DDTHH:MM:SS.ffffffZ` (e.g. `2026-11-24T10:00:03.123456Z`); `bucket_start` uses `YYYY-MM-DDTHH:MM:SSZ` (seconds 00 or 30).
Helpers: `utc_now() -> datetime`, `to_iso(dt) -> str`, `parse_iso(s) -> datetime`, `bucket_start_for(dt) -> str`. Naive datetimes are treated as UTC. The API layer may reformat timestamps for responses if it wants second precision.

## 4. Value conventions

- REAL columns (`cash_balance`, `quantity`, `price`, `total_value`) are returned as Python `float`; callers do `Decimal(str(x))`.
- Repository writes accept `Decimal | float | int` for numeric values and defensively normalize storage invariants with Decimal half-up: `cash_balance` and `total_value` to cents, `quantity` to 5 decimal places. The fill `price` is stored as given (quote precision preserved). Business validation (minimums, cash/shares checks, rejection of quantity rounding to 0) is `backend-api`'s job.
- `cost_basis` is written from a `Decimal` or decimal `str` and stored as `str(Decimal)` exactly (no rounding; the 12-place partial-sale rounding is done by the caller). Negative or non-finite basis raises `ValueError`. Read back as `str`; callers do `Decimal(row.cost_basis)`.
- Every function takes `user_id: str = DEFAULT_USER_ID` as a keyword argument.
- Every timestamp parameter (`added_at`, `updated_at`, `executed_at`, `recorded_at`, `created_at`, `now`) accepts a `datetime` (naive = UTC), an ISO 8601 string (`2026-11-24T10:00:30Z`, offsets allowed), or `None` (= now). Values are normalized to the stored format. `bucket_start` is always derived from `recorded_at` (never passed in), so the two can't disagree.
- Every repository function takes `conn` as its first argument so calls compose inside one transaction.

## 5. Row types (frozen dataclasses)

```python
WatchlistEntry(ticker: str, added_at: str)
Position(ticker: str, quantity: float, cost_basis: str, updated_at: str)
Trade(id: str, ticker: str, side: str, quantity: float, price: float, executed_at: str)
Snapshot(id: str, total_value: float, bucket_start: str, recorded_at: str)
ChatMessage(id: str, role: str, content: str, actions: list | None, created_at: str)
```

## 6. Repository functions (`app.db.repository`, re-exported from `app.db`)

### Profile / cash
```python
get_cash_balance(conn, *, user_id=DEFAULT_USER_ID) -> float
set_cash_balance(conn, cash: Decimal | float, *, user_id=DEFAULT_USER_ID) -> None   # rounds half-up to cents
```

### Watchlist
```python
list_watchlist(conn, *, user_id=...) -> list[WatchlistEntry]      # insertion order (added_at, rowid)
list_watchlist_tickers(conn, *, user_id=...) -> list[str]
watchlist_contains(conn, ticker: str, *, user_id=...) -> bool
add_watchlist_ticker(conn, ticker: str, *, user_id=..., added_at: datetime | None = None) -> bool   # False if already present
remove_watchlist_ticker(conn, ticker: str, *, user_id=...) -> bool                                # False if absent
```
Tickers are stored exactly as given; the caller canonicalizes first.

### Positions
```python
list_positions(conn, *, user_id=...) -> list[Position]            # ordered by ticker
get_position(conn, ticker: str, *, user_id=...) -> Position | None
upsert_position(conn, ticker: str, quantity: Decimal | float, cost_basis: Decimal | str, *, user_id=..., updated_at: datetime | None = None) -> None
delete_position(conn, ticker: str, *, user_id=...) -> bool
```
`upsert_position` raises `ValueError` if the quantity rounds to <= 0 (delete the row instead) or the basis is negative/non-finite, and `TypeError` if `cost_basis` is a `float`.

### Tracked set (PLAN §6: watchlist ∪ open positions)
```python
get_tracked_tickers(conn, *, user_id=...) -> list[str]            # sorted, de-duplicated
```

### Trades
```python
insert_trade(conn, ticker: str, side: Literal["buy","sell"], quantity: Decimal | float, price: Decimal | float, *, user_id=..., executed_at: datetime | None = None) -> Trade
list_trades(conn, *, user_id=..., limit: int | None = None) -> list[Trade]   # newest first
```

### Portfolio snapshots
```python
insert_periodic_snapshot(conn, total_value, *, user_id=..., recorded_at: datetime | None = None) -> bool
    # INSERT ... ON CONFLICT(user_id, bucket_start) DO NOTHING; returns True if a row was written
upsert_trade_snapshot(conn, total_value, *, user_id=..., recorded_at: datetime | None = None) -> None
    # INSERT ... ON CONFLICT(user_id, bucket_start) DO UPDATE SET total_value, recorded_at
get_snapshot_history(conn, *, user_id=..., now: datetime | None = None, window: timedelta = 24h) -> list[Snapshot]
    # recorded_at >= now - window, ORDER BY recorded_at, id
```
`bucket_start` is derived from `recorded_at` (floor to 30 s, UTC).

### Reset (PLAN §8) — call inside one transaction
```python
reset_portfolio(conn, *, user_id=..., now: datetime | None = None) -> None
    # cash_balance = 10000.0; DELETE positions, trades, portfolio_snapshots, chat_messages;
    # INSERT exactly one 10000.0 snapshot at `now`. Watchlist is kept. Idempotent.
```

### Chat (PLAN §9)
```python
insert_chat_message(conn, role: Literal["user","assistant"], content: str, actions: list | None = None, *, user_id=..., created_at: datetime | None = None) -> ChatMessage
save_chat_exchange(conn, user_content: str, assistant_content: str, actions: list | None, *, user_id=..., created_at: datetime | None = None) -> tuple[ChatMessage, ChatMessage]
    # inserts the user row then the assistant row (assistant created_at strictly after the user row)
get_recent_chat_messages(conn, limit: int = 20, *, user_id=...) -> list[ChatMessage]   # the last `limit`, returned oldest first
```
`actions` is serialized with `json.dumps` (must be JSON-serializable: plain dicts/lists, or call `.model_dump(mode="json")` first) and parsed back with `json.loads`; `None` is stored as SQL NULL. Ordering is `(created_at, rowid)`.

## 7. Transaction patterns

**Trade (PLAN §8 rule 6)** — one transaction, inside the coordinator lock:
```python
with db.transaction() as conn:
    cash = Decimal(str(repo.get_cash_balance(conn)))
    pos = repo.get_position(conn, ticker)
    ...business rules (backend-api)...
    repo.set_cash_balance(conn, new_cash)
    if new_qty_is_zero:
        repo.delete_position(conn, ticker)
    else:
        repo.upsert_position(conn, ticker, new_qty, new_basis)
    trade = repo.insert_trade(conn, ticker, side, qty, price)
    if valuation_usable:
        repo.upsert_trade_snapshot(conn, total_value)
# commit happened here; then reconcile tracking
```
Raising any exception (e.g. `ApiError("insufficient_cash", ...)`) inside the block rolls everything back.

**Reset:**
```python
with db.transaction() as conn:
    repo.reset_portfolio(conn)
```

**Periodic snapshot (inside coordinator lock):**
```python
with db.transaction() as conn:
    repo.insert_periodic_snapshot(conn, total_value)
```

**Chat history save (inside coordinator lock, after the epoch check):**
```python
with db.transaction() as conn:
    repo.save_chat_exchange(conn, user_message, assistant_message, actions_results)
# LLM failure: repo.insert_chat_message(conn, "user", user_message)
```
