"""Thread-safe in-memory price cache with freshness, coverage and baseline tracking.

The cache is the single point of truth for prices. Reconciliation (the tracking
coordinator) is the only caller of :meth:`PriceCache.track` / :meth:`untrack`;
providers only write prices (``update`` / ``apply_refresh``) for tickers that
are already tracked -- writes for untracked tickers are ignored so nothing can
join the SSE membership without being committed to the database first.

Freshness (PLAN.md §6 Price Freshness Policy) is computed at serialization:

* ``pending`` -- tracked, no price yet.
* ``live``    -- simulator always; real providers while the market is open need
  ``provider_status == connected`` and a quote verified in the current coverage
  generation; while closed they need evidence covering the latest completed
  extended session.
* ``stale``   -- anything else with a price.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date
from threading import Lock

from . import market_hours
from .market_hours import ALWAYS_OPEN, MarketStatus
from .models import LookupResult, PriceUpdate, QuoteEntry, round_pct

PROVIDER_STATUSES = ("connected", "reconnecting", "disconnected", "degraded")


class PriceCache:
    def __init__(
        self,
        provider_name: str = "simulator",
        always_live: bool | None = None,
        clock: Callable[[], float] = time.time,
        market_fn: Callable[[float], MarketStatus] = market_hours.market_status,
    ) -> None:
        self._lock = Lock()
        self._entries: dict[str, QuoteEntry] = {}
        self._version = 0
        self._clock = clock
        self._market_fn = market_fn
        self.provider_name = provider_name
        self.always_live = (provider_name == "simulator") if always_live is None else always_live
        self._provider_status = "connected" if self.always_live else "disconnected"
        self._generation = 0
        self._healthy_since: float | None = None

    # ------------------------------------------------------------------ config

    def configure(self, provider_name: str, always_live: bool) -> None:
        with self._lock:
            self.provider_name = provider_name
            self.always_live = always_live
            self._provider_status = "connected" if always_live else "disconnected"
            self._healthy_since = None
            self._version += 1

    def now(self) -> float:
        return self._clock()

    # --------------------------------------------------------- provider status

    @property
    def provider_status(self) -> str:
        return self._provider_status

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def healthy_since(self) -> float | None:
        return self._healthy_since

    def set_provider_status(self, status: str, now: float | None = None) -> int:
        """Set the provider status; returns the (possibly new) coverage generation.

        Leaving ``connected`` starts a coverage gap (retained quotes become
        unverified); entering ``connected`` starts a recovery generation in which
        symbols must be re-verified by a price frame or a REST refresh.
        """
        if status not in PROVIDER_STATUSES:
            raise ValueError(f"unknown provider status {status!r}")
        now = self._clock() if now is None else now
        with self._lock:
            old = self._provider_status
            if status == old:
                return self._generation
            if old == "connected":
                self._preserve_closed_evidence(now)
            if old == "connected" or status == "connected":
                self._generation += 1
            self._healthy_since = now if status == "connected" else None
            self._provider_status = status
            self._version += 1
            return self._generation

    def _preserve_closed_evidence(self, now: float) -> None:
        """Before a gap, record which quotes had continuous coverage through the last close."""
        if self.always_live or self._healthy_since is None:
            return
        last = market_hours.latest_completed_session_date(now)
        end = market_hours.session_times(last).post_close
        if self._healthy_since > end:
            return
        for e in self._entries.values():
            if (
                e.price is not None
                and e.verified_generation == self._generation
                and e.verified_at is not None
                and e.verified_at <= end
                and (e.closed_evidence_date is None or e.closed_evidence_date < last)
            ):
                e.closed_evidence_date = last

    # -------------------------------------------------------------- membership

    def track(self, ticker: str) -> bool:
        """Create a pending entry (idempotent). Returns True if newly tracked."""
        with self._lock:
            if ticker in self._entries:
                return False
            self._entries[ticker] = QuoteEntry(ticker=ticker)
            self._version += 1
            return True

    def untrack(self, ticker: str) -> bool:
        """Remove an entry (idempotent). Returns True if it existed."""
        with self._lock:
            if self._entries.pop(ticker, None) is None:
                return False
            self._version += 1
            return True

    def tracked(self) -> list[str]:
        with self._lock:
            return list(self._entries)

    def is_tracked(self, ticker: str) -> bool:
        with self._lock:
            return ticker in self._entries

    # ------------------------------------------------------------------ writes

    def update(
        self,
        ticker: str,
        price: float,
        *,
        source_timestamp: float | None = None,
        received_at: float | None = None,
        previous_close: float | None = None,
        previous_close_date: date | None = None,
        source: str | None = None,
        verify: bool = True,
    ) -> bool:
        """Record a streamed/simulated price for a tracked ticker.

        Ignored (returns False) for untracked tickers or a quote older than the
        cached one. A price frame verifies the symbol for the current generation.
        """
        now = self._clock()
        received_at = now if received_at is None else received_at
        source_timestamp = received_at if source_timestamp is None else source_timestamp
        with self._lock:
            e = self._entries.get(ticker)
            if e is None:
                return False
            if e.source_timestamp is not None and source_timestamp < e.source_timestamp:
                return False
            e.previous_price = e.price if e.price is not None else price
            e.price = float(price)
            e.source_timestamp = source_timestamp
            e.received_at = received_at
            e.source = source or self.provider_name
            if verify:
                e.verified_generation = self._generation
                e.verified_at = now
            if previous_close is not None and previous_close > 0 and previous_close_date:
                self._apply_baseline(e, previous_close, previous_close_date)
            self._version += 1
            return True

    def set_baseline(self, ticker: str, previous_close: float, for_date: date) -> bool:
        with self._lock:
            e = self._entries.get(ticker)
            if e is None or previous_close is None or previous_close <= 0:
                return False
            changed = self._apply_baseline(e, previous_close, for_date)
            if changed:
                self._version += 1
            return changed

    @staticmethod
    def _apply_baseline(e: QuoteEntry, previous_close: float, for_date: date) -> bool:
        if e.previous_close_date is not None and for_date < e.previous_close_date:
            return False  # never replace a newer baseline with an older one
        if e.previous_close == previous_close and e.previous_close_date == for_date:
            return False
        e.previous_close = float(previous_close)
        e.previous_close_date = for_date
        return True

    def apply_refresh(self, result: LookupResult) -> bool:
        """Apply a REST lookup/refresh to a tracked ticker.

        Obsolete results (started in an older coverage generation) are ignored.
        A slower REST result never overwrites a newer cached quote, but it still
        verifies the symbol for the current generation.
        """
        with self._lock:
            e = self._entries.get(result.ticker)
            if e is None or not result.supported:
                return False
            if not self.always_live and result.generation != self._generation:
                return False
            changed = False
            if result.previous_close and result.previous_close > 0 and result.previous_close_date:
                changed |= self._apply_baseline(e, result.previous_close, result.previous_close_date)
            if result.price is not None:
                ts = result.source_timestamp or result.fetched_at
                if e.price is None or e.source_timestamp is None or ts > e.source_timestamp:
                    e.previous_price = e.price if e.price is not None else result.price
                    e.price = float(result.price)
                    e.source_timestamp = ts
                    e.received_at = result.fetched_at or self._clock()
                    e.source = result.source or self.provider_name
                e.verified_generation = self._generation
                e.verified_at = result.fetched_at or self._clock()
                if self._closed_evidence_of(result) is not None:
                    e.closed_evidence_date = self._closed_evidence_of(result)
                changed = True
            if changed:
                self._version += 1
            return changed

    def _closed_evidence_of(self, result: LookupResult) -> date | None:
        """A refresh made while closed that carries the latest completed session's price."""
        if result.session_date is None or not result.fetched_at:
            return None
        if self._market_fn(result.fetched_at).state != "closed":
            return None
        if result.session_date != market_hours.latest_completed_session_date(result.fetched_at):
            return None
        return result.session_date

    def touch(self) -> None:
        """Bump the version (e.g. market session changed)."""
        with self._lock:
            self._version += 1

    # ------------------------------------------------------------------- reads

    def market_status(self, now: float | None = None) -> MarketStatus:
        if self.always_live:
            return ALWAYS_OPEN
        return self._market_fn(self._clock() if now is None else now)

    def _status_of(self, e: QuoteEntry, now: float, market: MarketStatus) -> str:
        if e.price is None:
            return "pending"
        if self.always_live:
            return "live"
        if market.state == "open":
            if self._provider_status == "connected" and e.verified_generation == self._generation:
                return "live"
            return "stale"
        last = market_hours.latest_completed_session_date(now)
        if e.closed_evidence_date == last:
            return "live"
        # Continuous healthy coverage through the latest close.
        end = market_hours.session_times(last).post_close
        if (
            self._provider_status == "connected"
            and self._healthy_since is not None
            and self._healthy_since <= end
            and e.verified_generation == self._generation
            and e.verified_at is not None
            and e.verified_at <= end
        ):
            return "live"
        return "stale"

    def _baseline_ready(self, e: QuoteEntry, now: float) -> bool:
        if e.previous_close is None or e.previous_close <= 0:
            return False
        if self.always_live:
            return True
        return e.previous_close_date == market_hours.expected_baseline_date(now)

    def _serialize(self, e: QuoteEntry, now: float, market: MarketStatus) -> dict:
        status = self._status_of(e, now, market)
        price = e.price
        prev = e.previous_price
        change = change_pct = None
        direction = "flat"
        if price is not None and prev is not None:
            change = round(price - prev, 6)
            change_pct = round_pct((price - prev) / prev * 100) if prev else 0.0
            direction = "up" if price > prev else "down" if price < prev else "flat"
        ready = self._baseline_ready(e, now)
        daily = None
        if ready and price is not None:
            daily = round_pct((price / e.previous_close - 1) * 100)
        return {
            "ticker": e.ticker,
            "price": price,
            "previous_price": prev,
            "change": change,
            "change_percent": change_pct,
            "direction": direction,
            "previous_close": e.previous_close,
            "daily_change_percent": daily,
            "baseline_status": "ready" if ready else "pending",
            "source": e.source,
            "source_timestamp": e.source_timestamp,
            "received_at": e.received_at,
            "age_seconds": (round(max(0.0, now - e.source_timestamp), 3)
                            if e.source_timestamp is not None else None),
            "status": status,
        }

    def serialize(self, ticker: str, now: float | None = None) -> dict | None:
        now = self._clock() if now is None else now
        market = self.market_status(now)
        with self._lock:
            e = self._entries.get(ticker)
            return None if e is None else self._serialize(e, now, market)

    def status(self, ticker: str, now: float | None = None) -> str | None:
        d = self.serialize(ticker, now)
        return None if d is None else d["status"]

    def get(self, ticker: str) -> PriceUpdate | None:
        """Tick-to-tick view of a priced ticker (None if untracked or pending)."""
        with self._lock:
            e = self._entries.get(ticker)
            if e is None or e.price is None:
                return None
            return PriceUpdate(ticker, e.price, e.previous_price or e.price,
                               e.source_timestamp or 0.0)

    def get_price(self, ticker: str) -> float | None:
        """Last known price regardless of freshness (display only)."""
        with self._lock:
            e = self._entries.get(ticker)
            return None if e is None else e.price

    def usable_price(self, ticker: str, now: float | None = None) -> float | None:
        """Price only if the quote is ``live`` (eligible for trades and valuation)."""
        d = self.serialize(ticker, now)
        if d is None or d["status"] != "live":
            return None
        return d["price"]

    def is_lookup_eligible(self, result: LookupResult, now: float | None = None) -> bool:
        """Whether a provisional (request-local) quote may be used for a fill."""
        if not result.supported or result.price is None:
            return False
        if self.always_live:
            return True
        now = self._clock() if now is None else now
        market = self._market_fn(now)
        if market.state == "open":
            return self._provider_status == "connected" and result.generation == self._generation
        ev = self._closed_evidence_of(result)
        return ev is not None and ev == market_hours.latest_completed_session_date(now)

    def snapshot(self, now: float | None = None) -> dict:
        """Full SSE payload: provider block, market block and every tracked ticker."""
        now = self._clock() if now is None else now
        market = self.market_status(now)
        with self._lock:
            prices = {t: self._serialize(e, now, market) for t, e in self._entries.items()}
            status = self._provider_status
        return {
            "provider": {"name": self.provider_name, "status": status},
            "market": market.to_dict(),
            "prices": prices,
        }

    @property
    def version(self) -> int:
        return self._version

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def __contains__(self, ticker: str) -> bool:
        with self._lock:
            return ticker in self._entries
