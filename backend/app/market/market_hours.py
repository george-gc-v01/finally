"""NYSE trading calendar, sessions and trading dates. Pure and offline, America/New_York."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Protocol
from zoneinfo import ZoneInfo

import holidays

from .models import CLOSED, OPEN_REGULAR, MarketState, Session

NY = ZoneInfo("America/New_York")

PRE_OPEN = time(4, 0)
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
POST_CLOSE = time(20, 0)
EARLY_REGULAR_CLOSE = time(13, 0)
EARLY_POST_CLOSE = time(17, 0)

# Seconds without a received frame before a connected provider counts as degraded.
DEGRADED_THRESHOLD: dict[str, float] = {"regular": 60.0, "pre": 600.0, "post": 600.0}

_NYSE = holidays.financial_holidays("NYSE")  # expands years lazily on lookup


@dataclass(frozen=True, slots=True)
class SessionTimes:
    trading_date: date
    pre_open: datetime
    regular_open: datetime
    regular_close: datetime
    post_close: datetime

    def session_at(self, dt: datetime) -> Session | None:
        if self.pre_open <= dt < self.regular_open:
            return "pre"
        if self.regular_open <= dt < self.regular_close:
            return "regular"
        if self.regular_close <= dt < self.post_close:
            return "post"
        return None

    def session_start(self, session: Session) -> datetime:
        return {"pre": self.pre_open, "regular": self.regular_open, "post": self.regular_close}[
            session
        ]


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _NYSE


def _thanksgiving(year: int) -> date:
    nov1 = date(year, 11, 1)
    first_thu = nov1 + timedelta(days=(3 - nov1.weekday()) % 7)
    return first_thu + timedelta(weeks=3)


def is_early_close(d: date) -> bool:
    """13:00 close: day after Thanksgiving, Christmas Eve, July 3 — each only if a trading day."""
    if not is_trading_day(d):
        return False
    return d in {
        _thanksgiving(d.year) + timedelta(days=1),
        date(d.year, 12, 24),
        date(d.year, 7, 3),
    }


@lru_cache(maxsize=512)
def session_times(d: date) -> SessionTimes:
    if not is_trading_day(d):
        raise ValueError(f"{d} is not an NYSE trading day")
    early = is_early_close(d)

    def at(t: time) -> datetime:
        return datetime.combine(d, t, NY)

    return SessionTimes(
        trading_date=d,
        pre_open=at(PRE_OPEN),
        regular_open=at(REGULAR_OPEN),
        regular_close=at(EARLY_REGULAR_CLOSE if early else REGULAR_CLOSE),
        post_close=at(EARLY_POST_CLOSE if early else POST_CLOSE),
    )


def _ny(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, NY)


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def market_state(now: float) -> MarketState:
    dt = _ny(now)
    if not is_trading_day(dt.date()):
        return CLOSED
    session = session_times(dt.date()).session_at(dt)
    return MarketState("open", session) if session else CLOSED


def current_trading_date(now: float) -> date:
    """The trading day whose 04:00 ET has most recently passed (Saturday → Friday)."""
    dt = _ny(now)
    d = dt.date() if dt.time() >= PRE_OPEN else dt.date() - timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def last_completed_session(now: float) -> SessionTimes:
    """Most recent trading day whose extended session (post close) has ended."""
    dt = _ny(now)
    d = dt.date()
    while not (is_trading_day(d) and session_times(d).post_close <= dt):
        d -= timedelta(days=1)
    return session_times(d)


def session_for_timestamp(ts: float | None) -> date | None:
    """Trading date whose extended session [04:00, post close) contains ts, else None."""
    if ts is None:
        return None
    dt = _ny(ts)
    if not is_trading_day(dt.date()):
        return None
    return dt.date() if session_times(dt.date()).session_at(dt) else None


def session_start(now: float) -> float | None:
    """Start of the current session (04:00, 09:30 or the regular close), or None if closed."""
    dt = _ny(now)
    if not is_trading_day(dt.date()):
        return None
    st = session_times(dt.date())
    s = st.session_at(dt)
    return st.session_start(s).timestamp() if s else None


# ── injectable calendars ──────────────────────────────────────────────────────


class MarketCalendar(Protocol):
    def market_state(self, now: float) -> MarketState: ...
    def current_trading_date(self, now: float) -> date: ...
    def last_completed_session(self, now: float) -> SessionTimes: ...
    def session_start(self, now: float) -> float | None: ...


class NyseCalendar:
    """Real providers (Yahoo, Massive)."""

    market_state = staticmethod(market_state)
    current_trading_date = staticmethod(current_trading_date)
    last_completed_session = staticmethod(last_completed_session)
    session_start = staticmethod(session_start)


class AlwaysOpenCalendar(NyseCalendar):
    """Simulator: always open/regular, but trading dates still roll at 04:00 ET."""

    def market_state(self, now: float) -> MarketState:  # type: ignore[override]
        return OPEN_REGULAR

    def session_start(self, now: float) -> float | None:  # type: ignore[override]
        return None
