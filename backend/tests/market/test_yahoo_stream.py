"""Yahoo frame decoding (pure)."""

import json

import pytest

from app.market.yahoo_stream import decode_frame, encode_frame, tick_from_fields


def test_decode_ms_time_and_missing_fields():
    t = decode_frame(encode_frame(id="BRK-B", price=480.25, time=1764000000123, price_hint=2))
    assert t.ticker == "BRK.B" and t.price == 480.25
    assert t.source_timestamp == pytest.approx(1764000000.123)
    assert t.session is None and t.previous_close is None  # absent → unknown, never 0


def test_float32_noise_rounded_by_price_hint():
    t = decode_frame(
        encode_frame(
            id="AAPL",
            price=190.52,
            time=1764000000000,
            price_hint=2,
            market_hours=1,
            previous_close=189.1,
        )
    )
    assert t.price == 190.52 and t.previous_close == 189.1 and t.session == "regular"


def test_sub_dollar_defaults_to_4dp():
    t = tick_from_fields(id="PENNY", price=0.123456, time=1764000000000)
    assert t.price == 0.1235


def test_string_int64_from_dict_fixture():
    t = tick_from_fields(id="AAPL", price=190.52, time="1764000000000", market_hours=2)
    assert t.session == "post" and t.source_timestamp == 1764000000.0


def test_seconds_time_tolerated():
    assert tick_from_fields(id="AAPL", price=1.0, time=1764000000).source_timestamp == 1764000000


@pytest.mark.parametrize("mh", [0, 3])
def test_pre_and_extended_derive_from_clock(mh):
    assert (
        tick_from_fields(id="AAPL", price=1.0, time=1764000000000, market_hours=mh).session is None
    )


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        json.dumps({"type": "heartbeat"}),
        json.dumps({"message": "!!!notbase64"}),
        json.dumps([1, 2]),
        encode_frame(id="AAPL", time=1764000000000),  # no price
        encode_frame(id="AAPL", price=190.0),  # no time
        encode_frame(price=190.0, time=1764000000000),  # no id
    ],
)
def test_unusable_frames_return_none(raw):
    assert decode_frame(raw) is None


def test_bytes_frame():
    assert (
        decode_frame(encode_frame(id="SPY", price=600.0, time=1764000000000).encode()).ticker
        == "SPY"
    )
