"""Market-module exceptions. The API layer maps them to PLAN §8 error envelopes."""

from __future__ import annotations


class MarketError(Exception):
    """Base class for market-module errors."""


class InvalidTickerError(MarketError):
    """422 validation_error: the input fails the canonical ticker grammar."""

    def __init__(self, field: str, problem: str) -> None:
        super().__init__(f"{field}: {problem}")
        self.field = field
        self.problem = problem


class UnknownSymbolError(MarketError):
    """404 unknown_symbol: confirmed unsupported by the provider."""

    def __init__(self, symbol: str) -> None:
        super().__init__(f"{symbol} is not a supported US stock or ETF")
        self.symbol = symbol


class ProviderUnavailableError(MarketError):
    """503 provider_unavailable: the lookup itself failed (timeout, network, rate limit)."""

    MESSAGE = "Couldn't reach the market data provider — try again"

    def __init__(self, cause: str = "") -> None:
        super().__init__(self.MESSAGE if not cause else f"{self.MESSAGE} ({cause})")
        self.cause = cause


class MarketConfigError(MarketError):
    """Bad MARKET_DATA_PROVIDER configuration: startup must fail."""
