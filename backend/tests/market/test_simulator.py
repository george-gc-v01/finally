"""GBMSimulator maths."""

import math

import numpy as np
import pytest

from app.market.seed_prices import SEED_PRICES
from app.market.simulator import GBMSimulator


def sim_with(*tickers, seed=0, **kw) -> GBMSimulator:
    sim = GBMSimulator(rng=np.random.default_rng(seed), **kw)
    for t in tickers:
        sim.add_ticker(t, SEED_PRICES.get(t, 100.0))
    return sim


def test_step_returns_all_tickers_positive_at_4dp():
    sim = sim_with("AAPL", "GOOGL")
    for _ in range(200):
        out = sim.step()
        assert set(out) == {"AAPL", "GOOGL"}
        for p in out.values():
            assert p > 0 and round(p, 4) == p


def test_start_price_is_used():
    sim = sim_with()
    sim.add_ticker("PYPL", 61.25)
    assert sim.get_price("PYPL") == 61.25


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf])
def test_invalid_start_price_rejected(bad):
    with pytest.raises(ValueError):
        sim_with().add_ticker("X", bad)


def test_add_remove_and_duplicates():
    sim = sim_with("AAPL")
    sim.add_ticker("AAPL", 1.0)  # duplicate: no-op, price unchanged
    assert sim.get_price("AAPL") == SEED_PRICES["AAPL"]
    sim.add_ticker("TSLA", 250.0)
    assert "TSLA" in sim.step()
    sim.remove_ticker("TSLA")
    sim.remove_ticker("NOPE")
    assert sim.get_tickers() == ["AAPL"]
    assert sim.get_price("TSLA") is None


def test_empty_step():
    assert sim_with().step() == {}


def test_seeded_rng_is_deterministic():
    a = [sim_with("AAPL", "MSFT", seed=42).step() for _ in range(1)]
    b = [sim_with("AAPL", "MSFT", seed=42).step() for _ in range(1)]
    assert a == b


def test_prices_change_over_time():
    sim = sim_with("AAPL")
    for _ in range(1000):
        sim.step()
    assert sim.get_price("AAPL") != SEED_PRICES["AAPL"]


def test_gbm_log_return_statistics():
    """Over many steps, log returns have mean ≈ (mu − σ²/2)dt·n and sd ≈ σ√(dt·n)."""
    dt = 1 / 252  # daily steps make the statistics visible
    n_paths, n_steps = 2000, 20
    finals = []
    for k in range(n_paths):
        sim = GBMSimulator(dt=dt, event_probability=0.0, rng=np.random.default_rng(k))
        sim.add_ticker("JPM", 100.0)  # sigma 0.18, mu 0.04
        for _ in range(n_steps):
            sim.step()
        finals.append(math.log(sim.get_price("JPM") / 100.0))
    t = dt * n_steps
    assert np.mean(finals) == pytest.approx((0.04 - 0.5 * 0.18**2) * t, abs=0.01)
    assert np.std(finals) == pytest.approx(0.18 * math.sqrt(t), rel=0.1)


def test_tech_stocks_are_correlated():
    sim = GBMSimulator(dt=1 / 252, event_probability=0.0, rng=np.random.default_rng(1))
    for t in ("AAPL", "MSFT", "JPM"):
        sim.add_ticker(t, 100.0)
    rets = {t: [] for t in ("AAPL", "MSFT", "JPM")}
    prev = {t: 100.0 for t in rets}
    for _ in range(4000):
        out = sim.step()
        for t in rets:
            p = sim.get_price(t)
            rets[t].append(math.log(p / prev[t]))
            prev[t] = p
        assert set(out) == set(rets)
    assert np.corrcoef(rets["AAPL"], rets["MSFT"])[0, 1] == pytest.approx(0.6, abs=0.05)
    assert np.corrcoef(rets["AAPL"], rets["JPM"])[0, 1] == pytest.approx(0.3, abs=0.05)


def test_random_events_fire():
    sim = sim_with("AAPL", event_probability=1.0, dt=1e-12)
    before = sim.get_price("AAPL")
    sim.step()
    move = abs(sim.get_price("AAPL") / before - 1)
    assert 0.019 < move < 0.051


@pytest.mark.parametrize(
    "a,b,rho",
    [
        ("AAPL", "GOOGL", 0.6),
        ("JPM", "V", 0.5),
        ("TSLA", "AAPL", 0.3),
        ("AAPL", "JPM", 0.3),
        ("ZZZ", "AAPL", 0.3),
    ],
)
def test_pairwise_correlation(a, b, rho):
    assert GBMSimulator._pairwise_correlation(a, b) == rho


def test_cholesky_lifecycle():
    sim = sim_with("AAPL")
    assert sim._cholesky is None
    sim.add_ticker("MSFT", 400.0)
    assert sim._cholesky is not None


def test_cholesky_falls_back_on_non_pd_matrix(monkeypatch):
    """Review §4.8: a bad correlation table must not crash add_ticker."""
    monkeypatch.setattr(GBMSimulator, "_pairwise_correlation", staticmethod(lambda a, b: 1.5))
    sim = sim_with("AAPL", "MSFT", "NVDA")
    assert sim._cholesky is None
    assert len(sim.step()) == 3


def test_fifty_tickers_matrix_is_positive_definite():
    sim = sim_with()
    for i in range(50):
        sim.add_ticker(f"T{i}", 100.0)
    for t in ("AAPL", "MSFT", "JPM", "V", "TSLA"):
        sim.add_ticker(t, 100.0)
    assert sim._cholesky is not None


def test_default_dt_is_reasonable():
    assert 0 < GBMSimulator.DEFAULT_DT < 1e-4
