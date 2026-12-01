"""SymbolLookup adapters: unknown vs 503 vs supported-without-price; no side effects."""

from datetime import date

import pytest

from app.market.cache import PriceCache
from app.market.errors import InvalidTickerError, ProviderUnavailableError
from app.market.interface import install_lookup
from app.market.market_hours import NyseCalendar
from app.market.models import PriceStatus, ProviderStatus, UpdateResult
from app.market.yahoo_client import YahooLookup
from app.market.yahoo_quotes import YahooQuoteClient

from .conftest import et

WED = date(2026, 11, 25)


def yrow(symbol, **kw):
    r = {
        "symbol": symbol,
        "quoteType": "EQUITY",
        "market": "us_market",
        "exchange": "NMS",
        "regularMarketPrice": 60.0,
        "regularMarketTime": et(2026, 11, 25, 10, 59),
        "regularMarketPreviousClose": 59.0,
    }
    r.update(kw)
    return r


def yclient(rows=None, exc=None, calls=None):
    def f(url, params, timeout):
        if calls is not None:
            calls.append(params["symbols"])
        if exc:
            raise exc
        return {"quoteResponse": {"result": rows or []}}

    return YahooQuoteClient(fetch_json=f)


async def test_yahoo_lookup_classifies(yahoo_cache, clock):
    rows = [
        yrow("PYPL"),
        yrow("SPY", quoteType="ETF"),
        yrow("BTC-USD", quoteType="CRYPTOCURRENCY", market="ccc_market"),
        yrow("NOPX", regularMarketPrice=None),
    ]
    lk = YahooLookup(yclient(rows), yahoo_cache, clock=clock)
    batch = await lk.lookup(["pypl", "SPY", "BTC-USD", "NOPX", "ZZZZQ"])
    assert batch.unknown == frozenset({"BTC.USD", "ZZZZQ"})
    p = batch.found["PYPL"]
    assert (p.price, p.previous_close, p.previous_close_for_trading_date) == (60.0, 59.0, WED)
    assert batch.found["SPY"].instrument_type == "ETF"
    assert batch.found["NOPX"].price is None  # supported, no eligible price → trade 409
    assert yahoo_cache.tracked() == []  # no side effects


async def test_yahoo_lookup_failure_is_503(yahoo_cache):
    with pytest.raises(ProviderUnavailableError):
        await YahooLookup(yclient(exc=OSError("rate limited")), yahoo_cache).lookup(["AAPL"])


async def test_lookup_rejects_bad_grammar(yahoo_cache):
    with pytest.raises(InvalidTickerError):
        await YahooLookup(yclient(), yahoo_cache).lookup(["$$$"])


async def test_provisional_quote_eligibility_follows_cache_rules(yahoo_cache, clock):
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    batch = await YahooLookup(yclient([yrow("PYPL")]), yahoo_cache, clock=clock).lookup(["PYPL"])
    q = batch.found["PYPL"].as_quote()
    assert yahoo_cache.evaluate(q) is PriceStatus.LIVE
    yahoo_cache.begin_coverage_gap("disconnect")  # lookup straddled a gap
    assert yahoo_cache.evaluate(q) is PriceStatus.STALE


async def test_closed_market_provisional_needs_latest_session(clock):
    clock.t = et(2026, 11, 28, 10)  # Saturday
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    fri = yrow(
        "PYPL",
        regularMarketTime=et(2026, 11, 27, 12, 59),
        postMarketPrice=60.5,
        postMarketTime=et(2026, 11, 27, 16, 59),
    )
    old = yrow("OLDX", regularMarketTime=et(2026, 11, 25, 15, 59))
    batch = await YahooLookup(yclient([fri, old]), cache, clock=clock).lookup(["PYPL", "OLDX"])
    assert batch.found["PYPL"].price == 60.5
    assert cache.evaluate(batch.found["PYPL"].as_quote()) is PriceStatus.LIVE
    assert cache.evaluate(batch.found["OLDX"].as_quote()) is PriceStatus.STALE


async def test_install_lookup_respects_generation_and_newer_quotes(yahoo_cache, clock):
    batch = await YahooLookup(yclient([yrow("PYPL")]), yahoo_cache, clock=clock).lookup(["PYPL"])
    res = batch.found["PYPL"]
    yahoo_cache.track("PYPL")
    yahoo_cache.update("PYPL", 61.0, source_timestamp=clock())  # newer stream tick
    assert install_lookup(yahoo_cache, res) is UpdateResult.CONFIRMED
    assert yahoo_cache.get("PYPL").price == 61.0
    yahoo_cache.begin_coverage_gap("x")
    assert install_lookup(yahoo_cache, res) is UpdateResult.REJECTED


async def test_install_lookup_without_price_sets_baseline_only(yahoo_cache, clock):
    batch = await YahooLookup(
        yclient([yrow("NOPX", regularMarketPrice=None)]), yahoo_cache, clock=clock
    ).lookup(["NOPX"])
    yahoo_cache.track("NOPX")
    assert install_lookup(yahoo_cache, batch.found["NOPX"]) is UpdateResult.REJECTED
    assert yahoo_cache.get("NOPX").price is None
