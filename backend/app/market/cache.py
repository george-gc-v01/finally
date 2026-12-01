"""Thread-safe price cache with coverage tracking. The single source of truth for prices.

Membership (track/untrack) is written only by reconciliation. Providers write prices,
baselines and provider state. Status, age and daily change are derived at read time.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import date
from threading import Lock

from .market_hours import DEGRADED_THRESHOLD, MarketCalendar
from .models import MarketState, PriceStatus, ProviderStatus, Quote, QuoteView, UpdateResult
from .status import StatusContext, build_view, compute_status

logger = logging.getLogger(__name__)


def valid_price(p: float | None) -> bool:
    """A usable price: finite and strictly positive. Unknown is never zero."""
    return isinstance(p, int | float) and math.isfinite(p) and p > 0


class PriceCache:
    def __init__(
        self,
        provider_name: str,
        calendar: MarketCalendar,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.provider_name = provider_name
        self._calendar = calendar
        self._clock = clock
        self._lock = Lock()
        self._quotes: dict[str, Quote] = {}  # insertion order = tracking order
        self._version = 0
        self._generation = 1  # starts unverified (no quotes verified yet)
        self._status = ProviderStatus.DISCONNECTED
        self._connected_at: float | None = None
        self._last_activity: float | None = None
        self._degraded = False

    # ── membership (reconciliation only) ─────────────────────────────────────
    def track(self, ticker: str) -> bool:
        """Create a pending entry. Idempotent; returns True if newly tracked."""
        with self._lock:
            if ticker in self._quotes:
                return False
            self._quotes[ticker] = Quote(ticker=ticker)
            self._version += 1
            return True

    def untrack(self, ticker: str) -> bool:
        """Remove the entry. Idempotent; returns True if it was tracked."""
        with self._lock:
            if self._quotes.pop(ticker, None) is None:
                return False
            self._version += 1
            return True

    def tracked(self) -> list[str]:
        with self._lock:
            return list(self._quotes)

    def __contains__(self, ticker: object) -> bool:
        with self._lock:
            return ticker in self._quotes

    def __len__(self) -> int:
        with self._lock:
            return len(self._quotes)

    # ── price writes (providers) ─────────────────────────────────────────────
    def update(
        self,
        ticker: str,
        price: float | None,
        *,
        source_timestamp: float | None,
        received_at: float | None = None,
        generation: int | None = None,
        previous_close: float | None = None,
        baseline_date: date | None = None,
        session_evidence: date | None = None,
    ) -> UpdateResult:
        """Store a price, or confirm coverage of the price we already have.

        generation=None means "a stream frame arriving now" (current generation).
        REST results pass the generation captured when the request STARTED.
        """
        with self._lock:
            old = self._quotes.get(ticker)
            if old is None or not valid_price(price):
                return UpdateResult.REJECTED
            gen = self._generation if generation is None else generation
            if gen < self._generation:
                return UpdateResult.REJECTED  # obsolete: the request straddled a gap
            now = received_at if received_at is not None else self._clock()

            verified_since = (
                old.verified_since
                if old.verified_generation == gen and old.verified_since is not None
                else now
            )
            evidence = max(
                (d for d in (old.session_evidence, session_evidence) if d is not None),
                default=None,
            )
            prev_close, prev_date = self._merge_baseline(old, previous_close, baseline_date)

            newer = (
                old.price is None
                or old.source_timestamp is None
                or (source_timestamp is not None and source_timestamp > old.source_timestamp)
            )
            if newer:
                new = old.with_(
                    price=float(price),
                    previous_price=old.price if old.price is not None else float(price),
                    source=self.provider_name,
                    source_timestamp=source_timestamp,
                    received_at=now,
                    previous_close=prev_close,
                    previous_close_for_trading_date=prev_date,
                    verified_generation=gen,
                    verified_since=verified_since,
                    session_evidence=evidence,
                )
                result = UpdateResult.APPLIED
            else:
                new = old.with_(
                    previous_close=prev_close,
                    previous_close_for_trading_date=prev_date,
                    verified_generation=gen,
                    verified_since=verified_since,
                    session_evidence=evidence,
                )
                result = UpdateResult.CONFIRMED
            if new != old:
                self._quotes[ticker] = new
                self._version += 1
            return result

    def set_baseline(
        self, ticker: str, previous_close: float | None, for_trading_date: date | None
    ) -> bool:
        with self._lock:
            old = self._quotes.get(ticker)
            if old is None:
                return False
            pc, d = self._merge_baseline(old, previous_close, for_trading_date)
            if (pc, d) == (old.previous_close, old.previous_close_for_trading_date):
                return False
            self._quotes[ticker] = old.with_(previous_close=pc, previous_close_for_trading_date=d)
            self._version += 1
            return True

    @staticmethod
    def _merge_baseline(
        old: Quote, pc: float | None, d: date | None
    ) -> tuple[float | None, date | None]:
        """A positive baseline replaces the stored one only for the same or a newer date."""
        if not valid_price(pc) or d is None:
            return old.previous_close, old.previous_close_for_trading_date
        old_d = old.previous_close_for_trading_date
        if old_d is not None and d < old_d:
            return old.previous_close, old_d
        return float(pc), d

    # ── provider state ───────────────────────────────────────────────────────
    @property
    def coverage_generation(self) -> int:
        with self._lock:
            return self._generation

    def begin_coverage_gap(self, reason: str) -> int:
        """Disconnect, degraded entry or suspension: every retained quote becomes unverified."""
        with self._lock:
            self._generation += 1
            self._version += 1
            logger.info("Coverage gap (%s): generation → %d", reason, self._generation)
            return self._generation

    def set_provider_status(self, status: ProviderStatus) -> None:
        if status is ProviderStatus.DEGRADED:
            raise ValueError("degraded is derived; use check_degraded()")
        with self._lock:
            if status is ProviderStatus.CONNECTED and self._status is not ProviderStatus.CONNECTED:
                self._connected_at = self._clock()
            changed = status != self._status
            if status is not ProviderStatus.CONNECTED and self._degraded:
                self._degraded = False
                changed = True
            self._status = status
            if changed:
                self._version += 1

    def mark_activity(self, at: float | None = None) -> bool:
        """Any frame received. Returns True if this ends a degraded episode
        (the caller must then start a coverage-recovery refresh)."""
        with self._lock:
            self._last_activity = at if at is not None else self._clock()
            if self._degraded:
                self._degraded = False
                self._version += 1
                return True
            return False

    def check_degraded(self, now: float | None = None) -> bool:
        """Called by the provider watchdog. Returns True when a degraded episode STARTS."""
        now = self._clock() if now is None else now
        market = self._calendar.market_state(now)
        session_start = self._calendar.session_start(now)
        with self._lock:
            if (
                self._degraded
                or self._status is not ProviderStatus.CONNECTED
                or market.state != "open"
                or market.session is None
            ):
                return False
            quiet_since = max(
                (t for t in (self._last_activity, self._connected_at, session_start) if t),
                default=now,
            )
            if now - quiet_since <= DEGRADED_THRESHOLD[market.session]:
                return False
            self._degraded = True
            self._generation += 1
            self._version += 1
            logger.warning(
                "Provider degraded: no frames for %.0fs (%s session); generation → %d",
                now - quiet_since,
                market.session,
                self._generation,
            )
            return True

    def provider_status(self) -> ProviderStatus:
        with self._lock:
            return ProviderStatus.DEGRADED if self._degraded else self._status

    def market_state(self, now: float | None = None) -> MarketState:
        return self._calendar.market_state(self._clock() if now is None else now)

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    # ── reads ────────────────────────────────────────────────────────────────
    def get(self, ticker: str) -> Quote | None:
        with self._lock:
            return self._quotes.get(ticker)

    def context(self, now: float | None = None) -> StatusContext:
        now = self._clock() if now is None else now
        with self._lock:
            status = ProviderStatus.DEGRADED if self._degraded else self._status
            gen = self._generation
        return StatusContext(
            provider_name=self.provider_name,
            provider_status=status,
            generation=gen,
            market=self._calendar.market_state(now),
            last_session=self._calendar.last_completed_session(now),
            expected_trading_date=self._calendar.current_trading_date(now),
            now=now,
        )

    def view(self, ticker: str, now: float | None = None) -> QuoteView | None:
        q = self.get(ticker)
        return build_view(q, self.context(now)) if q else None

    def views(self, now: float | None = None) -> dict[str, QuoteView]:
        ctx = self.context(now)
        with self._lock:
            quotes = list(self._quotes.values())
        return {q.ticker: build_view(q, ctx) for q in quotes}

    def evaluate(self, quote: Quote, now: float | None = None) -> PriceStatus:
        """Judge a request-local (provisional) quote by the same rules as cached ones."""
        return compute_status(quote, self.context(now))

    def snapshot(self, now: float | None = None) -> dict:
        """PLAN §6 SSE payload: provider block, market block, every tracked ticker."""
        ctx = self.context(now)
        with self._lock:
            quotes = list(self._quotes.values())
        return {
            "provider": {"name": self.provider_name, "status": ctx.provider_status.value},
            "market": ctx.market.to_dict(),
            "prices": {q.ticker: build_view(q, ctx).to_sse_dict() for q in quotes},
        }
