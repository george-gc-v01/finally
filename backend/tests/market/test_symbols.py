import pytest

from app.market.errors import InvalidTickerError
from app.market.symbols import from_yahoo, normalize_ticker, to_yahoo


@pytest.mark.parametrize(
    "raw,canonical",
    [("aapl", "AAPL"), ("  pypl ", "PYPL"), ("brk-b", "BRK.B"), ("BRK.B", "BRK.B"), ("A", "A")],
)
def test_normalize(raw, canonical):
    assert normalize_ticker(raw) == canonical


@pytest.mark.parametrize(
    "raw", ["", "   ", "1ABC", "TOOLONGTICKER", "AB CD", "$SPY", "^GSPC", None, 5]
)
def test_normalize_rejects(raw):
    with pytest.raises(InvalidTickerError) as e:
        normalize_ticker(raw, field="ticker")
    assert e.value.field == "ticker"


def test_yahoo_mapping_round_trip():
    assert to_yahoo("BRK.B") == "BRK-B"
    assert from_yahoo("BRK-B") == "BRK.B"
    assert from_yahoo(to_yahoo("AAPL")) == "AAPL"
