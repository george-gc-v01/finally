from datetime import date

from app.market.models import (
    BaselineStatus,
    LookupResult,
    PriceStatus,
    Quote,
    QuoteView,
)


def _view(**kw) -> QuoteView:
    base = dict(
        ticker="AAPL",
        price=190.52,
        previous_price=190.41,
        change=0.11,
        change_percent=0.0578,
        direction="up",
        previous_close=189.1,
        daily_change_percent=0.7509,
        baseline_status=BaselineStatus.READY,
        source="yahoo",
        source_timestamp=1.0,
        received_at=1.2,
        age_seconds=0.4,
        status=PriceStatus.LIVE,
    )
    base.update(kw)
    return QuoteView(**base)


def test_sse_dict_matches_plan_fields():
    d = _view().to_sse_dict()
    assert set(d) == {
        "ticker",
        "price",
        "previous_price",
        "change",
        "change_percent",
        "direction",
        "previous_close",
        "daily_change_percent",
        "baseline_status",
        "source",
        "source_timestamp",
        "received_at",
        "age_seconds",
        "status",
    }
    assert d["status"] == "live" and d["baseline_status"] == "ready"


def test_watchlist_dict_matches_plan_fields():
    d = _view().to_watchlist_dict()
    assert list(d) == [
        "ticker",
        "price",
        "previous_price",
        "previous_close",
        "daily_change_percent",
        "direction",
        "status",
        "age_seconds",
    ]


def test_quote_is_immutable_and_with_copies():
    q = Quote("AAPL")
    q2 = q.with_(price=1.0)
    assert q.price is None and q2.price == 1.0


def _lookup(price):
    return LookupResult(
        symbol="PYPL",
        instrument_type="EQUITY",
        exchange="NMS",
        price=price,
        source="yahoo",
        source_timestamp=10.0,
        previous_close=59.0,
        previous_close_for_trading_date=date(2026, 11, 25),
        fetched_at=11.0,
        generation=3,
        session_evidence=date(2026, 11, 25),
    )


def test_lookup_as_quote_with_price():
    q = _lookup(60.0).as_quote()
    assert (q.price, q.verified_generation, q.verified_since, q.received_at) == (
        60.0,
        3,
        11.0,
        11.0,
    )


def test_lookup_as_quote_without_price_is_unverified():
    q = _lookup(None).as_quote()
    assert q.price is None and q.verified_generation is None and q.verified_since is None
