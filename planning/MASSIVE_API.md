# Massive API Reference (formerly Polygon.io)

Research notes on the Massive REST and WebSocket APIs for fetching **real-time** and **end-of-day** prices for **many tickers at once**, with Python examples. Researched 2026-11-28 against massive.com/docs, the `massive-com/client-python` source and PyPI.

> **Role in FinAlly.** Massive is used only when `MARKET_DATA_PROVIDER=massive` (PLAN.md §5–§6). A `MASSIVE_API_KEY` alone never selects it; Yahoo is the project's real-data provider and the simulator is the default. The existing `MassiveDataSource` gets the minimal shared-contract adaptation and no new features. How Massive plugs into the unified interface is in `MARKET_INTERFACE.md` §8.

---

## 1. Basics

| Item | Value |
|---|---|
| REST base URL | `https://api.massive.com` (legacy `https://api.polygon.io` still answers) |
| WebSocket URLs | real-time `wss://socket.massive.com/stocks`, 15-min delayed `wss://delayed.massive.com/stocks` |
| Python package | `massive` on PyPI, latest **2.12.0** (2026-11-23), `Requires-Python >=3.10,<4`. The repo lock currently pins 2.2.0, which has the same snapshot/aggs API used here |
| Auth (REST) | `Authorization: Bearer <key>` header (the client sets it), or the `?apiKey=<key>` query parameter |
| Auth (client) | `RESTClient(api_key=...)`. If you omit it, the client reads the `MASSIVE_API_KEY` env var, and raises `massive.exceptions.AuthError` if neither is set |
| Ticker format | Case-sensitive uppercase. Class shares use a **dot** (`BRK.B`), the same as FinAlly's canonical form, so no mapping is needed (unlike Yahoo's `BRK-B`) |

```bash
uv add massive        # already a backend dependency: "massive>=1.0.0"
```

```python
from massive import RESTClient

client = RESTClient()                       # reads MASSIVE_API_KEY
client = RESTClient(api_key="...",          # or explicit
                    connect_timeout=5.0,    # default 10.0
                    read_timeout=5.0,       # default 10.0
                    retries=3)              # default 3
```

The client is **synchronous** (urllib3). In an asyncio app, call it with `asyncio.to_thread(...)`. It retries automatically on HTTP 413, 429, 499, 500, 502, 503 and 504 with exponential backoff (`backoff_factor=0.1`: 0.2s, 0.4s, 0.8s and so on, up to `retries` attempts).

---

## 2. Plans and what each one can see (Stocks, individual plans)

| | **Basic** ($0) | **Starter** ($29/mo) | **Developer** ($79/mo) | **Advanced** ($199/mo) |
|---|---|---|---|---|
| API calls | **5 / minute** | Unlimited | Unlimited | Unlimited |
| Price timeliness | **End of day** | 15-min delayed | 15-min delayed | **Real-time** |
| Snapshots (`/v2/snapshot/...`) | **Not included** | 15-min delayed | 15-min delayed | Real-time |
| `lastTrade` in snapshots | — | **absent** (no trades entitlement) | yes | yes |
| `lastQuote` in snapshots | — | absent | absent | yes (Quotes) |
| Aggregates / previous close / grouped daily | EOD | 15-min delayed | 15-min delayed | Real-time |
| WebSocket trades (`T.*`) | no | no | delayed | real-time |
| Reference data, market status, holidays | yes | yes | yes | yes |
| History | 2 yrs | 5 yrs | 10 yrs | 20+ yrs |

"Unlimited" in practice: Massive asks clients to stay under roughly 100 requests/second.

**Consequences for FinAlly:**
- **Basic cannot power live prices.** It has no snapshot access and only 5 calls a minute. It *can* supply end-of-day closes (grouped daily, previous close) and reference/validation data. This is why PLAN.md says the `massive` provider "does not work on Basic".
- **Starter's snapshots have no `lastTrade`.** Code must not assume `last_trade` exists. Fall back to the minute bar (`min.c`) and then the day bar (`day.c`); see §4.1 "Extracting a price".
- Only **Advanced** gives genuinely real-time snapshots. Starter and Developer are 15 minutes behind, so the source timestamp must be reported honestly (`source_timestamp`), and `age_seconds` will show about 900s.

---

## 3. Timestamp units: a common trap

Massive uses **different units on different endpoints**. Convert explicitly, per field:

| Field | Unit | Convert to Unix seconds |
|---|---|---|
| Snapshot `lastTrade.t`, `lastQuote.t`, `updated` (v2 snapshots) | **nanoseconds** | `/ 1e9` |
| Unified snapshot `last_updated`, `sip_timestamp` (v3) | **nanoseconds** | `/ 1e9` |
| Snapshot `min.t` (minute bar start) | milliseconds | `/ 1e3` |
| Aggregates / previous close / grouped daily `t` | milliseconds | `/ 1e3` |
| WebSocket trade `t` | milliseconds | `/ 1e3` |

A defensive helper that works whatever the magnitude:

```python
def to_unix_seconds(ts: int | float | None) -> float | None:
    """Massive epoch → float seconds. Detects ns / µs / ms / s by magnitude."""
    if not ts:
        return None
    ts = float(ts)
    if ts > 1e17:   # nanoseconds  (~1.7e18 today)
        return ts / 1e9
    if ts > 1e14:   # microseconds
        return ts / 1e6
    if ts > 1e11:   # milliseconds (~1.7e12 today)
        return ts / 1e3
    return ts       # already seconds
```

> **Bug found in the current code.** `backend/app/market/massive_client.py` reads `snap.last_trade.timestamp / 1000.0`. The client's `LastTrade` model has **no `timestamp` attribute**: JSON `t` maps to `sip_timestamp`, which is in nanoseconds. Against the real API every snapshot raises `AttributeError` and is skipped, so the Massive provider never writes a price. The tests don't catch it because they use `MagicMock` objects, which accept any attribute. The adaptation in `MARKET_INTERFACE.md` §8 fixes this (use `sip_timestamp` with `to_unix_seconds`), and the tests should build real `TickerSnapshot.from_dict(...)` objects instead of mocks.

---

## 4. Real-time / intraday prices for many tickers

### 4.1 Full Market Snapshot (the primary multi-ticker endpoint)

One request returns the latest data for a list of tickers, or for the whole US market (10,000+ symbols) if you omit `tickers`.

```
GET /v2/snapshot/locale/us/markets/stocks/tickers?tickers=AAPL,MSFT,BRK.B&include_otc=false
```

- `tickers`: comma-separated, case-sensitive. An empty value means *all* tickers.
- `include_otc`: default `false`.
- Snapshot data is **cleared daily** around 3:30 AM ET (the client docstring says 12 AM) and repopulates as exchanges report, from about 4:00 AM ET. Shortly after the reset, `day` may be empty or zero while `prevDay` still holds the last completed session.
- Plans: Starter and Developer get 15-min delayed data, Advanced gets real-time, Basic has no access.

**Python:**

```python
from massive import RESTClient
from massive.rest.models import SnapshotMarketType, TickerSnapshot

client = RESTClient()
snaps: list[TickerSnapshot] = client.get_snapshot_all(
    SnapshotMarketType.STOCKS,           # or "stocks"
    tickers=["AAPL", "MSFT", "BRK.B"],   # a list is joined with commas for you
)
for s in snaps:
    print(s.ticker, s.last_trade and s.last_trade.price, s.prev_day and s.prev_day.close)
```

**Response (JSON, per ticker) → Python attribute names:**

```json
{
  "ticker": "AAPL",
  "day":      {"o": 119.62, "h": 120.53, "l": 118.81, "c": 120.4229, "v": 28727868, "vw": 119.725, "dv": "28727868.0"},
  "prevDay":  {"o": 117.19, "h": 119.63, "l": 116.44, "c": 119.49,   "v": 110597265, "vw": 118.4998},
  "min":      {"o": 120.435, "h": 120.468, "l": 120.37, "c": 120.4201, "v": 270796, "vw": 120.4129, "av": 28724441, "n": 762, "t": 1684428720000},
  "lastTrade":{"p": 120.47, "s": 236, "x": 10, "i": "4046", "c": [14, 41], "t": 1605195918306274000},
  "lastQuote":{"p": 120.46, "s": 8, "P": 120.47, "S": 4, "t": 1605195918507251700},
  "todaysChange": 0.98,
  "todaysChangePerc": 0.82,
  "updated": 1605195918306274000
}
```

| JSON | Python (`TickerSnapshot`) | Meaning |
|---|---|---|
| `ticker` | `.ticker` | symbol |
| `day.{o,h,l,c,v,vw}` | `.day.open/.high/.low/.close/.volume/.vwap` (`Agg`) | current session's bar so far |
| `prevDay.c` | `.prev_day.close` | **previous session close**, the daily-change baseline |
| `min.c`, `min.t` | `.min.close`, `.min.timestamp` (ms) | latest minute bar |
| `lastTrade.p`, `.t` | `.last_trade.price`, `.last_trade.sip_timestamp` (**ns**) | last trade (Developer and up) |
| `lastQuote.p` / `.P` | `.last_quote.bid_price` / `.ask_price` | NBBO (Advanced) |
| `todaysChangePerc` | `.todays_change_percent` | % vs previous close |
| `updated` | `.updated` (**ns**) | last update time |
| `fmv` | `.fair_market_value` | Business plans only |

Every nested object is `Optional`. Missing blocks are `None`.

**Extracting a price** (robust across plans and times of day):

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class MassiveQuote:
    ticker: str
    price: float
    source_timestamp: float          # Unix seconds of the price itself
    previous_close: float | None

def quote_from_snapshot(s) -> MassiveQuote | None:
    """Best available price from a TickerSnapshot, or None if it has none."""
    price = ts = None
    if s.last_trade and s.last_trade.price:                 # Developer/Advanced
        price, ts = s.last_trade.price, to_unix_seconds(s.last_trade.sip_timestamp)
    elif s.min and s.min.close:                             # Starter: minute bar
        price, ts = s.min.close, to_unix_seconds(s.min.timestamp)
    elif s.day and s.day.close:                             # day bar so far
        price, ts = s.day.close, to_unix_seconds(s.updated)
    if not price or price <= 0:
        return None                                         # e.g. right after the daily reset
    prev = s.prev_day.close if s.prev_day and s.prev_day.close else None
    return MassiveQuote(s.ticker, float(price), ts or 0.0, prev)
```

Treat zero as "unknown", never as a price. After the daily reset `day.c` can be `0`.

### 4.2 Single-ticker snapshot

```
GET /v2/snapshot/locale/us/markets/stocks/tickers/{ticker}
```
```python
snap = client.get_snapshot_ticker("stocks", "AAPL")   # -> TickerSnapshot
```
Same shape as one element of §4.1. Prefer the batched call: one request per tick for the whole watchlist.

### 4.3 Unified Snapshot (v3, newer, multi-asset)

```
GET /v3/snapshot?ticker.any_of=AAPL,MSFT,NVDA&limit=250
```
```python
for u in client.list_universal_snapshots(type="stocks", ticker_any_of=["AAPL", "MSFT"], limit=250):
    print(u.ticker, u.session.price, u.session.previous_close, u.market_status)
```

- Up to **250 tickers** per call. The client follows `next_url` pagination for you.
- Returns friendlier, explicit fields: `session.price`, `session.previous_close`, `session.change_percent`, plus split changes for `early_trading_*`, `regular_trading_*` and `late_trading_*`, `last_trade.sip_timestamp` (ns), `market_status` (`open`, `closed`, `early_trading`, `late_trading`), `name`, `type`.
- Unknown tickers come back as an element with `error`/`message` set (e.g. `"DOES_NOT_EXIST"`) rather than failing the whole request. That is handy for validation.
- Same entitlement rules as the v2 snapshots (delayed vs real-time by plan).

Either endpoint works. The existing provider uses v2 `get_snapshot_all`, and the adaptation keeps it.

### 4.4 Last trade / last quote (one ticker each)

```python
t = client.get_last_trade("AAPL")   # GET /v2/last/trade/AAPL   → .price, .sip_timestamp (ns)
q = client.get_last_quote("AAPL")   # GET /v2/last/nbbo/AAPL    → .bid_price, .ask_price
```
These need the Trades (Developer+) and Quotes (Advanced) entitlements. They take one ticker per request, so they are unsuitable for polling a watchlist.

### 4.5 WebSocket streaming (Developer = delayed, Advanced = real-time)

Push-based trades and per-second/per-minute bars. Not used by FinAlly's Massive provider (it polls), but documented for completeness.

```python
from massive import WebSocketClient
from massive.websocket.models import WebSocketMessage, Feed, Market

ws = WebSocketClient(api_key="...", feed=Feed.RealTime, market=Market.Stocks)  # Feed.Delayed for 15-min
ws.subscribe("T.AAPL", "T.MSFT")     # trades; "T.*" = all symbols; "AM.AAPL" = minute bars; "A.AAPL" = second bars

def handle(msgs: list[WebSocketMessage]) -> None:
    for m in msgs:
        print(m.symbol, m.price, m.timestamp)   # trade timestamp in **ms**

ws.run(handle)          # blocking; `await ws.connect(handle)` is the asyncio variant
```

Raw protocol: after connecting, send `{"action":"auth","params":"<key>"}`, then `{"action":"subscribe","params":"T.AAPL,T.MSFT"}`. A trade message looks like `{"ev":"T","sym":"MSFT","p":114.125,"s":100,"x":4,"c":[0,12],"t":1536036818784,"q":3681328}`. Massive allows a limited number of concurrent connections per key (by default one per asset class), so use one shared connection.

---

## 5. End-of-day prices for many tickers

### 5.1 Grouped Daily, a.k.a. Daily Market Summary (one call = every US stock for a date)

The most efficient EOD endpoint, and it **works on Basic**: one request returns OHLCV for every US stock on a trading date. Filter it client-side to your tickers.

```
GET /v2/aggs/grouped/locale/us/market/stocks/{YYYY-MM-DD}?adjusted=true&include_otc=false
```

```python
from massive.rest.models import GroupedDailyAgg

bars: list[GroupedDailyAgg] = client.get_grouped_daily_aggs("2026-11-27", adjusted=True)
wanted = {"AAPL", "MSFT", "BRK.B"}
closes = {b.ticker: b.close for b in bars if b.ticker in wanted}
```

Response element: `{"T": "AAPL", "o": ..., "h": ..., "l": ..., "c": ..., "v": ..., "vw": ..., "n": ..., "t": <ms>}` maps to `.ticker/.open/.high/.low/.close/.volume/.vwap/.transactions/.timestamp`.

- A **non-trading day** (weekend or holiday) returns `resultsCount: 0`. Walk back day by day until you get results.
- On Basic, the latest day appears after the close; data are end-of-day, not intraday.
- `adjusted=true` (the default) is split-adjusted. Use it for comparisons across dates.

### 5.2 Previous Day Bar (per ticker)

```
GET /v2/aggs/ticker/{ticker}/prev?adjusted=true
```
```python
prev = client.get_previous_close_agg("AAPL")       # list[PreviousCloseAgg], usually one element
print(prev[0].close, prev[0].timestamp)            # timestamp: ms, start of that session
```
Available on every plan (EOD on Basic). It costs one request per ticker, so on Basic (5/min) prefer §5.1. The README shows a thread-pool pattern for paid plans:

```python
from concurrent.futures import ThreadPoolExecutor
client = RESTClient(maxsize=20)
with ThreadPoolExecutor(max_workers=20) as pool:
    prevs = list(pool.map(client.get_previous_close_agg, ["AAPL", "MSFT", "NVDA"]))
```

### 5.3 Daily Open/Close (per ticker, includes pre-market and after-hours)

```
GET /v1/open-close/{ticker}/{YYYY-MM-DD}?adjusted=true
```
```python
d = client.get_daily_open_close_agg("AAPL", "2026-11-27")
print(d.open, d.close, d.pre_market, d.after_hours)
```
Useful when you need the **after-hours last price** of a completed session.

### 5.4 Aggregates / bars over a date range (history)

```
GET /v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from}/{to}
```
```python
bars = list(client.list_aggs("AAPL", 1, "day", "2026-11-01", "2026-11-27", limit=50000))
```
FinAlly has no historical-price endpoint (charts accumulate from SSE), so this is reference only.

---

## 6. Symbol validation and reference data

PLAN.md §6 requires a side-effect-free lookup that tells **unsupported** symbols (`404 unknown_symbol`) apart from **transport failures** (`503 provider_unavailable`). Massive's reference endpoints are on **all plans**.

### 6.1 Ticker overview (one symbol)

```
GET /v3/reference/tickers/{ticker}
```
```python
from massive.exceptions import BadResponse

try:
    d = client.get_ticker_details("SPY")
    # d.market == "stocks", d.locale == "us", d.type in {"CS", "ETF", ...}, d.active, d.primary_exchange
except BadResponse as e:
    ...  # HTTP 404 here means "unknown ticker" → unknown_symbol
```

### 6.2 All tickers (filtered list, batch-friendly)

```
GET /v3/reference/tickers?ticker=AAPL&market=stocks&active=true
GET /v3/reference/tickers?ticker.any_of=...      (when supported)
GET /v3/reference/tickers?ticker.gte=A&ticker.lte=AB&market=stocks&limit=1000
```
```python
for t in client.list_tickers(market="stocks", active=True, ticker="AAPL", limit=1):
    print(t.ticker, t.type, t.primary_exchange, t.locale)
```

Sample element: `{"ticker":"A","name":"Agilent Technologies Inc.","market":"stocks","locale":"us","primary_exchange":"XNYS","type":"CS","active":true,"currency_name":"usd"}`.

**Type codes relevant to FinAlly** (full list: `client.get_ticker_types(asset_class="stocks")`):

| `type` | Meaning | FinAlly |
|---|---|---|
| `CS` | Common stock | supported |
| `ETF` | Exchange-traded fund | supported |
| `ADRC` | ADR common | US-listed stock; accept |
| `PFD`, `WARRANT`, `RIGHT`, `UNIT`, `FUND`, `ETN`, `ETV` … | other instruments | reject (`unknown_symbol`) unless the owner widens scope |
| crypto `X:`, FX `C:`, indices `I:` | other markets (`market != "stocks"`) | reject |

Rule used by the Massive `SymbolLookup` adapter: `market == "stocks" and locale == "us" and active and type in {"CS", "ETF", "ADRC"}`.

### 6.3 Market status and holidays

```python
st = client.get_market_status()      # GET /v1/marketstatus/now
# st.market: "open" | "closed" | "extended-hours"; st.early_hours; st.after_hours; st.exchanges.nyse …
hol = client.get_market_holidays()   # GET /v1/marketstatus/upcoming
```
FinAlly does **not** use these: PLAN.md uses an offline NYSE calendar (`holidays` package plus built-in early closes) so market state never depends on a provider.

---

## 7. Errors

| Situation | What you see | FinAlly mapping |
|---|---|---|
| No key at construction | `massive.exceptions.AuthError` | startup error (factory requires the key for `massive`) |
| HTTP 401 / 403 (bad key, or plan lacks the endpoint, e.g. snapshots on Basic) | `massive.exceptions.BadResponse` (message carries the status/body) | provider `disconnected` + error log; `403 NOT_AUTHORIZED` on snapshots means "upgrade plan" |
| HTTP 404 on `/v3/reference/tickers/{t}` | `BadResponse` | `unknown_symbol` |
| HTTP 429 | retried by urllib3 (`retries`), then `BadResponse` / `MaxRetryError` | `provider_unavailable` (lookup) / skip tick (poll) |
| Timeout, DNS, connection reset | `urllib3.exceptions.*` (`MaxRetryError`, `ReadTimeoutError` …) | `provider_unavailable` / provider `disconnected` |
| Unknown ticker inside `get_snapshot_all` | simply **absent** from the result list | keep the cached price; the ticker stays `pending`/`stale` |
| Unknown ticker in v3 unified snapshot | element with `error`, `message` | `unknown_symbol` |

Wrap every call so one failed poll never kills the loop:

```python
import asyncio, logging
from massive.exceptions import BadResponse

log = logging.getLogger(__name__)

async def fetch_snapshots(client, tickers: list[str], timeout: float = 5.0):
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(client.get_snapshot_all, "stocks", tickers=tickers),
            timeout=timeout,
        )
    except (BadResponse, asyncio.TimeoutError, OSError, Exception) as e:  # noqa: BLE001
        log.warning("Massive snapshot failed: %s", e)
        return None          # caller marks provider disconnected; retries next interval
```

(`asyncio.wait_for` stops waiting, but the worker thread runs on until the client's own `read_timeout`. Set `read_timeout` to about the same value so threads don't pile up.)

---

## 8. Putting it together: polling loop sketch

This is how the `massive` provider uses the API: one snapshot request per interval for every tracked ticker.

```python
import asyncio, time
from massive import RESTClient

class MassivePoller:
    def __init__(self, api_key: str, interval: float = 15.0):
        self._client = RESTClient(api_key=api_key, connect_timeout=5, read_timeout=5)
        self._interval = interval
        self._tickers: set[str] = set()

    async def run(self, on_quote, on_status):
        while True:
            if self._tickers:
                snaps = await fetch_snapshots(self._client, sorted(self._tickers))
                if snaps is None:
                    on_status("disconnected")
                else:
                    on_status("connected")
                    received_at = time.time()
                    for s in snaps:
                        q = quote_from_snapshot(s)
                        if q:
                            on_quote(q, received_at)
            await asyncio.sleep(self._interval)
```

Interval guidance: **Basic: unusable** (no snapshots). On paid plans calls are unlimited; 2–5s is reasonable, and the default stays 15s to be gentle. Remember that Starter and Developer data are 15 minutes old whatever the interval.

---

## 9. Quick reference

| Need | Endpoint | Python | Tickers/request | Plan |
|---|---|---|---|---|
| Live price, many tickers | `GET /v2/snapshot/locale/us/markets/stocks/tickers` | `get_snapshot_all("stocks", tickers=[...])` | all | Starter+ (delayed), Advanced (real-time) |
| Live price, many (v3) | `GET /v3/snapshot` | `list_universal_snapshots(ticker_any_of=[...])` | ≤250/page | Starter+ |
| Previous close, many | snapshot `prevDay.c` | `s.prev_day.close` | all | Starter+ |
| EOD close, all stocks | `GET /v2/aggs/grouped/locale/us/market/stocks/{date}` | `get_grouped_daily_aggs(date)` | all | **Basic** + |
| Previous close, one | `GET /v2/aggs/ticker/{t}/prev` | `get_previous_close_agg(t)` | 1 | Basic + |
| Pre/after-hours of a day | `GET /v1/open-close/{t}/{date}` | `get_daily_open_close_agg(t, date)` | 1 | Basic + |
| Validate symbol | `GET /v3/reference/tickers/{t}` | `get_ticker_details(t)` | 1 | Basic + |
| Streaming trades | `wss://socket.massive.com/stocks`, `T.<sym>` | `WebSocketClient` | many | Developer (delayed), Advanced |

**Sources:** massive.com/pricing; massive.com/docs/rest/stocks/snapshots/{full-market-snapshot, single-ticker-snapshot, unified-snapshot}; …/aggregates/{daily-market-summary, previous-day-bar}; …/tickers/{all-tickers, ticker-overview}; …/market-operations/market-status; massive.com/docs/websocket/stocks/trades; github.com/massive-com/client-python (`massive/rest/snapshot.py`, `models/snapshot.py`, `models/trades.py`, `models/aggs.py`, `rest/base.py`, `exceptions.py`); pypi.org/project/massive.
