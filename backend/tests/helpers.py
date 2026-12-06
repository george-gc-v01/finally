"""Shared test helpers."""

from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def et(y, m, d, h=12, mi=0, s=0) -> float:
    """Unix seconds for a wall-clock time in America/New_York."""
    return datetime(y, m, d, h, mi, s, tzinfo=ET).timestamp()


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def set(self, t: float) -> None:
        self.t = t

    def advance(self, s: float) -> None:
        self.t += s
