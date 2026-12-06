"""Tests for PriceCache: membership, writes, freshness, coverage and baselines."""

from dataclasses import replace
from datetime import date

from app.market.cache import PriceCache
from app.market.models import LookupResult
from tests.helpers import Clock, et

TUE = date(2026, 11, 24)
MON = date(2026, 11, 23)


def sim_cache(*tickers):
    c = PriceCache()
    for t in tickers:
        c.track(t)
    return c


def real_cache(t0, *tickers):
    clock = Clock(t0)
    c = PriceCache(provider_name="yahoo", always_live=False, clock=clock)
    for t in tickers:
        c.track(t)
    return c, clock


def refresh(c, ticker, price, fetched_at, ts=None, session_date=None, gen=None, **kw):
    return LookupResult(ticker, True, price=price, source_timestamp=ts or fetched_at,
                        generation=c.generation if gen is None else gen,
                        session_date=session_date, fetched_at=fetched_at, source="yahoo", **kw)


class TestMembershipAndWrites:
    def test_track_creates_pending(self):
        c = sim_cache("AAPL")
        d = c.serialize("AAPL")
        assert d["status"] == "pending" and d["price"] is None
        assert d["daily_change_percent"] is None

    def test_track_untrack_idempotent(self):
        c = PriceCache()
        assert c.track("AAPL") is True
        assert c.track("AAPL") is False
        assert c.untrack("AAPL") is True
        assert c.untrack("AAPL") is False
        assert "AAPL" not in c and len(c) == 0

    def test_update_untracked_is_ignored(self):
        c = PriceCache()
        assert c.update("AAPL", 190.0) is False
        assert "AAPL" not in c

    def test_first_update_flat_then_direction(self):
        c = sim_cache("AAPL")
        c.update("AAPL", 190.0)
        d = c.serialize("AAPL")
        assert d["direction"] == "flat" and d["previous_price"] == 190.0
        c.update("AAPL", 191.0)
        assert c.serialize("AAPL")["direction"] == "up"
        c.update("AAPL", 189.0)
        d = c.serialize("AAPL")
        assert d["direction"] == "down" and d["change"] == -2.0
        assert d["change_percent"] == round((189 - 191) / 191 * 100, 4)

    def test_precision_preserved(self):
        c = sim_cache("AAPL")
        c.update("AAPL", 190.123456)
        assert c.get_price("AAPL") == 190.123456

    def test_version_bumps(self):
        c = PriceCache()
        v = c.version
        c.track("AAPL")
        assert c.version > v
        v = c.version
        c.update("AAPL", 1.0)
        assert c.version > v
        v = c.version
        c.untrack("AAPL")
        assert c.version > v

    def test_older_quote_ignored(self):
        c = sim_cache("AAPL")
        c.update("AAPL", 190.0, source_timestamp=100.0)
        assert c.update("AAPL", 180.0, source_timestamp=99.0) is False
        assert c.get_price("AAPL") == 190.0

    def test_simulator_always_live_with_seed_baseline(self):
        c = sim_cache("AAPL")
        c.update("AAPL", 200.0, previous_close=190.0, previous_close_date=MON)
        d = c.serialize("AAPL")
        assert d["status"] == "live"
        assert d["baseline_status"] == "ready"
        assert d["daily_change_percent"] == round((200 / 190 - 1) * 100, 4)

    def test_age_computed_at_serialization(self):
        c, clock = real_cache(et(2026, 11, 24, 11), "AAPL")
        c.update("AAPL", 1.0, source_timestamp=clock.t - 3)
        assert c.serialize("AAPL")["age_seconds"] == 3
        clock.advance(60)
        assert c.serialize("AAPL")["age_seconds"] == 63

    def test_snapshot_shape(self):
        c = sim_cache("AAPL", "PYPL")
        c.update("AAPL", 190.0)
        snap = c.snapshot()
        assert snap["provider"] == {"name": "simulator", "status": "connected"}
        assert snap["market"] == {"state": "open", "session": "regular"}
        assert set(snap["prices"]) == {"AAPL", "PYPL"}
        assert snap["prices"]["PYPL"]["status"] == "pending"
        assert PriceCache().snapshot()["prices"] == {}


class TestFreshnessMarketOpen:
    T0 = et(2026, 11, 24, 11)  # Tuesday, regular session

    def test_unverified_before_connect_is_stale(self):
        c, _ = real_cache(self.T0, "AAPL")
        c.update("AAPL", 190.0)  # status disconnected
        assert c.serialize("AAPL")["status"] == "stale"

    def test_frame_in_connected_generation_is_live(self):
        c, _ = real_cache(self.T0, "AAPL")
        c.update("AAPL", 189.0)
        c.set_provider_status("connected")
        assert c.status("AAPL") == "stale"  # retained quote not verified in the new generation
        c.update("AAPL", 190.0)
        assert c.status("AAPL") == "live"
        assert c.usable_price("AAPL") == 190.0

    def test_quiet_ticker_stays_live_on_healthy_connection(self):
        c, clock = real_cache(self.T0, "AAPL")
        c.set_provider_status("connected")
        c.update("AAPL", 190.0)
        clock.advance(3600)
        assert c.status("AAPL") == "live"

    def test_disconnect_invalidates_and_reconnect_needs_new_evidence(self):
        c, clock = real_cache(self.T0, "AAPL", "MSFT")
        c.set_provider_status("connected")
        c.update("AAPL", 190.0)
        c.update("MSFT", 420.0)
        c.set_provider_status("reconnecting")
        assert c.status("AAPL") == "stale" and c.usable_price("AAPL") is None
        assert c.get_price("AAPL") == 190.0  # retained
        clock.advance(5)
        c.set_provider_status("connected")
        assert c.status("AAPL") == "stale"  # heartbeat/return to connected alone: no
        c.update("AAPL", 190.5)
        assert c.status("AAPL") == "live"
        assert c.status("MSFT") == "stale"
        c.apply_refresh(refresh(c, "MSFT", 421.0, clock.t))
        assert c.status("MSFT") == "live"

    def test_degraded_invalidates_and_recovery_needs_evidence(self):
        c, _ = real_cache(self.T0, "AAPL")
        c.set_provider_status("connected")
        c.update("AAPL", 190.0)
        c.set_provider_status("degraded")
        assert c.status("AAPL") == "stale"
        c.set_provider_status("connected")
        assert c.status("AAPL") == "stale"

    def test_obsolete_refresh_ignored(self):
        c, clock = real_cache(self.T0, "AAPL")
        c.set_provider_status("connected")
        old_gen = c.generation
        c.set_provider_status("reconnecting")
        c.set_provider_status("connected")
        assert c.apply_refresh(refresh(c, "AAPL", 190.0, clock.t, gen=old_gen)) is False
        assert c.serialize("AAPL")["status"] == "pending"

    def test_late_rest_never_overwrites_newer_stream_quote(self):
        c, clock = real_cache(self.T0, "AAPL")
        c.set_provider_status("connected")
        c.update("AAPL", 191.0, source_timestamp=clock.t)
        c.apply_refresh(refresh(c, "AAPL", 185.0, clock.t + 1, ts=clock.t - 30))
        assert c.get_price("AAPL") == 191.0
        assert c.status("AAPL") == "live"

    def test_lookup_eligibility_open(self):
        c, clock = real_cache(self.T0)
        c.set_provider_status("connected")
        r = refresh(c, "PYPL", 60.0, clock.t)
        assert c.is_lookup_eligible(r)
        c.set_provider_status("reconnecting")
        assert not c.is_lookup_eligible(r)
        c.set_provider_status("connected")
        assert not c.is_lookup_eligible(r)  # older generation
        assert not c.is_lookup_eligible(replace(r, price=None, generation=c.generation))


class TestFreshnessMarketClosed:
    def test_continuous_coverage_through_close_is_live(self):
        c, clock = real_cache(et(2026, 11, 24, 15), "AAPL")
        c.set_provider_status("connected")
        clock.set(et(2026, 11, 24, 19))
        c.update("AAPL", 190.0)
        clock.set(et(2026, 11, 24, 21))
        assert c.status("AAPL") == "live"
        clock.set(et(2026, 11, 24, 22))
        c.set_provider_status("reconnecting")  # gap after the close keeps the evidence
        assert c.status("AAPL") == "live"
        clock.set(et(2026, 11, 25, 2))
        assert c.status("AAPL") == "live"

    def test_coverage_that_missed_the_close_is_stale_until_verified(self):
        c, clock = real_cache(et(2026, 11, 24, 15), "AAPL")
        c.set_provider_status("connected")
        c.update("AAPL", 190.0)
        clock.set(et(2026, 11, 24, 17))
        c.set_provider_status("reconnecting")
        clock.set(et(2026, 11, 24, 21))
        c.set_provider_status("connected")
        assert c.status("AAPL") == "stale"
        # Older-session data is insufficient even with successful transport.
        c.apply_refresh(refresh(c, "AAPL", 189.0, clock.t, ts=et(2026, 11, 23, 19),
                                session_date=MON))
        assert c.status("AAPL") == "stale"
        c.apply_refresh(refresh(c, "AAPL", 191.0, clock.t, ts=et(2026, 11, 24, 19, 59),
                                session_date=TUE))
        assert c.status("AAPL") == "live"
        assert c.get_price("AAPL") == 191.0

    def test_refresh_during_session_is_not_closed_evidence(self):
        c, clock = real_cache(et(2026, 11, 24, 15), "AAPL")
        c.set_provider_status("connected")
        c.apply_refresh(refresh(c, "AAPL", 190.0, clock.t, session_date=TUE))
        clock.set(et(2026, 11, 24, 16))
        c.set_provider_status("disconnected")
        clock.set(et(2026, 11, 24, 21))
        assert c.status("AAPL") == "stale"

    def test_weekend_rest_seed_is_live_without_socket(self):
        clock_t = et(2026, 11, 28, 12)  # Saturday; last session Fri 11/27 (early close)
        c, clock = real_cache(clock_t, "AAPL")
        c.apply_refresh(refresh(c, "AAPL", 190.0, clock.t, ts=et(2026, 11, 27, 16, 59),
                                session_date=date(2026, 11, 27)))
        assert c.status("AAPL") == "live"

    def test_closed_lookup_eligibility(self):
        c, clock = real_cache(et(2026, 11, 24, 21))
        r = refresh(c, "PYPL", 60.0, clock.t, session_date=TUE)
        assert c.is_lookup_eligible(r)
        assert not c.is_lookup_eligible(replace(r, session_date=MON))


class TestBaselines:
    def test_baseline_for_expected_date_ready(self):
        c, _ = real_cache(et(2026, 11, 24, 11), "AAPL")
        c.set_provider_status("connected")
        c.update("AAPL", 200.0, previous_close=190.0, previous_close_date=TUE)
        d = c.serialize("AAPL")
        assert d["baseline_status"] == "ready"
        assert d["daily_change_percent"] == round((200 / 190 - 1) * 100, 4)

    def test_wrong_date_publishes_null(self):
        c, _ = real_cache(et(2026, 11, 24, 11), "AAPL")
        c.update("AAPL", 200.0, previous_close=190.0, previous_close_date=MON)
        d = c.serialize("AAPL")
        assert d["baseline_status"] == "pending" and d["daily_change_percent"] is None
        assert d["previous_close"] == 190.0  # old value kept internally

    def test_rollover_at_0400(self):
        c, clock = real_cache(et(2026, 11, 24, 3, 59), "AAPL")
        c.update("AAPL", 200.0, previous_close=190.0, previous_close_date=MON)
        assert c.serialize("AAPL")["baseline_status"] == "ready"
        clock.set(et(2026, 11, 24, 4, 1))
        assert c.serialize("AAPL")["baseline_status"] == "pending"
        c.set_baseline("AAPL", 199.0, TUE)
        assert c.serialize("AAPL")["baseline_status"] == "ready"

    def test_older_baseline_never_replaces_newer(self):
        c, _ = real_cache(et(2026, 11, 24, 11), "AAPL")
        c.set_baseline("AAPL", 199.0, TUE)
        assert c.set_baseline("AAPL", 150.0, MON) is False
        assert c.serialize("AAPL")["previous_close"] == 199.0

    def test_non_positive_baseline_rejected(self):
        c, _ = real_cache(et(2026, 11, 24, 11), "AAPL")
        assert c.set_baseline("AAPL", 0.0, TUE) is False
