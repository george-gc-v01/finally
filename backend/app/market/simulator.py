"""GBM-based market simulator."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time

import numpy as np

from .cache import PriceCache
from .interface import MarketDataSource, ProviderUnavailableError, SymbolLookup
from .market_hours import expected_baseline_date
from .models import LookupResult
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
from .yahoo_rest import YahooRestClient

logger = logging.getLogger(__name__)


def static_seed_price(ticker: str) -> float:
    """Static seed price, or a random $50-$300 start for unknown tickers."""
    return SEED_PRICES.get(ticker) or round(random.uniform(50.0, 300.0), 2)


class GBMSimulator:
    """Geometric Brownian Motion simulator for correlated stock prices.

    Math:
        S(t+dt) = S(t) * exp((mu - sigma^2/2) * dt + sigma * sqrt(dt) * Z)

    Where:
        S(t)   = current price
        mu     = annualized drift (expected return)
        sigma  = annualized volatility
        dt     = time step as fraction of a trading year
        Z      = correlated standard normal random variable

    The tiny dt (~8.5e-8 for 500ms ticks over 252 trading days * 6.5h/day)
    produces sub-cent moves per tick that accumulate naturally over time.
    """

    # 500ms expressed as a fraction of a trading year
    # 252 trading days * 6.5 hours/day * 3600 seconds/hour = 5,896,800 seconds
    TRADING_SECONDS_PER_YEAR = 252 * 6.5 * 3600  # 5,896,800
    DEFAULT_DT = 0.5 / TRADING_SECONDS_PER_YEAR  # ~8.48e-8

    def __init__(
        self,
        tickers: list[str],
        dt: float = DEFAULT_DT,
        event_probability: float = 0.001,
        initial_prices: dict[str, float] | None = None,
    ) -> None:
        self._dt = dt
        self._event_prob = event_probability

        # Per-ticker state
        self._tickers: list[str] = []
        self._prices: dict[str, float] = {}
        self._params: dict[str, dict[str, float]] = {}

        # Cholesky decomposition of the correlation matrix (for correlated moves)
        self._cholesky: np.ndarray | None = None

        # Initialize all starting tickers
        initial_prices = initial_prices or {}
        for ticker in tickers:
            self._add_ticker_internal(ticker, initial_prices.get(ticker))
        self._rebuild_cholesky()

    # --- Public API ---

    def step(self) -> dict[str, float]:
        """Advance all tickers by one time step. Returns {ticker: new_price}.

        This is the hot path — called every 500ms. Keep it fast.
        """
        n = len(self._tickers)
        if n == 0:
            return {}

        # Generate n independent standard normal draws
        z_independent = np.random.standard_normal(n)

        # Apply Cholesky to get correlated draws
        if self._cholesky is not None:
            z_correlated = self._cholesky @ z_independent
        else:
            z_correlated = z_independent

        result: dict[str, float] = {}
        for i, ticker in enumerate(self._tickers):
            params = self._params[ticker]
            mu = params["mu"]
            sigma = params["sigma"]

            # GBM: S(t+dt) = S(t) * exp((mu - 0.5*sigma^2)*dt + sigma*sqrt(dt)*Z)
            drift = (mu - 0.5 * sigma**2) * self._dt
            diffusion = sigma * math.sqrt(self._dt) * z_correlated[i]
            self._prices[ticker] *= math.exp(drift + diffusion)

            # Random event: ~0.1% chance per tick per ticker
            # With 10 tickers at 2 ticks/sec, expect an event ~every 50 seconds
            if random.random() < self._event_prob:
                shock_magnitude = random.uniform(0.02, 0.05)
                shock_sign = random.choice([-1, 1])
                self._prices[ticker] *= 1 + shock_magnitude * shock_sign
                logger.debug(
                    "Random event on %s: %.1f%% %s",
                    ticker,
                    shock_magnitude * 100,
                    "up" if shock_sign > 0 else "down",
                )

            result[ticker] = round(self._prices[ticker], 2)

        return result

    def add_ticker(self, ticker: str, price: float | None = None) -> None:
        """Add a ticker to the simulation. Rebuilds the correlation matrix."""
        if ticker in self._prices:
            return
        self._add_ticker_internal(ticker, price)
        self._rebuild_cholesky()

    def remove_ticker(self, ticker: str) -> None:
        """Remove a ticker from the simulation. Rebuilds the correlation matrix."""
        if ticker not in self._prices:
            return
        self._tickers.remove(ticker)
        del self._prices[ticker]
        del self._params[ticker]
        self._rebuild_cholesky()

    def get_price(self, ticker: str) -> float | None:
        """Current price for a ticker, or None if not tracked."""
        return self._prices.get(ticker)

    def get_tickers(self) -> list[str]:
        """Return the list of currently tracked tickers."""
        return list(self._tickers)

    # --- Internals ---

    def _add_ticker_internal(self, ticker: str, price: float | None = None) -> None:
        """Add a ticker without rebuilding Cholesky (for batch initialization)."""
        if ticker in self._prices:
            return
        self._tickers.append(ticker)
        self._prices[ticker] = price if price and price > 0 else static_seed_price(ticker)
        self._params[ticker] = TICKER_PARAMS.get(ticker, dict(DEFAULT_PARAMS))

    def _rebuild_cholesky(self) -> None:
        """Rebuild the Cholesky decomposition of the ticker correlation matrix.

        Called whenever tickers are added or removed. O(n^2) but n < 50.
        """
        n = len(self._tickers)
        if n <= 1:
            self._cholesky = None
            return

        # Build the correlation matrix
        corr = np.eye(n)
        for i in range(n):
            for j in range(i + 1, n):
                rho = self._pairwise_correlation(self._tickers[i], self._tickers[j])
                corr[i, j] = rho
                corr[j, i] = rho

        self._cholesky = np.linalg.cholesky(corr)

    @staticmethod
    def _pairwise_correlation(t1: str, t2: str) -> float:
        """Determine correlation between two tickers based on sector grouping.

        Correlation structure:
          - Same tech sector:   0.6
          - Same finance sector: 0.5
          - TSLA with anything: 0.3 (it does its own thing)
          - Cross-sector:       0.3
          - Unknown tickers:    0.3
        """
        tech = CORRELATION_GROUPS["tech"]
        finance = CORRELATION_GROUPS["finance"]

        # TSLA is in tech set but behaves independently
        if t1 == "TSLA" or t2 == "TSLA":
            return TSLA_CORR

        if t1 in tech and t2 in tech:
            return INTRA_TECH_CORR
        if t1 in finance and t2 in finance:
            return INTRA_FINANCE_CORR

        return CROSS_GROUP_CORR


class SimulatorDataSource(MarketDataSource):
    """MarketDataSource backed by the GBM simulator.

    Runs a background task that steps the simulator every ``update_interval``
    seconds and writes prices for tracked tickers to the PriceCache. With
    ``live_seeds`` the starting prices (and previous closes) come from one
    batched Yahoo REST call (5 s timeout), falling back to static seeds.
    """

    name = "simulator"

    def __init__(
        self,
        price_cache: PriceCache,
        update_interval: float = 0.5,
        event_probability: float = 0.001,
        live_seeds: bool = False,
        rest: YahooRestClient | None = None,
    ) -> None:
        self._cache = price_cache
        self._interval = update_interval
        self._event_prob = event_probability
        self._live_seeds = live_seeds
        self._rest = rest
        self._sim: GBMSimulator | None = None
        self._task: asyncio.Task | None = None
        self._previous_close: dict[str, float] = {}

    async def fetch_live_seeds(self, tickers: list[str]) -> dict[str, LookupResult]:
        """Latest Yahoo price/previous close for tickers; {} when disabled or unreachable."""
        if not self._live_seeds or not tickers:
            return {}
        rest = self._rest or YahooRestClient()
        try:
            results = await rest.fetch_quotes(tickers)
        except ProviderUnavailableError as exc:
            logger.warning("Simulator live seeds unavailable, using static seeds: %s", exc)
            return {}
        return {t: r for t, r in results.items() if r.supported and r.price}

    async def start(self, tickers: list[str]) -> None:
        seeds = await self.fetch_live_seeds(list(tickers))
        initial = {t: r.price for t, r in seeds.items()}
        for t, r in seeds.items():
            if r.previous_close:
                self._previous_close[t] = r.previous_close
        self._sim = GBMSimulator(
            tickers=list(tickers),
            event_probability=self._event_prob,
            initial_prices=initial,
        )
        for ticker in tickers:
            self._publish(ticker, self._sim.get_price(ticker))
        self._task = asyncio.create_task(self._run_loop(), name="simulator-loop")
        logger.info(
            "Simulator started with %d tickers (%d live seeds)", len(tickers), len(seeds)
        )

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        logger.info("Simulator stopped")

    async def add_ticker(self, ticker: str, lookup: LookupResult | None = None) -> None:
        if self._sim is None:
            self._sim = GBMSimulator(tickers=[], event_probability=self._event_prob)
        if ticker in self._sim.get_tickers():
            return
        price = lookup.price if lookup and lookup.price else None
        prev_close = lookup.previous_close if lookup else None
        if price is None:
            seed = (await self.fetch_live_seeds([ticker])).get(ticker)
            if seed:
                price, prev_close = seed.price, seed.previous_close
        if prev_close:
            self._previous_close[ticker] = prev_close
        self._sim.add_ticker(ticker, price)
        self._publish(ticker, self._sim.get_price(ticker))
        logger.info("Simulator: added ticker %s", ticker)

    async def remove_ticker(self, ticker: str) -> None:
        if self._sim:
            self._sim.remove_ticker(ticker)
        self._previous_close.pop(ticker, None)
        logger.info("Simulator: removed ticker %s", ticker)

    def get_tickers(self) -> list[str]:
        return self._sim.get_tickers() if self._sim else []

    def seed_price(self, ticker: str) -> float | None:
        """Current simulated price for a ticker in the simulation, else None."""
        return self._sim.get_price(ticker) if self._sim else None

    def _publish(self, ticker: str, price: float | None) -> None:
        if price is None:
            return
        if ticker not in self._previous_close:
            # The simulator may use its seed price as the baseline for its trading date.
            self._previous_close[ticker] = price
        self._cache.update(
            ticker,
            price,
            previous_close=self._previous_close[ticker],
            previous_close_date=expected_baseline_date(),
            source="simulator",
        )

    async def _run_loop(self) -> None:
        """Core loop: step the simulation, write to cache, sleep."""
        while True:
            try:
                if self._sim:
                    for ticker, price in self._sim.step().items():
                        self._cache.update(ticker, price, source="simulator")
            except Exception:
                logger.exception("Simulator step failed")
            await asyncio.sleep(self._interval)


class SimulatorSymbolLookup(SymbolLookup):
    """Accepts any well-formed ticker; quotes follow the simulator's seed policy."""

    def __init__(self, source: SimulatorDataSource) -> None:
        self._source = source

    async def lookup(self, tickers: list[str]) -> dict[str, LookupResult]:
        now = time.time()
        out: dict[str, LookupResult] = {}
        missing = [t for t in tickers if self._source.seed_price(t) is None]
        seeds = await self._source.fetch_live_seeds(missing)
        for t in tickers:
            price = self._source.seed_price(t)
            prev = None
            if price is None and t in seeds:
                price, prev = seeds[t].price, seeds[t].previous_close
            if price is None:
                price = static_seed_price(t)
            out[t] = LookupResult(
                ticker=t,
                supported=True,
                price=price,
                source_timestamp=now,
                previous_close=prev,
                previous_close_date=expected_baseline_date(now) if prev else None,
                quote_type="EQUITY",
                source="simulator",
                fetched_at=now,
            )
        return out
