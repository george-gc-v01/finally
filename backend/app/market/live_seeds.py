"""Best-effort Yahoo seeding for the simulator's starting prices. Never raises."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from .errors import ProviderUnavailableError
from .yahoo_quotes import YahooQuoteClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Seed:
    price: float
    previous_close: float | None


async def fetch_live_seeds(client: YahooQuoteClient, tickers: Sequence[str]) -> dict[str, Seed]:
    """One batched call (5s timeout). Returns {} on any failure."""
    if not tickers:
        return {}
    try:
        quotes = await client.fetch(list(tickers))
    except ProviderUnavailableError as e:
        logger.info("Live seeds unavailable (%s); using static seeds", e.cause)
        return {}
    except Exception:
        logger.exception("Live seed fetch failed unexpectedly; using static seeds")
        return {}
    out: dict[str, Seed] = {}
    for t, q in quotes.items():
        if q.price is not None and q.price > 0:
            out[t] = Seed(round(q.price, 4), q.regular_previous_close or None)
    return out
