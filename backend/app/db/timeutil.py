"""UTC timestamp helpers with a fixed, lexicographically sortable format."""

from __future__ import annotations

from datetime import UTC, datetime

SNAPSHOT_BUCKET_SECONDS = 30

_ISO_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"
_BUCKET_FMT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        # Naive datetimes are taken to be UTC.
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def to_iso(dt: datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SS.ffffffZ`` in UTC."""
    return _as_utc(dt).strftime(_ISO_FMT)


def parse_iso(value: str) -> datetime:
    """Parse an ISO 8601 timestamp (``Z`` or offset; naive is taken as UTC)."""
    return _as_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))


def bucket_start_for(dt: datetime) -> str:
    """Start of the 30-second UTC bucket containing ``dt`` (``...:00Z`` or ``...:30Z``)."""
    d = _as_utc(dt)
    second = d.second - (d.second % SNAPSHOT_BUCKET_SECONDS)
    return d.replace(second=second, microsecond=0).strftime(_BUCKET_FMT)
