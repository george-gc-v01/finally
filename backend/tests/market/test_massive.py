"""Tests for MassiveDataSource and MassiveSymbolLookup (mocked, no network)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.market.cache import PriceCache
from app.market.interface import ProviderUnavailableError
from app.market.massive_client import MassiveDataSource, MassiveSymbolLookup


def _snap(ticker, price, ts_ms, prev_close=None):
    return SimpleNamespace(
        ticker=ticker,
        last_trade=SimpleNamespace(price=price, timestamp=ts_ms),
        prev_day=SimpleNamespace(close=prev_close) if prev_close is not None else None,
    )


def _source(*tracked):
    cache = PriceCache(provider_name="massive", always_live=False)
    for t in tracked:
        cache.track(t)
    src = MassiveDataSource(api_key="k", price_cache=cache, poll_interval=60)
    src._tickers = list(tracked)
    src._client = MagicMock()
    return cache, src


class TestMassiveDataSource:
    async def test_poll_updates_cache_with_shared_fields(self):
        cache, src = _source("AAPL", "GOOGL")
        snaps = [_snap("AAPL", 190.5, 1707580800000, 189.0), _snap("GOOGL", 175.25, 1707580800000)]
        with patch.object(src, "_fetch_snapshots", return_value=snaps):
            await src._poll_once()
        d = cache.serialize("AAPL")
        assert d["price"] == 190.5
        assert d["previous_close"] == 189.0
        assert d["source"] == "massive"
        assert d["source_timestamp"] == 1707580800.0
        assert cache.provider_status == "connected"

    async def test_nanosecond_timestamps(self):
        cache, src = _source("AAPL")
        with patch.object(src, "_fetch_snapshots",
                          return_value=[_snap("AAPL", 1.0, 1707580800_000_000_000)]):
            await src._poll_once()
        assert cache.serialize("AAPL")["source_timestamp"] == pytest.approx(1707580800.0)

    async def test_malformed_snapshot_skipped(self):
        cache, src = _source("AAPL", "BAD")
        bad = SimpleNamespace(ticker="BAD", last_trade=None)
        with patch.object(src, "_fetch_snapshots",
                          return_value=[_snap("AAPL", 190.5, 1707580800000), bad]):
            await src._poll_once()
        assert cache.get_price("AAPL") == 190.5
        assert cache.serialize("BAD")["status"] == "pending"

    async def test_failure_reports_status(self):
        cache, src = _source("AAPL")
        with patch.object(src, "_fetch_snapshots", side_effect=Exception("429")):
            await src._poll_once()
        assert cache.provider_status == "disconnected"
        with patch.object(src, "_fetch_snapshots", return_value=[_snap("AAPL", 1.0, 1)]):
            await src._poll_once()
        assert cache.provider_status == "connected"
        with patch.object(src, "_fetch_snapshots", side_effect=Exception("down")):
            await src._poll_once()
        assert cache.provider_status == "reconnecting"

    async def test_untracked_snapshot_ignored(self):
        cache, src = _source("AAPL")
        with patch.object(src, "_fetch_snapshots", return_value=[_snap("ZZZ", 5.0, 1)]):
            await src._poll_once()
        assert "ZZZ" not in cache

    async def test_add_remove_desired_set(self):
        cache, src = _source("AAPL")
        await src.add_ticker("TSLA")
        await src.add_ticker("TSLA")
        assert src.get_tickers() == ["AAPL", "TSLA"]
        await src.remove_ticker("AAPL")
        assert src.get_tickers() == ["TSLA"]
        assert "AAPL" in cache  # cache membership is reconciliation's job

    async def test_empty_tickers_skips_poll(self):
        _, src = _source()
        with patch.object(src, "_fetch_snapshots") as f:
            await src._poll_once()
        f.assert_not_called()

    async def test_stop_is_idempotent(self):
        _, src = _source("AAPL")
        await src.stop()
        await src.stop()


def _lookup(details=None, details_exc=None, snap=None, snap_exc=None):
    client = MagicMock()
    if details_exc:
        client.get_ticker_details.side_effect = details_exc
    else:
        client.get_ticker_details.return_value = details
    if snap_exc:
        client.get_snapshot_ticker.side_effect = snap_exc
    else:
        client.get_snapshot_ticker.return_value = snap
    cache = PriceCache(provider_name="massive", always_live=False)
    return MassiveSymbolLookup("k", cache, client=client)


class TestMassiveLookup:
    async def test_supported_stock_with_snapshot(self):
        lk = _lookup(SimpleNamespace(market="stocks", locale="us", type="CS",
                                     primary_exchange="XNAS"),
                     snap=_snap("AAPL", 190.0, 1707580800000, 188.0))
        r = (await lk.lookup(["AAPL"]))["AAPL"]
        assert r.supported and r.price == 190.0 and r.previous_close == 188.0

    async def test_etf_supported(self):
        lk = _lookup(SimpleNamespace(market="stocks", locale="us", type="ETF"),
                     snap=_snap("SPY", 500.0, 1707580800000))
        assert (await lk.lookup(["SPY"]))["SPY"].supported

    async def test_crypto_unsupported(self):
        lk = _lookup(SimpleNamespace(market="crypto", locale="global", type="CRYPTO"))
        assert not (await lk.lookup(["BTCUSD"]))["BTCUSD"].supported

    async def test_not_found_unsupported(self):
        lk = _lookup(details_exc=Exception("NOT_FOUND"))
        assert not (await lk.lookup(["ZZZZ"]))["ZZZZ"].supported

    async def test_transport_failure_unavailable(self):
        lk = _lookup(details_exc=ConnectionError("boom"))
        with pytest.raises(ProviderUnavailableError):
            await lk.lookup(["AAPL"])

    async def test_supported_without_price(self):
        lk = _lookup(SimpleNamespace(market="stocks", locale="us", type="CS"),
                     snap_exc=Exception("no snapshot on this plan"))
        r = (await lk.lookup(["AAPL"]))["AAPL"]
        assert r.supported and r.price is None
