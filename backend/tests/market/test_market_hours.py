from datetime import date

import pytest

from app.market import market_hours as mh
from app.market.models import MarketState

from .conftest import et


@pytest.mark.parametrize(
    "ts,state,session,trading_date,last_session",
    [
        (et(2026, 11, 25, 3, 59), "closed", None, date(2026, 11, 24), date(2026, 11, 24)),
        (et(2026, 11, 25, 4, 0), "open", "pre", date(2026, 11, 25), date(2026, 11, 24)),
        (et(2026, 11, 25, 9, 30), "open", "regular", date(2026, 11, 25), date(2026, 11, 24)),
        (et(2026, 11, 25, 16, 0), "open", "post", date(2026, 11, 25), date(2026, 11, 24)),
        (et(2026, 11, 25, 20, 0), "closed", None, date(2026, 11, 25), date(2026, 11, 25)),
        (
            et(2026, 11, 26, 12, 0),
            "closed",
            None,
            date(2026, 11, 25),
            date(2026, 11, 25),
        ),  # Thanksgiving
        (
            et(2026, 11, 27, 12, 59),
            "open",
            "regular",
            date(2026, 11, 27),
            date(2026, 11, 25),
        ),  # early close
        (et(2026, 11, 27, 13, 0), "open", "post", date(2026, 11, 27), date(2026, 11, 25)),
        (et(2026, 11, 27, 17, 0), "closed", None, date(2026, 11, 27), date(2026, 11, 27)),
        (
            et(2026, 11, 28, 10, 0),
            "closed",
            None,
            date(2026, 11, 27),
            date(2026, 11, 27),
        ),  # Saturday
    ],
)
def test_design_table(ts, state, session, trading_date, last_session):
    assert mh.market_state(ts) == MarketState(state, session)
    assert mh.current_trading_date(ts) == trading_date
    assert mh.last_completed_session(ts).trading_date == last_session


def test_holidays_and_weekends():
    assert not mh.is_trading_day(date(2026, 12, 25))  # Christmas
    assert not mh.is_trading_day(date(2026, 1, 1))
    assert not mh.is_trading_day(date(2026, 11, 28))  # Saturday
    assert mh.is_trading_day(date(2026, 11, 27))


def test_early_closes():
    assert mh.is_early_close(date(2026, 11, 27))  # day after Thanksgiving
    assert mh.is_early_close(date(2026, 12, 24))  # Christmas Eve (Thursday)
    assert not mh.is_early_close(date(2026, 7, 3))  # Friday, observed Independence Day holiday
    assert mh.is_early_close(date(2025, 7, 3))  # Thursday
    assert not mh.is_early_close(date(2026, 11, 25))
    st = mh.session_times(date(2026, 11, 27))
    assert (st.regular_close.hour, st.post_close.hour) == (13, 17)


def test_session_times_rejects_non_trading_day():
    with pytest.raises(ValueError):
        mh.session_times(date(2026, 11, 26))


def test_monday_trading_date_rolls_back_over_weekend():
    assert mh.current_trading_date(et(2026, 11, 30, 3, 0)) == date(2026, 11, 27)
    assert mh.previous_trading_day(date(2026, 11, 30)) == date(2026, 11, 27)
    assert mh.previous_trading_day(date(2026, 11, 27)) == date(2026, 11, 25)


def test_session_for_timestamp():
    assert mh.session_for_timestamp(et(2026, 11, 25, 19, 59)) == date(2026, 11, 25)
    assert mh.session_for_timestamp(et(2026, 11, 25, 20, 0)) is None
    assert mh.session_for_timestamp(et(2026, 11, 28, 12)) is None
    assert mh.session_for_timestamp(None) is None


def test_session_start():
    assert mh.session_start(et(2026, 11, 25, 7)) == et(2026, 11, 25, 4)
    assert mh.session_start(et(2026, 11, 25, 11)) == et(2026, 11, 25, 9, 30)
    assert mh.session_start(et(2026, 11, 27, 14)) == et(2026, 11, 27, 13)
    assert mh.session_start(et(2026, 11, 25, 21)) is None


def test_always_open_calendar():
    cal = mh.AlwaysOpenCalendar()
    assert cal.market_state(et(2026, 11, 28, 3)) == MarketState("open", "regular")
    assert cal.session_start(et(2026, 11, 25, 11)) is None
    assert cal.current_trading_date(et(2026, 11, 25, 3, 59)) == date(2026, 11, 24)
