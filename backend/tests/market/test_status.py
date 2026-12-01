"""Pure freshness rules (design §5 decision table)."""

from datetime import date

import pytest

from app.market import market_hours as mh
from app.market.models import (
    CLOSED,
    OPEN_REGULAR,
    BaselineStatus,
    PriceStatus,
    ProviderStatus,
    Quote,
)
from app.market.status import (
    StatusContext,
    build_view,
    compute_status,
    daily_change,
    exact_change,
    round_pct,
)

from .conftest import et

WED = date(2026, 11, 25)


def ctx(*, name="yahoo", status=ProviderStatus.CONNECTED, gen=1, market=OPEN_REGULAR, now=None):
    now = now if now is not None else et(2026, 11, 25, 11)
    return StatusContext(
        provider_name=name,
        provider_status=status,
        generation=gen,
        market=market,
        last_session=mh.last_completed_session(now),
        expected_trading_date=mh.current_trading_date(now),
        now=now,
    )


def q(**kw):
    base = dict(
        ticker="AAPL", price=190.0, previous_price=190.0, source_timestamp=et(2026, 11, 25, 10)
    )
    base.update(kw)
    return Quote(**base)


def test_pending():
    assert compute_status(Quote("AAPL"), ctx()) is PriceStatus.PENDING


def test_simulator_always_live():
    assert (
        compute_status(q(verified_generation=None), ctx(name="simulator", gen=9))
        is PriceStatus.LIVE
    )


def test_generation_mismatch_is_stale():
    assert compute_status(q(verified_generation=1), ctx(gen=2)) is PriceStatus.STALE


@pytest.mark.parametrize(
    "status,expected",
    [
        (ProviderStatus.CONNECTED, PriceStatus.LIVE),
        (ProviderStatus.RECONNECTING, PriceStatus.STALE),
        (ProviderStatus.DISCONNECTED, PriceStatus.STALE),
        (ProviderStatus.DEGRADED, PriceStatus.STALE),
    ],
)
def test_open_market_depends_on_provider(status, expected):
    assert compute_status(q(verified_generation=1), ctx(status=status)) is expected


def test_closed_continuous_coverage_through_close_is_live():
    now = et(2026, 11, 25, 21)
    quote = q(verified_generation=1, verified_since=et(2026, 11, 25, 19))
    assert compute_status(quote, ctx(market=CLOSED, now=now)) is PriceStatus.LIVE


def test_closed_verified_after_close_without_evidence_is_stale():
    now = et(2026, 11, 25, 21)
    quote = q(verified_generation=1, verified_since=et(2026, 11, 25, 20, 30))
    assert compute_status(quote, ctx(market=CLOSED, now=now)) is PriceStatus.STALE


def test_closed_session_evidence_is_live_even_when_disconnected():
    now = et(2026, 11, 28, 10)
    quote = q(verified_generation=1, verified_since=now, session_evidence=date(2026, 11, 27))
    c = ctx(market=CLOSED, now=now, status=ProviderStatus.DISCONNECTED)
    assert compute_status(quote, c) is PriceStatus.LIVE


def test_closed_older_session_evidence_is_stale():
    now = et(2026, 11, 28, 10)
    quote = q(verified_generation=1, verified_since=now, session_evidence=WED)
    assert compute_status(quote, ctx(market=CLOSED, now=now)) is PriceStatus.STALE


def test_daily_change_requires_dated_positive_baseline():
    assert (
        daily_change(q(previous_close=180.0, previous_close_for_trading_date=WED), WED)[1]
        is BaselineStatus.READY
    )
    assert daily_change(
        q(previous_close=180.0, previous_close_for_trading_date=date(2026, 11, 24)), WED
    ) == (None, BaselineStatus.PENDING)
    assert daily_change(q(previous_close=None), WED) == (None, BaselineStatus.PENDING)
    assert (
        daily_change(Quote("AAPL", previous_close=1.0, previous_close_for_trading_date=WED), WED)[0]
        is None
    )


def test_build_view_fields():
    quote = q(
        price=190.52,
        previous_price=190.41,
        previous_close=189.10,
        previous_close_for_trading_date=WED,
        verified_generation=1,
    )
    v = build_view(quote, ctx(now=et(2026, 11, 25, 10, 0, 3)))
    assert v.change == 0.11 and v.direction == "up"
    assert v.change_percent == 0.0578
    assert v.daily_change_percent == 0.7509
    assert v.age_seconds == 3.0
    assert v.status is PriceStatus.LIVE and v.baseline_status is BaselineStatus.READY


def test_build_view_hides_undated_baseline_and_pending_fields():
    v = build_view(
        q(
            previous_close=150.0,
            previous_close_for_trading_date=date(2026, 11, 1),
            verified_generation=1,
        ),
        ctx(),
    )
    assert v.previous_close is None and v.daily_change_percent is None
    p = build_view(Quote("PYPL"), ctx())
    assert (p.price, p.change, p.change_percent, p.direction, p.age_seconds) == (None,) * 5


def test_rounding_helpers():
    assert round_pct(0.00005) == 0.0001  # half-up
    assert round_pct(-1.23456) == -1.2346
    assert round_pct(None) is None
    assert exact_change(190.52, 190.41) == 0.11
