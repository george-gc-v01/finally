"""Market hours in America/New_York with the offline NYSE calendar."""

from datetime import date

import pytest

from app.market import market_hours as mh
from tests.helpers import et


@pytest.mark.parametrize(
    "ts,state,session",
    [
        (et(2026, 11, 24, 3, 59), "closed", None),
        (et(2026, 11, 24, 4, 0), "open", "pre"),
        (et(2026, 11, 24, 9, 29), "open", "pre"),
        (et(2026, 11, 24, 9, 30), "open", "regular"),
        (et(2026, 11, 24, 15, 59), "open", "regular"),
        (et(2026, 11, 24, 16, 0), "open", "post"),
        (et(2026, 11, 24, 19, 59), "open", "post"),
        (et(2026, 11, 24, 20, 0), "closed", None),
        (et(2026, 11, 28, 12), "closed", None),  # Saturday
        (et(2026, 11, 29, 12), "closed", None),  # Sunday
        (et(2026, 11, 26, 12), "closed", None),  # Thanksgiving
        (et(2026, 12, 25, 12), "closed", None),  # Christmas
        (et(2026, 7, 3, 12), "closed", None),  # Independence Day observed (Friday)
    ],
)
def test_sessions(ts, state, session):
    s = mh.market_status(ts)
    assert (s.state, s.session) == (state, session)


def test_early_close_day_after_thanksgiving():
    d = date(2026, 11, 27)
    assert mh.is_early_close(d)
    assert mh.market_status(et(2026, 11, 27, 12, 59)).session == "regular"
    assert mh.market_status(et(2026, 11, 27, 13, 0)).session == "post"
    assert mh.market_status(et(2026, 11, 27, 16, 59)).session == "post"
    assert mh.market_status(et(2026, 11, 27, 17, 0)).state == "closed"


def test_early_close_rules():
    assert mh.is_early_close(date(2026, 12, 24))  # Thursday
    assert not mh.is_early_close(date(2026, 7, 3))  # holiday that year
    assert mh.is_early_close(date(2025, 7, 3))  # Thursday, trading day
    assert not mh.is_early_close(date(2027, 12, 24))  # observed Christmas holiday
    assert not mh.is_early_close(date(2026, 11, 24))


def test_dst_boundaries_use_new_york_time():
    # Summer (EDT) and winter (EST) open both at 09:30 local.
    assert mh.market_status(et(2026, 7, 15, 9, 30)).session == "regular"
    assert mh.market_status(et(2026, 1, 15, 9, 30)).session == "regular"


def test_expected_baseline_date():
    assert mh.expected_baseline_date(et(2026, 11, 24, 3, 59)) == date(2026, 11, 23)
    assert mh.expected_baseline_date(et(2026, 11, 24, 4, 0)) == date(2026, 11, 24)
    assert mh.expected_baseline_date(et(2026, 11, 28, 12)) == date(2026, 11, 27)
    assert mh.expected_baseline_date(et(2026, 11, 30, 2)) == date(2026, 11, 27)
    assert mh.expected_baseline_date(et(2026, 11, 26, 12)) == date(2026, 11, 25)


def test_latest_completed_session_date():
    assert mh.latest_completed_session_date(et(2026, 11, 24, 19, 59)) == date(2026, 11, 23)
    assert mh.latest_completed_session_date(et(2026, 11, 24, 20, 0)) == date(2026, 11, 24)
    assert mh.latest_completed_session_date(et(2026, 11, 27, 17, 0)) == date(2026, 11, 27)
    assert mh.latest_completed_session_date(et(2026, 11, 30, 10)) == date(2026, 11, 27)


def test_session_start():
    assert mh.session_start(et(2026, 11, 24, 10)) == et(2026, 11, 24, 9, 30)
    assert mh.session_start(et(2026, 11, 24, 21)) is None
