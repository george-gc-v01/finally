"""Ticker normalization and Yahoo symbol mapping (PLAN.md §6 Ticker Validation)."""

from __future__ import annotations

import re

from app.errors import validation_error

TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


def canonicalize(raw: str) -> str:
    """Trim, uppercase and convert a hyphen class-share form to the dot form."""
    return raw.strip().upper().replace("-", ".")


def is_valid_ticker(ticker: str) -> bool:
    return bool(TICKER_RE.match(ticker))


def normalize_ticker(raw: object, field: str = "ticker") -> str:
    """Return the canonical ticker or raise ``422 validation_error``."""
    if not isinstance(raw, str):
        raise validation_error(field, "must be a string")
    ticker = canonicalize(raw)
    if not ticker:
        raise validation_error(field, "must not be empty")
    if not TICKER_RE.match(ticker):
        raise validation_error(field, "must be a US stock or ETF symbol like AAPL or BRK.B")
    return ticker


def to_yahoo(ticker: str) -> str:
    """Canonical dot form -> Yahoo hyphen form (BRK.B -> BRK-B)."""
    return ticker.replace(".", "-")


def from_yahoo(symbol: str) -> str:
    """Yahoo hyphen form -> canonical dot form (BRK-B -> BRK.B)."""
    return symbol.strip().upper().replace("-", ".")
