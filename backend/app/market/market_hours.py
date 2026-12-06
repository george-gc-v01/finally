"""US equity market hours (America/New_York) with an offline NYSE calendar.

Market state is ``open`` on trading days from 04:00 to 20:00 ET, split into the
``pre`` (04:00-09:30), ``regular`` (09:30-16:00) and ``post`` (16:00-20:00)
sessions. On early-close days the regular session ends at 13:00 and ``post``
runs 13:00-17:00. Everything else (overnight, weekends, NYSE holidays) is
``closed``.

Full-day holidays come from ``holidays.financial_holidays("NYSE")``; 13:00 early
closes come from a small built-in rule (day after Thanksgiving, Christmas Eve,
July 3 -- each only when it is a trading day).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from functools import lru_cache
from zoneinfo import ZoneInfo

import holidays

ET = ZoneInfo("America/New_York")

PRE_OPEN = dtime(4, 0)
REGULAR_OPEN = dtime(9, 30)
REGULAR_CLOSE = dtime(16, 0)
POST_CLOSE = dtime(20, 0)
EARLY_REGULAR_CLOSE = dtime(13, 0)
EARLY_POST_CLOSE = dtime(17, 0)


@dataclass(frozen=True, slots=True)
class MarketStatus:
    state: str  # "open" | "closed"
    session: str | None  # "pre" | "regular" | "post" | None when closed

    def to_dict(self) -> dict:
        return {"state": self.state, "session": self.session}


ALWAYS_OPEN = MarketStatus("open", "regular")


@dataclass(frozen=True, slots=True)
class SessionTimes:
    """Unix-second boundaries of one trading day's sessions."""

    day: date
    pre_open: float
    regular_open: float
    regular_close: float
    post_close: float


@lru_cache(maxsize=16)
def _nyse_holidays(year: int) -> frozenset[date]:
    return frozenset(holidays.financial_holidays("NYSE", years=[year]).keys())


def is_holiday(d: date) -> bool:
    return d in _nyse_holidays(d.year)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and not is_holiday(d)


def _thanksgiving(year: int) -> date:
    # Fourth Thursday of November
    first = date(year, 11, 1)
    offset = (3 - first.weekday()) % 7
    return first + timedelta(days=offset + 21)


def is_early_close(d: date) -> bool:
    """13:00 early close: day after Thanksgiving, Christmas Eve, July 3 (trading days only)."""
    if not is_trading_day(d):
        return False
    if d == _thanksgiving(d.year) + timedelta(days=1):
        return True
    if d.month == 12 and d.day == 24:
        return True
    if d.month == 7 and d.day == 3:
        return True
    return False


def _ts(d: date, t: dtime) -> float:
    return datetime.combine(d, t, tzinfo=ET).timestamp()


def session_times(d: date) -> SessionTimes:
    early = is_early_close(d)
    return SessionTimes(
        day=d,
        pre_open=_ts(d, PRE_OPEN),
        regular_open=_ts(d, REGULAR_OPEN),
        regular_close=_ts(d, EARLY_REGULAR_CLOSE if early else REGULAR_CLOSE),
        post_close=_ts(d, EARLY_POST_CLOSE if early else POST_CLOSE),
    )


def et_date(ts: float) -> date:
    return datetime.fromtimestamp(ts, ET).date()


def market_status(now: float | None = None) -> MarketStatus:
    """Clock-based market state and session label."""
    now = time.time() if now is None else now
    d = et_date(now)
    if not is_trading_day(d):
        return MarketStatus("closed", None)
    st = session_times(d)
    if now < st.pre_open or now >= st.post_close:
        return MarketStatus("closed", None)
    if now < st.regular_open:
        return MarketStatus("open", "pre")
    if now < st.regular_close:
        return MarketStatus("open", "regular")
    return MarketStatus("open", "post")


def session_start(now: float) -> float | None:
    """Start time of the session currently in progress (None when closed)."""
    status = market_status(now)
    if status.state != "open":
        return None
    st = session_times(et_date(now))
    return {"pre": st.pre_open, "regular": st.regular_open, "post": st.regular_close}[
        status.session
    ]


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def expected_baseline_date(now: float | None = None) -> date:
    """Trading date whose previous close is the current daily-change baseline.

    From 04:00 ET on a trading day, that day; before 04:00 or on non-trading
    days, the most recent trading day.
    """
    now = time.time() if now is None else now
    d = et_date(now)
    if is_trading_day(d) and now >= _ts(d, PRE_OPEN):
        return d
    return previous_trading_day(d)


def latest_completed_session_date(now: float | None = None) -> date:
    """Most recent trading day whose extended (post) session has ended by ``now``."""
    now = time.time() if now is None else now
    d = et_date(now)
    if is_trading_day(d) and now >= session_times(d).post_close:
        return d
    return previous_trading_day(d)


def session_for_timestamp(ts: float) -> str | None:
    """Session label for a given instant ("pre" | "regular" | "post" | None)."""
    return market_status(ts).session
