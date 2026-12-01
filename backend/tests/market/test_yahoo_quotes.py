"""Batched Yahoo REST quotes: parsing, classification, baselines, timeouts."""

import time
from datetime import date

import pytest

from app.market.errors import ProviderUnavailableError
from app.market.yahoo_quotes import YahooQuoteClient, parse_quote

from .conftest import et

WED = date(2026, 11, 25)


def row(symbol="AAPL", **kw):
    r = {
        "symbol": symbol,
        "quoteType": "EQUITY",
        "market": "us_market",
        "exchange": "NMS",
        "priceHint": 2,
        "regularMarketPrice": 190.52,
        "regularMarketTime": et(2026, 11, 25, 15, 59),
        "regularMarketPreviousClose": 189.10,
    }
    r.update(kw)
    return r


def client(rows=None, exc=None, calls=None):
    def fetch(url, params, timeout):
        if calls is not None:
            calls.append(params)
        if exc:
            raise exc
        return {"quoteResponse": {"result": rows or [], "error": None}}

    return YahooQuoteClient(fetch_json=fetch)


def test_latest_leg_wins():
    q = parse_quote(
        row(
            postMarketPrice=190.8,
            postMarketTime=et(2026, 11, 25, 19),
            preMarketPrice=189.75,
            preMarketTime=et(2026, 11, 25, 7),
        )
    )
    assert q.price == 190.8 and q.price_time == et(2026, 11, 25, 19)
    assert q.session_evidence == WED


def test_zero_and_missing_fields_are_unknown():
    q = parse_quote({"symbol": "X", "regularMarketPrice": 0, "regularMarketPreviousClose": 0})
    assert q.price is None and q.regular_previous_close is None and not q.supported


@pytest.mark.parametrize(
    "kw,ok",
    [
        ({}, True),
        ({"quoteType": "ETF"}, True),
        ({"quoteType": "CRYPTOCURRENCY", "market": "ccc_market"}, False),
        ({"quoteType": "INDEX"}, False),
        ({"market": "gb_market"}, False),
        ({"quoteType": None}, False),
    ],
)
def test_supported(kw, ok):
    assert parse_quote(row(**kw)).supported is ok


def test_baseline_for_same_day():
    assert parse_quote(row()).baseline_for(WED) == (189.10, WED)


def test_baseline_for_premarket_uses_previous_session_close():
    # Thu 07:00: regular session data is still Wednesday's → Wednesday's close is Thursday's baseline.
    q = parse_quote(row())
    assert q.baseline_for(date(2026, 11, 27)) == (
        190.52,
        date(2026, 11, 27),
    )  # Fri after Thanksgiving


def test_baseline_for_older_data_is_unknown():
    q = parse_quote(row(regularMarketTime=et(2026, 11, 20, 15)))
    assert q.baseline_for(WED) == (None, None)


async def test_fetch_batches_and_maps_symbols():
    calls = []
    out = await client(
        [row("BRK-B"), row("SPY", quoteType="ETF"), row("EXTRA")], calls=calls
    ).fetch(["BRK.B", "SPY"])
    assert calls[0]["symbols"] == "BRK-B,SPY"
    assert set(out) == {"BRK.B", "SPY"}


async def test_fetch_empty_makes_no_call():
    calls = []
    assert await client(calls=calls).fetch([]) == {}
    assert calls == []


@pytest.mark.parametrize("exc", [ConnectionError("down"), RuntimeError("429 Too Many Requests")])
async def test_fetch_failure_is_provider_unavailable(exc):
    with pytest.raises(ProviderUnavailableError):
        await client(exc=exc).fetch(["AAPL"])


async def test_malformed_response_is_provider_unavailable():
    c = YahooQuoteClient(fetch_json=lambda *a: {"nope": 1})
    with pytest.raises(ProviderUnavailableError):
        await c.fetch(["AAPL"])


async def test_timeout_is_enforced():
    c = YahooQuoteClient(fetch_json=lambda *a: time.sleep(0.5), timeout=0.05)
    t0 = time.monotonic()
    with pytest.raises(ProviderUnavailableError, match="TimeoutError"):
        await c.fetch(["AAPL"])
    assert time.monotonic() - t0 < 0.4


async def test_bad_rows_skipped():
    out = await client(
        [
            {"symbol": "AAPL", "priceHint": "x", "regularMarketPrice": 1, "regularMarketTime": 1},
            "junk",
            {"no": "symbol"},
        ]
    ).fetch(["AAPL"])
    assert out["AAPL"].regular_price == 1.0
