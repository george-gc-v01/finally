"""Mock command parser (PLAN.md §9 LLM Mock Mode, §12 Mock parser)."""

import pytest

from app.llm.mock import DEFAULT_MESSAGE, GUIDANCE, NEGATED_MESSAGE, mock_response


def actions(msg):
    return [a.model_dump() for a in mock_response(msg).actions]


def test_add():
    r = mock_response("add PYPL")
    assert r.message == "Added PYPL to your watchlist."
    assert actions("add PYPL") == [{"type": "watchlist_add", "ticker": "PYPL"}]


def test_remove():
    r = mock_response("Remove tsla please")
    assert r.message == "Removed TSLA from your watchlist."
    assert actions("Remove tsla please") == [{"type": "watchlist_remove", "ticker": "TSLA"}]


def test_buy_with_quantity():
    r = mock_response("buy 5 NVDA")
    assert r.message == "Buying 5 NVDA."
    assert actions("buy 5 NVDA") == [
        {"type": "trade", "ticker": "NVDA", "side": "buy", "quantity": 5.0}
    ]


def test_sell_default_quantity():
    r = mock_response("sell AAPL")
    assert r.message == "Selling 1 AAPL."
    assert actions("sell AAPL") == [
        {"type": "trade", "ticker": "AAPL", "side": "sell", "quantity": 1.0}
    ]


def test_lowercase_and_case_insensitive_command():
    assert actions("BUY 2 aapl") == [
        {"type": "trade", "ticker": "AAPL", "side": "buy", "quantity": 2.0}
    ]


def test_decimal_quantity_and_dotted_ticker():
    r = mock_response("buy 0.5 BRK.B")
    assert r.message == "Buying 0.5 BRK.B."
    assert actions("buy 0.5 BRK.B") == [
        {"type": "trade", "ticker": "BRK.B", "side": "buy", "quantity": 0.5}
    ]


def test_hyphen_class_share_normalized():
    assert actions("add brk-b")[0]["ticker"] == "BRK.B"


def test_trailing_period_and_exclamation_end_of_message():
    assert actions("Please buy 1 AAPL.")[0]["ticker"] == "AAPL"
    assert actions("buy 1 AAPL!")[0]["ticker"] == "AAPL"


def test_only_first_command_runs_semicolon():
    assert actions("buy AAPL; add MSFT") == [
        {"type": "trade", "ticker": "AAPL", "side": "buy", "quantity": 1.0}
    ]


def test_multi_sentence_first_command_by_position():
    # "add" appears textually before "buy": no command-type priority.
    assert actions("Hi there. Add MSFT. Then buy 3 AAPL.") == [
        {"type": "watchlist_add", "ticker": "MSFT"}
    ]
    assert actions("sell 2 TSLA and then add MSFT") == [
        {"type": "trade", "ticker": "TSLA", "side": "sell", "quantity": 2.0}
    ]


@pytest.mark.parametrize(
    "msg,cmd",
    [
        ("please add to my watchlist", "add"),
        ("buy abc! AAPL", "buy"),
        ("add 5 AAPL", "add"),
        ("buy", "buy"),
        ("sell.", "sell"),
        ("remove", "remove"),
        ("buy 0 AAPL", "buy"),
        ("buy -5 AAPL", "buy"),
        ("buy 5", "buy"),
        ("buy 5. AAPL", "buy"),
        ("buy 1.2.3 AAPL", "buy"),
        ("buy $5 AAPL", "buy"),
        ("buy TOOLONGTICKER", "buy"),
    ],
)
def test_malformed_gives_guidance_no_actions(msg, cmd):
    r = mock_response(msg)
    assert r.actions == []
    assert r.message == GUIDANCE[cmd]


def test_malformed_first_command_does_not_try_later():
    r = mock_response("add to my list. buy 1 AAPL")
    assert r.actions == []
    assert r.message == GUIDANCE["add"]


@pytest.mark.parametrize(
    "msg",
    [
        "I don't want to buy AAPL",
        "I don’t want to buy AAPL",
        "do not sell TSLA",
        "never buy GME",
    ],
)
def test_negation(msg):
    r = mock_response(msg)
    assert r.actions == []
    assert r.message == NEGATED_MESSAGE


def test_negation_in_later_clause_does_not_cancel():
    assert actions("buy 1 AAPL. I will not sell.")[0]["side"] == "buy"


def test_negated_first_command_does_not_skip_to_later():
    r = mock_response("I don't want to buy AAPL; add MSFT")
    assert r.actions == []


def test_incidental_mentions():
    for msg in ["should I buy or sell?", "what's a buyback?", "Is it time to sell?"]:
        assert mock_response(msg).actions == [], msg


def test_word_boundaries():
    for msg in ["buyback AAPL", "address MSFT", "reseller NVDA", "selling TSLA"]:
        r = mock_response(msg)
        assert r.actions == [] and r.message == DEFAULT_MESSAGE, msg


def test_anything_else():
    r = mock_response("How is my portfolio doing?")
    assert r.message == DEFAULT_MESSAGE
    assert r.actions == []


def test_uppercase_stopword_allowed_as_ticker():
    # "or" in lower case is English; "ON" in capitals is a ticker.
    assert actions("buy 1 ON")[0]["ticker"] == "ON"
