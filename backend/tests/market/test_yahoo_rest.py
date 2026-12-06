"""Yahoo REST seeding/validation (fake fetcher, no network)."""

import time
from datetime import date

import pytest

from app.market.interface import ProviderUnavailableError
from app.market.yahoo_rest import YahooRestClient, YahooSymbolLookup, parse_quote
from tests.helpers import et


def raw(symbol="AAPL", qt="EQUITY", exchange="NMS", price=190.0, rmt=None, prev=188.0, **kw):
    d = {"symbol": symbol, "quoteType": qt, "exchange": exchange,
         "regularMarketPrice": price, "regularMarketTime": rmt or et(2026, 11, 24, 16),
         "regularMarketPreviousClose": prev}
    d.update(kw)
    return d


class TestParse:
    def test_equity_supported_with_baseline(self):
        r = parse_quote(raw(), now=et(2026, 11, 24, 17))
        assert r.supported and r.price == 190.0
        assert r.previous_close == 188.0 and r.previous_close_date == date(2026, 11, 24)
        assert r.session_date == date(2026, 11, 24)

    def test_etf_accepted(self):
        assert parse_quote(raw("SPY", qt="ETF", exchange="PCX"), now=et(2026, 11, 24, 17)).supported

    @pytest.mark.parametrize("qt,ex", [("CRYPTOCURRENCY", "CCC"), ("INDEX", "SNP"),
                                       ("CURRENCY", "CCY"), ("EQUITY", "LSE"), ("FUTURE", "CME")])
    def test_unsupported(self, qt, ex):
        r = parse_quote(raw("BTC-USD", qt=qt, exchange=ex), now=et(2026, 11, 24, 17))
        assert not r.supported and r.price is None

    def test_hyphen_symbol_mapped_back(self):
        assert parse_quote(raw("BRK-B", exchange="NYQ"), now=et(2026, 11, 24, 17)).ticker == "BRK.B"

    def test_extended_hours_price_preferred_when_newer(self):
        r = parse_quote(raw(postMarketPrice=191.5, postMarketTime=et(2026, 11, 24, 19, 30)),
                        now=et(2026, 11, 24, 21))
        assert r.price == 191.5 and r.source_timestamp == et(2026, 11, 24, 19, 30)

    def test_premarket_baseline_is_last_close(self):
        # 07:00 Tuesday: last regular trade was Monday -> Tuesday's baseline is Monday's close.
        r = parse_quote(raw(price=187.0, rmt=et(2026, 11, 23, 16), prev=185.0),
                        now=et(2026, 11, 24, 7))
        assert r.previous_close == 187.0 and r.previous_close_date == date(2026, 11, 24)

    def test_missing_fields_are_unknown(self):
        r = parse_quote({"symbol": "AAPL", "quoteType": "EQUITY", "exchange": "NMS"},
                        now=time.time())
        assert r.supported and r.price is None and r.previous_close is None


class TestClient:
    async def test_batched_single_call_and_mapping(self):
        calls = []

        def fetch(symbols):
            calls.append(symbols)
            return [raw("AAPL"), raw("BRK-B", exchange="NYQ")]

        client = YahooRestClient(fetch=fetch, clock=lambda: et(2026, 11, 24, 17))
        res = await client.fetch_quotes(["AAPL", "BRK.B", "NOPE"])
        assert calls == [["AAPL", "BRK-B", "NOPE"]]
        assert res["AAPL"].supported and res["BRK.B"].supported
        assert not res["NOPE"].supported  # no data -> unsupported

    async def test_failure_is_provider_unavailable(self):
        def fetch(symbols):
            raise ConnectionError("429 Too Many Requests")

        with pytest.raises(ProviderUnavailableError):
            await YahooRestClient(fetch=fetch).fetch_quotes(["AAPL"])

    async def test_timeout_is_provider_unavailable(self):
        def fetch(symbols):
            time.sleep(0.3)
            return []

        with pytest.raises(ProviderUnavailableError):
            await YahooRestClient(fetch=fetch, timeout=0.05).fetch_quotes(["AAPL"])

    async def test_lookup_stamps_generation(self):
        client = YahooRestClient(fetch=lambda s: [raw("AAPL")])
        lk = YahooSymbolLookup(client, generation=lambda: 7)
        assert (await lk.lookup(["AAPL"]))["AAPL"].generation == 7
