"""Ticker normalization and symbol mapping."""

import pytest

from app.errors import ApiError
from app.market.symbols import from_yahoo, normalize_ticker, to_yahoo


@pytest.mark.parametrize("raw,expected", [("aapl", "AAPL"), ("  msft ", "MSFT"),
                                          ("brk-b", "BRK.B"), ("BRK.B", "BRK.B"),
                                          ("spy", "SPY"), ("A", "A")])
def test_normalize(raw, expected):
    assert normalize_ticker(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "1ABC", "TOOLONGTICKER", "AA PL", "AB$",
                                 None, 5, ["AAPL"]])
def test_invalid(raw):
    with pytest.raises(ApiError) as e:
        normalize_ticker(raw)
    assert e.value.status == 422 and e.value.code == "validation_error"
    assert e.value.details[0]["field"] == "ticker"


def test_yahoo_mapping():
    assert to_yahoo("BRK.B") == "BRK-B"
    assert from_yahoo("BRK-B") == "BRK.B"
    assert from_yahoo("aapl") == "AAPL"
