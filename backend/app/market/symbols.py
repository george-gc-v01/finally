"""Canonical ticker form and provider symbol mapping."""

from __future__ import annotations

import re

from .errors import InvalidTickerError

TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


def normalize_ticker(raw: object, field: str = "ticker") -> str:
    """Trim, uppercase, class-share hyphen → dot (BRK-B → BRK.B), then check the grammar.

    Used for REST paths and bodies, the trade bar and LLM actions. Providers and the
    cache only ever see canonical tickers.
    """
    if not isinstance(raw, str):
        raise InvalidTickerError(field, "must be a string")
    t = raw.strip().upper().replace("-", ".")
    if not TICKER_RE.fullmatch(t):
        raise InvalidTickerError(field, "must match ^[A-Z][A-Z0-9.]{0,9}$")
    return t


def to_yahoo(ticker: str) -> str:
    """Canonical → Yahoo (BRK.B → BRK-B)."""
    return ticker.replace(".", "-")


def from_yahoo(symbol: str) -> str:
    """Yahoo → canonical (BRK-B → BRK.B)."""
    return symbol.strip().upper().replace("-", ".")
