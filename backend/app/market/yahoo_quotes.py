"""Yahoo REST quotes via yfinance's session (v7 quote endpoint, batched).

One function serves validation (lookup), seeding, coverage recovery, baseline refresh
and the simulator's live seeds.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from . import market_hours as mh
from .errors import ProviderUnavailableError
from .symbols import from_yahoo, to_yahoo

logger = logging.getLogger(__name__)

QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
SUPPORTED_TYPES = frozenset({"EQUITY", "ETF"})
REST_TIMEOUT = 5.0


@dataclass(frozen=True, slots=True)
class YahooRestQuote:
    ticker: str  # canonical
    quote_type: str | None
    market: str | None
    exchange: str | None
    price: float | None  # latest of pre / regular / post
    price_time: float | None  # Unix seconds of that price
    regular_price: float | None
    regular_time: float | None
    regular_previous_close: float | None

    @property
    def supported(self) -> bool:
        return self.quote_type in SUPPORTED_TYPES and self.market == "us_market"

    def baseline_for(self, expected: date) -> tuple[float | None, date | None]:
        """Previous close that applies to trading date `expected` (dated baselines).

        regular session dated `expected`  → regularMarketPreviousClose
        regular session = the day before  → that session's close (regularMarketPrice);
                                            the pre-market case 04:00–09:30
        anything older                    → unknown (stays pending, retried)
        """
        rdate = mh.session_for_timestamp(self.regular_time)
        if rdate == expected and self.regular_previous_close:
            return self.regular_previous_close, expected
        if rdate is not None and rdate == mh.previous_trading_day(expected) and self.regular_price:
            return self.regular_price, expected
        return None, None

    @property
    def session_evidence(self) -> date | None:
        return mh.session_for_timestamp(self.price_time)


def _f(v) -> float | None:
    """Positive float or None. Yahoo uses 0/absent for unknown."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 and x == x and x != float("inf") else None


def parse_quote(row: dict) -> YahooRestQuote:
    try:
        hint = int(row.get("priceHint") or 2)
    except (TypeError, ValueError):
        hint = 2
    digits = max(2, min(hint, 6))
    legs = [
        (_f(row.get(f"{k}Price")), _f(row.get(f"{k}Time")))
        for k in ("preMarket", "regularMarket", "postMarket")
    ]
    legs = [(p, t) for p, t in legs if p and t]
    price, ptime = max(legs, key=lambda pt: pt[1]) if legs else (None, None)

    def rnd(x: float | None) -> float | None:
        return round(x, digits) if x is not None else None

    return YahooRestQuote(
        ticker=from_yahoo(row["symbol"]),
        quote_type=row.get("quoteType"),
        market=row.get("market"),
        exchange=row.get("fullExchangeName") or row.get("exchange"),
        price=rnd(price),
        price_time=ptime,
        regular_price=rnd(_f(row.get("regularMarketPrice"))),
        regular_time=_f(row.get("regularMarketTime")),
        regular_previous_close=rnd(_f(row.get("regularMarketPreviousClose"))),
    )


class YahooQuoteClient:
    def __init__(
        self,
        fetch_json: Callable[[str, dict, float], dict] | None = None,
        timeout: float = REST_TIMEOUT,
    ) -> None:
        self._fetch_json = fetch_json or _yf_fetch_json
        self._timeout = timeout

    async def fetch(self, tickers: Sequence[str]) -> dict[str, YahooRestQuote]:
        """Canonical tickers → quotes for the symbols Yahoo returned.

        Raises ProviderUnavailableError if the call itself fails (timeout, network,
        HTTP error, rate limit, malformed response)."""
        if not tickers:
            return {}
        params = {
            "symbols": ",".join(to_yahoo(t) for t in tickers),
            "formatted": "false",
            "lang": "en-US",
            "region": "US",
        }
        try:
            js = await asyncio.wait_for(
                asyncio.to_thread(self._fetch_json, QUOTE_URL, params, self._timeout),
                timeout=self._timeout,
            )
        except Exception as e:
            raise ProviderUnavailableError(type(e).__name__) from e
        rows = (
            ((js or {}).get("quoteResponse") or {}).get("result") if isinstance(js, dict) else None
        )
        if not isinstance(rows, list):
            raise ProviderUnavailableError("malformed quote response")
        wanted = set(tickers)
        out: dict[str, YahooRestQuote] = {}
        for row in rows:
            if isinstance(row, dict) and row.get("symbol"):
                try:
                    q = parse_quote(row)
                except Exception:
                    logger.warning("Unparseable Yahoo quote row for %s", row.get("symbol"))
                    continue
                if q.ticker in wanted:
                    out[q.ticker] = q
        return out


def _yf_fetch_json(url: str, params: dict, timeout: float) -> dict:
    """Runs in a worker thread. yfinance handles cookies/crumb and impersonation."""
    from yfinance.data import YfData

    return YfData().get_raw_json(url, params=params, timeout=timeout)
