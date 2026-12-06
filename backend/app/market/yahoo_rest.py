"""Batched Yahoo Finance REST lookups (validation, seeding, coverage refresh).

One request to Yahoo's ``v7/finance/quote`` endpoint (through yfinance's
session/crumb handling) returns quote type, exchange, latest price including
extended hours and the previous close for up to 50 symbols. Every call runs in
a worker thread (yfinance REST is synchronous) under a 5 second timeout.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import replace

from . import market_hours
from .interface import ProviderUnavailableError, SymbolLookup
from .models import LookupResult
from .symbols import from_yahoo, to_yahoo

logger = logging.getLogger(__name__)

YAHOO_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
REST_TIMEOUT = 5.0
BATCH_SIZE = 50
SUPPORTED_QUOTE_TYPES = {"EQUITY", "ETF"}
# Yahoo exchange codes for US listings (Nasdaq tiers, NYSE, NYSE American, NYSE Arca, Cboe BZX).
US_EXCHANGES = {"NMS", "NGM", "NCM", "NAS", "NYQ", "NYS", "ASE", "PCX", "BTS", "BATS"}

RawFetcher = Callable[[list[str]], list[dict]]


def _default_fetch(yahoo_symbols: list[str]) -> list[dict]:
    """Synchronous batched quote request. Runs in a worker thread."""
    from yfinance.data import YfData

    data = YfData().get_raw_json(
        YAHOO_QUOTE_URL,
        params={"symbols": ",".join(yahoo_symbols), "formatted": "false"},
        timeout=REST_TIMEOUT,
    )
    return list(((data or {}).get("quoteResponse") or {}).get("result") or [])


def is_supported(raw: dict) -> bool:
    quote_type = str(raw.get("quoteType") or "").upper()
    if quote_type not in SUPPORTED_QUOTE_TYPES:
        return False
    exchange = str(raw.get("exchange") or "").upper()
    return exchange in US_EXCHANGES


def _num(raw: dict, key: str) -> float | None:
    v = raw.get(key)
    if isinstance(v, dict):  # formatted payloads: {"raw": ..., "fmt": ...}
        v = v.get("raw")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def parse_quote(raw: dict, now: float) -> LookupResult:
    """Turn one v7 quote dict into a LookupResult (generation filled in by the caller)."""
    ticker = from_yahoo(str(raw.get("symbol", "")))
    supported = is_supported(raw)
    candidates = []
    for p_key, t_key in (
        ("regularMarketPrice", "regularMarketTime"),
        ("postMarketPrice", "postMarketTime"),
        ("preMarketPrice", "preMarketTime"),
    ):
        price, ts = _num(raw, p_key), _num(raw, t_key)
        if price is not None and ts is not None:
            candidates.append((ts, price))
    price = ts = None
    if candidates:
        ts, price = max(candidates)

    # Baseline: which trading date does the previous close apply to?
    prev_close = prev_date = None
    rmt = _num(raw, "regularMarketTime")
    expected = market_hours.expected_baseline_date(now)
    if rmt is not None:
        rmt_date = market_hours.et_date(rmt)
        if rmt_date == expected:
            prev_close = _num(raw, "regularMarketPreviousClose")
            prev_date = expected if prev_close else None
        elif rmt_date == market_hours.previous_trading_day(expected):
            # The expected session has no regular trade yet: its baseline is the last close.
            prev_close = _num(raw, "regularMarketPrice")
            prev_date = expected if prev_close else None
        else:
            prev_close = _num(raw, "regularMarketPreviousClose")
            prev_date = rmt_date if prev_close else None

    return LookupResult(
        ticker=ticker,
        supported=supported,
        price=price if supported else None,
        source_timestamp=ts,
        previous_close=prev_close,
        previous_close_date=prev_date,
        quote_type=raw.get("quoteType"),
        exchange=raw.get("exchange"),
        source="yahoo",
        session_date=market_hours.et_date(ts) if ts is not None else None,
        fetched_at=now,
    )


class YahooRestClient:
    """Async wrapper around the batched quote request."""

    def __init__(
        self,
        fetch: RawFetcher | None = None,
        timeout: float = REST_TIMEOUT,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._fetch = fetch or _default_fetch
        self._timeout = timeout
        self._clock = clock

    async def fetch_quotes(self, tickers: Iterable[str]) -> dict[str, LookupResult]:
        """Return results keyed by canonical ticker. Symbols Yahoo does not return
        come back as ``supported=False``. Raises ProviderUnavailableError on failure."""
        tickers = list(dict.fromkeys(tickers))
        results: dict[str, LookupResult] = {}
        for i in range(0, len(tickers), BATCH_SIZE):
            chunk = tickers[i : i + BATCH_SIZE]
            try:
                raws = await asyncio.wait_for(
                    asyncio.to_thread(self._fetch, [to_yahoo(t) for t in chunk]),
                    timeout=self._timeout,
                )
            except Exception as exc:  # timeout, network, HTTP 429, bad JSON
                raise ProviderUnavailableError(str(exc) or type(exc).__name__) from exc
            now = self._clock()
            for raw in raws:
                try:
                    r = parse_quote(raw, now)
                except Exception:  # pragma: no cover - defensive
                    logger.warning("Unparseable Yahoo quote: %r", raw)
                    continue
                if r.ticker in chunk:
                    results[r.ticker] = r
            for t in chunk:
                results.setdefault(t, LookupResult(ticker=t, supported=False, source="yahoo",
                                                   fetched_at=now))
        return results


class YahooSymbolLookup(SymbolLookup):
    """SymbolLookup for the Yahoo provider; stamps results with the coverage generation."""

    def __init__(self, rest: YahooRestClient, generation: Callable[[], int]) -> None:
        self._rest = rest
        self._generation = generation

    async def lookup(self, tickers: list[str]) -> dict[str, LookupResult]:
        gen = self._generation()
        results = await self._rest.fetch_quotes(tickers)
        return {t: replace(r, generation=gen) for t, r in results.items()}
