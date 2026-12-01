"""PriceCache rules (design §6.3), provider state, degraded detection, coverage."""

import math
from datetime import date

import pytest

from app.market.cache import PriceCache
from app.market.market_hours import NyseCalendar
from app.market.models import BaselineStatus, PriceStatus, ProviderStatus, UpdateResult

from .conftest import et

WED = date(2026, 11, 25)


# ── membership ────────────────────────────────────────────────────────────────
def test_track_creates_pending_and_is_idempotent(yahoo_cache):
    v0 = yahoo_cache.version
    assert yahoo_cache.track("AAPL") is True
    assert yahoo_cache.track("AAPL") is False
    assert yahoo_cache.version == v0 + 1
    assert yahoo_cache.view("AAPL").status is PriceStatus.PENDING
    assert yahoo_cache.tracked() == ["AAPL"] and "AAPL" in yahoo_cache and len(yahoo_cache) == 1


def test_untrack_bumps_version(yahoo_cache, clock):
    """Review §4.4: removal must reach SSE clients on the next tick."""
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    v = yahoo_cache.version
    assert yahoo_cache.untrack("AAPL") is True
    assert yahoo_cache.version == v + 1
    assert yahoo_cache.untrack("AAPL") is False
    assert yahoo_cache.get("AAPL") is None


def test_tracking_order_preserved(yahoo_cache):
    for t in ["MSFT", "AAPL", "NVDA"]:
        yahoo_cache.track(t)
    assert yahoo_cache.tracked() == ["MSFT", "AAPL", "NVDA"]


# ── update rules ──────────────────────────────────────────────────────────────
def test_update_untracked_is_rejected(yahoo_cache):
    """Review §4.3: providers can never (re)create membership."""
    assert yahoo_cache.update("AAPL", 190.0, source_timestamp=1.0) is UpdateResult.REJECTED
    assert yahoo_cache.get("AAPL") is None


@pytest.mark.parametrize("bad", [None, 0, 0.0, -1.0, math.nan, math.inf, -math.inf])
def test_invalid_prices_rejected(yahoo_cache, clock, bad):
    """Review §4.5: unknown is never zero; NaN never reaches JSON."""
    yahoo_cache.track("AAPL")
    assert yahoo_cache.update("AAPL", bad, source_timestamp=clock()) is UpdateResult.REJECTED
    assert yahoo_cache.get("AAPL").price is None


def test_precision_preserved(yahoo_cache, clock):
    """Review §4.5: no cent rounding in the cache."""
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 190.12345, source_timestamp=clock())
    assert yahoo_cache.get("AAPL").price == 190.12345


def test_zero_source_timestamp_is_not_replaced(yahoo_cache):
    """Review §4.5: `timestamp or time.time()` treated 0.0 as missing."""
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 1.0, source_timestamp=0.0, received_at=5.0)
    q = yahoo_cache.get("AAPL")
    assert q.source_timestamp == 0.0 and q.received_at == 5.0


def test_first_update_is_flat_then_direction(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    assert yahoo_cache.view("AAPL").direction == "flat"
    yahoo_cache.update("AAPL", 189.0, source_timestamp=clock() + 1)
    v = yahoo_cache.view("AAPL")
    assert (v.previous_price, v.direction, v.change) == (190.0, "down", -1.0)


def test_older_rest_result_confirms_without_overwriting(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 191.0, source_timestamp=clock() - 1)  # stream tick
    r = yahoo_cache.update(
        "AAPL", 190.0, source_timestamp=clock() - 30, generation=yahoo_cache.coverage_generation
    )
    assert r is UpdateResult.CONFIRMED and yahoo_cache.get("AAPL").price == 191.0


def test_obsolete_generation_rejected(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    g = yahoo_cache.coverage_generation
    yahoo_cache.begin_coverage_gap("test")
    assert (
        yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(), generation=g)
        is UpdateResult.REJECTED
    )


def test_unchanged_update_does_not_bump_version(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(), received_at=clock())
    v = yahoo_cache.version
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(), received_at=clock())
    assert yahoo_cache.version == v


def test_verified_since_kept_within_generation(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(), received_at=clock())
    first = clock()
    clock.advance(30)
    yahoo_cache.update("AAPL", 190.5, source_timestamp=clock(), received_at=clock())
    assert yahoo_cache.get("AAPL").verified_since == first
    yahoo_cache.begin_coverage_gap("x")
    yahoo_cache.update("AAPL", 190.6, source_timestamp=clock() + 1, received_at=clock() + 1)
    assert yahoo_cache.get("AAPL").verified_since == clock() + 1


def test_session_evidence_only_moves_forward(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock(), session_evidence=WED)
    yahoo_cache.update(
        "AAPL", 190.0, source_timestamp=clock() - 5, session_evidence=date(2026, 11, 24)
    )
    assert yahoo_cache.get("AAPL").session_evidence == WED


# ── baselines ─────────────────────────────────────────────────────────────────
def test_zero_previous_close_keeps_baseline(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.update(
        "AAPL", 190.0, source_timestamp=clock(), previous_close=189.1, baseline_date=WED
    )
    yahoo_cache.update(
        "AAPL", 190.5, source_timestamp=clock() + 1, previous_close=0, baseline_date=WED
    )
    assert yahoo_cache.get("AAPL").previous_close == 189.1


def test_older_baseline_never_replaces_newer(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    assert yahoo_cache.set_baseline("AAPL", 189.1, WED) is True
    assert yahoo_cache.set_baseline("AAPL", 150.0, date(2026, 11, 24)) is False
    assert yahoo_cache.set_baseline("AAPL", 189.1, WED) is False  # unchanged
    assert yahoo_cache.get("AAPL").previous_close == 189.1
    assert yahoo_cache.set_baseline("ZZZ", 1.0, WED) is False  # untracked


def test_baseline_pending_until_dated_for_today(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update(
        "AAPL",
        190.0,
        source_timestamp=clock(),
        previous_close=180.0,
        baseline_date=date(2026, 11, 24),
    )
    v = yahoo_cache.view("AAPL")
    assert v.baseline_status is BaselineStatus.PENDING and v.daily_change_percent is None
    assert v.previous_close is None  # old value kept internally, not published
    assert yahoo_cache.get("AAPL").previous_close == 180.0
    yahoo_cache.set_baseline("AAPL", 189.0, WED)
    assert yahoo_cache.view("AAPL").baseline_status is BaselineStatus.READY


# ── freshness ─────────────────────────────────────────────────────────────────
def test_disconnect_makes_stale_and_reconnect_needs_qualifying_event(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    assert yahoo_cache.view("AAPL").status is PriceStatus.LIVE
    yahoo_cache.begin_coverage_gap("disconnect")
    yahoo_cache.set_provider_status(ProviderStatus.RECONNECTING)
    assert yahoo_cache.view("AAPL").status is PriceStatus.STALE
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)  # bare reconnect
    yahoo_cache.mark_activity()  # heartbeat-only
    assert yahoo_cache.view("AAPL").status is PriceStatus.STALE  # still not verified
    yahoo_cache.update(
        "AAPL", 190.0, source_timestamp=clock() - 5, generation=yahoo_cache.coverage_generation
    )  # REST in the new generation
    assert yahoo_cache.view("AAPL").status is PriceStatus.LIVE


def test_quiet_ticker_stays_live_on_healthy_connection(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    clock.advance(45)
    yahoo_cache.mark_activity()  # other tickers keep the socket busy
    clock.advance(45)
    v = yahoo_cache.view("AAPL")
    assert v.status is PriceStatus.LIVE and v.age_seconds == 90.0


def test_closed_market_needs_coverage_through_close(clock):
    clock.t = et(2026, 11, 25, 19, 0)  # post session
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.track("AAPL")
    cache.set_provider_status(ProviderStatus.CONNECTED)
    cache.update("AAPL", 190.0, source_timestamp=clock())
    clock.t = et(2026, 11, 25, 21, 0)  # closed, no gap
    assert cache.view("AAPL").status is PriceStatus.LIVE
    cache.begin_coverage_gap("suspend")  # missed-close scenario
    assert cache.view("AAPL").status is PriceStatus.STALE
    # A refresh proving the latest session's price restores eligibility.
    cache.update(
        "AAPL",
        190.0,
        source_timestamp=et(2026, 11, 25, 19, 55),
        generation=cache.coverage_generation,
        session_evidence=date(2026, 11, 25),
    )
    assert cache.view("AAPL").status is PriceStatus.LIVE


def test_older_session_data_is_insufficient_when_closed(clock):
    clock.t = et(2026, 11, 28, 10)  # Saturday; last session Friday 11-27
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.track("AAPL")
    cache.update(
        "AAPL", 190.0, source_timestamp=et(2026, 11, 25, 15), session_evidence=date(2026, 11, 25)
    )
    assert cache.view("AAPL").status is PriceStatus.STALE


def test_evaluate_provisional_quote(yahoo_cache, clock):
    from app.market.models import Quote

    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    good = Quote(
        "PYPL",
        price=60.0,
        source_timestamp=clock(),
        verified_generation=yahoo_cache.coverage_generation,
        verified_since=clock(),
    )
    assert yahoo_cache.evaluate(good) is PriceStatus.LIVE
    yahoo_cache.begin_coverage_gap("x")
    assert yahoo_cache.evaluate(good) is PriceStatus.STALE


# ── provider status and degraded ──────────────────────────────────────────────
def test_degraded_cannot_be_set_directly(yahoo_cache):
    with pytest.raises(ValueError):
        yahoo_cache.set_provider_status(ProviderStatus.DEGRADED)


def test_status_change_bumps_version(yahoo_cache):
    v = yahoo_cache.version
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    assert yahoo_cache.version == v + 1
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    assert yahoo_cache.version == v + 1


@pytest.mark.parametrize(
    "session_ts,quiet,degraded",
    [
        (et(2026, 11, 25, 11, 0), 59, False),
        (et(2026, 11, 25, 11, 0), 61, True),
        (et(2026, 11, 25, 7, 0), 540, False),
        (et(2026, 11, 25, 7, 0), 660, True),
        (et(2026, 11, 25, 17, 0), 540, False),
        (et(2026, 11, 25, 17, 0), 660, True),
    ],
)
def test_degraded_thresholds(clock, session_ts, quiet, degraded):
    clock.t = session_ts
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.set_provider_status(ProviderStatus.CONNECTED)
    cache.mark_activity(clock())
    clock.advance(quiet)
    assert cache.check_degraded() is degraded


def test_degraded_episode_bumps_generation_once_and_recovers(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    g = yahoo_cache.coverage_generation
    clock.advance(61)
    assert yahoo_cache.check_degraded() is True
    assert yahoo_cache.check_degraded() is False  # same episode
    assert yahoo_cache.coverage_generation == g + 1
    assert yahoo_cache.provider_status() is ProviderStatus.DEGRADED
    assert yahoo_cache.view("AAPL").status is PriceStatus.STALE
    assert yahoo_cache.mark_activity() is True  # leaving degraded → caller refreshes
    assert yahoo_cache.provider_status() is ProviderStatus.CONNECTED
    assert yahoo_cache.view("AAPL").status is PriceStatus.STALE  # still needs verification
    assert yahoo_cache.mark_activity() is False


def test_no_degraded_right_after_quiet_night(clock):
    clock.t = et(2026, 11, 25, 3, 0)
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.set_provider_status(ProviderStatus.CONNECTED)
    cache.mark_activity(clock())
    clock.t = et(2026, 11, 25, 4, 0, 30)  # 30s into pre-market
    assert cache.check_degraded() is False


def test_no_degraded_when_closed_or_not_connected(clock):
    clock.t = et(2026, 11, 28, 12)
    cache = PriceCache("yahoo", NyseCalendar(), clock)
    cache.set_provider_status(ProviderStatus.CONNECTED)
    clock.advance(3600)
    assert cache.check_degraded() is False
    clock.t = et(2026, 11, 25, 11)
    cache2 = PriceCache("yahoo", NyseCalendar(), clock)
    clock.advance(3600)
    assert cache2.check_degraded() is False  # disconnected


def test_disconnect_clears_degraded(yahoo_cache, clock):
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    clock.advance(61)
    yahoo_cache.check_degraded()
    yahoo_cache.set_provider_status(ProviderStatus.RECONNECTING)
    assert yahoo_cache.provider_status() is ProviderStatus.RECONNECTING


# ── snapshot ──────────────────────────────────────────────────────────────────
def test_snapshot_shape(yahoo_cache, clock):
    yahoo_cache.track("AAPL")
    yahoo_cache.track("PYPL")
    yahoo_cache.set_provider_status(ProviderStatus.CONNECTED)
    yahoo_cache.update("AAPL", 190.0, source_timestamp=clock())
    s = yahoo_cache.snapshot()
    assert s["provider"] == {"name": "yahoo", "status": "connected"}
    assert s["market"] == {"state": "open", "session": "regular"}
    assert list(s["prices"]) == ["AAPL", "PYPL"]
    assert s["prices"]["PYPL"]["status"] == "pending" and s["prices"]["PYPL"]["price"] is None
    assert s["prices"]["AAPL"]["status"] == "live"


def test_empty_snapshot(yahoo_cache):
    assert yahoo_cache.snapshot()["prices"] == {}
