"""GBM-based market simulator: GBMSimulator, SimulatorDataSource, SimulatorLookup."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import date

import numpy as np

from .cache import PriceCache
from .interface import MarketDataSource, SymbolLookup, cancel_tasks
from .live_seeds import fetch_live_seeds
from .market_hours import AlwaysOpenCalendar, MarketCalendar
from .models import LookupBatch, LookupResult, ProviderStatus
from .seed_prices import (
    CORRELATION_GROUPS,
    CROSS_GROUP_CORR,
    DEFAULT_PARAMS,
    INTRA_FINANCE_CORR,
    INTRA_TECH_CORR,
    SEED_PRICES,
    TICKER_PARAMS,
    TSLA_CORR,
)
from .symbols import normalize_ticker
from .yahoo_quotes import YahooQuoteClient

logger = logging.getLogger(__name__)

PRICE_DECIMALS = 4  # PLAN preserves quote precision; cents rounding happens at settlement


class GBMSimulator:
    """Geometric Brownian Motion simulator for correlated stock prices.

    Math:
        S(t+dt) = S(t) * exp((mu - sigma^2/2) * dt + sigma * sqrt(dt) * Z)

    Where mu is the annualized drift, sigma the annualized volatility, dt the time step
    as a fraction of a trading year and Z a correlated standard normal draw (Cholesky).
    The tiny dt (~8.5e-8 for 500ms ticks) produces sub-cent moves that accumulate.
    """

    # 252 trading days * 6.5 hours/day * 3600 seconds/hour = 5,896,800 seconds
    TRADING_SECONDS_PER_YEAR = 252 * 6.5 * 3600
    DEFAULT_DT = 0.5 / TRADING_SECONDS_PER_YEAR  # ~8.48e-8

    def __init__(
        self,
        dt: float = DEFAULT_DT,
        event_probability: float = 0.001,
        rng: np.random.Generator | None = None,
    ) -> None:
        self._dt = dt
        self._event_prob = event_probability
        self._rng = rng if rng is not None else np.random.default_rng()
        self._tickers: list[str] = []
        self._prices: dict[str, float] = {}
        self._params: dict[str, dict[str, float]] = {}
        self._cholesky: np.ndarray | None = None

    # --- Public API ---

    def step(self) -> dict[str, float]:
        """Advance all tickers by one time step. Returns {ticker: new_price} at 4 dp."""
        n = len(self._tickers)
        if n == 0:
            return {}
        z = self._rng.standard_normal(n)
        if self._cholesky is not None:
            z = self._cholesky @ z
        sqrt_dt = math.sqrt(self._dt)
        out: dict[str, float] = {}
        for i, t in enumerate(self._tickers):
            mu, sigma = self._params[t]["mu"], self._params[t]["sigma"]
            p = self._prices[t] * math.exp(
                (mu - 0.5 * sigma**2) * self._dt + sigma * sqrt_dt * z[i]
            )
            # Random event: ~0.1% chance per tick per ticker of a 2-5% move
            if self._rng.random() < self._event_prob:
                shock = float(self._rng.uniform(0.02, 0.05))
                sign = 1 if self._rng.random() < 0.5 else -1
                p *= 1 + shock * sign
                logger.debug("Random event on %s: %+.1f%%", t, shock * sign * 100)
            self._prices[t] = p
            out[t] = round(p, PRICE_DECIMALS)
        return out

    def add_ticker(self, ticker: str, start_price: float) -> None:
        """Add a ticker at `start_price` (the data source's seeding policy decides it)."""
        if ticker in self._prices:
            return
        if not (math.isfinite(start_price) and start_price > 0):
            raise ValueError(f"start price for {ticker} must be positive, got {start_price}")
        self._tickers.append(ticker)
        self._prices[ticker] = float(start_price)
        self._params[ticker] = dict(TICKER_PARAMS.get(ticker, DEFAULT_PARAMS))
        self._rebuild_cholesky()

    def remove_ticker(self, ticker: str) -> None:
        if ticker not in self._prices:
            return
        self._tickers.remove(ticker)
        del self._prices[ticker]
        del self._params[ticker]
        self._rebuild_cholesky()

    def get_price(self, ticker: str) -> float | None:
        return self._prices.get(ticker)

    def get_tickers(self) -> list[str]:
        return list(self._tickers)

    # --- Internals ---

    def _rebuild_cholesky(self) -> None:
        """Cholesky of the sector correlation matrix. O(n^2), n ≤ 50."""
        n = len(self._tickers)
        if n <= 1:
            self._cholesky = None
            return
        corr = np.eye(n)
        for i in range(n):
            for j in range(i + 1, n):
                rho = self._pairwise_correlation(self._tickers[i], self._tickers[j])
                corr[i, j] = corr[j, i] = rho
        try:
            self._cholesky = np.linalg.cholesky(corr)
        except np.linalg.LinAlgError:
            logger.error("Correlation matrix not positive-definite; using independent draws")
            self._cholesky = None

    @staticmethod
    def _pairwise_correlation(t1: str, t2: str) -> float:
        """Tech 0.6, finance 0.5, TSLA / cross-sector / unknown 0.3."""
        tech = CORRELATION_GROUPS["tech"]
        finance = CORRELATION_GROUPS["finance"]
        if t1 == "TSLA" or t2 == "TSLA":
            return TSLA_CORR
        if t1 in tech and t2 in tech:
            return INTRA_TECH_CORR
        if t1 in finance and t2 in finance:
            return INTRA_FINANCE_CORR
        return CROSS_GROUP_CORR


class SimulatorDataSource(MarketDataSource):
    """MarketDataSource backed by the GBM simulator.

    Always open, always connected while running, every quote live. Starting prices
    come from Yahoo when live seeds are on (one batched call, silent fallback), else
    from SEED_PRICES, else a random price in $50–$300.
    """

    name = "simulator"

    def __init__(
        self,
        cache: PriceCache,
        *,
        live_seeds: bool = True,
        quote_client: YahooQuoteClient | None = None,
        update_interval: float = 0.5,
        event_probability: float = 0.001,
        rng: np.random.Generator | None = None,
        calendar: MarketCalendar | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._cache = cache
        self._live_seeds = live_seeds
        self._quotes = quote_client
        self._interval = update_interval
        self._rng = rng if rng is not None else np.random.default_rng()
        self._sim = GBMSimulator(event_probability=event_probability, rng=self._rng)
        self._calendar = calendar or AlwaysOpenCalendar()
        self._clock = clock
        self._baseline: dict[str, float] = {}
        self._baseline_date: date | None = None
        self._task: asyncio.Task | None = None
        self._last_ts = 0.0

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(
        self, tickers: Sequence[str], seeds: Mapping[str, LookupResult] | None = None
    ) -> None:
        if self._task is not None:
            raise RuntimeError("SimulatorDataSource already started")
        seeds = dict(seeds or {})
        todo = [t for t in tickers if t not in seeds and t not in self._sim.get_tickers()]
        resolved = await self.resolve_seeds(todo)
        for t in tickers:
            s = seeds.get(t)
            if s is not None and s.price is not None:
                self._install(t, s.price, s.previous_close)
            elif t in resolved:
                self._install(t, *resolved[t])
        self._cache.set_provider_status(ProviderStatus.CONNECTED)
        self._task = asyncio.create_task(self._run(), name="simulator-loop")
        logger.info(
            "Simulator started with %d tickers (live seeds: %s)", len(tickers), self._live_seeds
        )

    async def stop(self) -> None:
        await cancel_tasks(self._task)
        self._task = None
        self._cache.set_provider_status(ProviderStatus.DISCONNECTED)

    async def add_ticker(self, ticker: str, seed: LookupResult | None = None) -> None:
        if ticker in self._sim.get_tickers():
            return
        if seed is not None and seed.price is not None:
            self._install(ticker, seed.price, seed.previous_close)
        else:
            price, prev = (await self.resolve_seeds([ticker]))[ticker]
            self._install(ticker, price, prev)
        logger.info("Simulator: added ticker %s", ticker)

    async def remove_ticker(self, ticker: str) -> None:
        self._sim.remove_ticker(ticker)  # cache untouched: reconciliation untracks
        self._baseline.pop(ticker, None)

    def get_tickers(self) -> list[str]:
        return self._sim.get_tickers()

    # ── seeding (live → static → random) ─────────────────────────────────────
    async def resolve_seeds(self, tickers: Sequence[str]) -> dict[str, tuple[float, float]]:
        """{ticker: (start price, previous close)} for each ticker. Never raises."""
        live = (
            await fetch_live_seeds(self._quotes, tickers)
            if self._live_seeds and self._quotes is not None and tickers
            else {}
        )
        out: dict[str, tuple[float, float]] = {}
        for t in tickers:
            if t in live:
                out[t] = (live[t].price, live[t].previous_close or live[t].price)
            elif t in SEED_PRICES:
                out[t] = (SEED_PRICES[t], SEED_PRICES[t])
            else:
                p = round(float(self._rng.uniform(50.0, 300.0)), 2)
                out[t] = (p, p)
        return out

    def _timestamp(self) -> float:
        """Strictly increasing source timestamps, so every tick is newer than the last."""
        now = self._clock()
        self._last_ts = max(now, self._last_ts + 1e-6)
        return self._last_ts

    def _install(self, ticker: str, price: float, previous_close: float | None) -> None:
        ts = self._timestamp()
        day = self._calendar.current_trading_date(ts)
        self._sim.add_ticker(ticker, price)
        self._baseline[ticker] = previous_close or price
        self._baseline_date = self._baseline_date or day
        self._cache.update(
            ticker,
            round(price, PRICE_DECIMALS),
            source_timestamp=ts,
            received_at=ts,
            previous_close=self._baseline[ticker],
            baseline_date=day,
        )

    # ── helpers used by SimulatorLookup ──────────────────────────────────────
    def current_price(self, ticker: str) -> float | None:
        p = self._sim.get_price(ticker)
        return round(p, PRICE_DECIMALS) if p is not None else None

    def baseline(self, ticker: str) -> float | None:
        return self._baseline.get(ticker)

    # ── loop ─────────────────────────────────────────────────────────────────
    def step_once(self) -> None:
        """One simulation step written to the cache (the loop body; testable directly)."""
        ts = self._timestamp()
        day = self._calendar.current_trading_date(ts)
        if self._baseline_date is not None and day != self._baseline_date:
            # 04:00 ET rollover: the simulated "previous close" is the price now.
            self._baseline = {
                t: round(p, PRICE_DECIMALS)
                for t in self._sim.get_tickers()
                if (p := self._sim.get_price(t)) is not None
            }
        self._baseline_date = day
        for t, p in self._sim.step().items():
            self._cache.update(
                t,
                p,
                source_timestamp=ts,
                received_at=ts,
                previous_close=self._baseline.get(t),
                baseline_date=day,
            )
        self._cache.mark_activity(ts)

    async def _run(self) -> None:
        while True:
            try:
                self.step_once()
            except Exception:
                logger.exception("Simulator step failed")  # the loop never dies
            await asyncio.sleep(self._interval)


class SimulatorLookup(SymbolLookup):
    """Accepts any canonical symbol. Never unknown, never 503."""

    def __init__(
        self,
        source: SimulatorDataSource,
        cache: PriceCache,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._source, self._cache, self._clock = source, cache, clock

    async def lookup(self, symbols: Sequence[str]) -> LookupBatch:
        symbols = list(dict.fromkeys(normalize_ticker(s) for s in symbols))
        gen = self._cache.coverage_generation
        untracked = [s for s in symbols if self._source.current_price(s) is None]
        seeds = await self._source.resolve_seeds(untracked)
        now = self._clock()
        day = AlwaysOpenCalendar().current_trading_date(now)
        found: dict[str, LookupResult] = {}
        for s in symbols:
            cur = self._source.current_price(s)
            price, prev = (cur, self._source.baseline(s)) if cur is not None else seeds[s]
            found[s] = LookupResult(
                symbol=s,
                instrument_type="EQUITY",
                exchange=None,
                price=price,
                source="simulator",
                source_timestamp=now,
                previous_close=prev,
                previous_close_for_trading_date=day,
                fetched_at=now,
                generation=gen,
                session_evidence=None,
            )
        return LookupBatch(found=found)
