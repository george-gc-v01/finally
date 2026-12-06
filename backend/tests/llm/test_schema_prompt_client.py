"""Structured output model, prompt/context/history and LiteLLM client (mocked)."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.llm import client
from app.llm.prompt import (
    SYSTEM_PROMPT,
    assistant_turn_text,
    build_context,
    build_messages,
    history_messages,
)
from app.llm.schema import LLMResponse, TradeAction, WatchlistAddAction, WatchlistRemoveAction

# ---------------------------------------------------------------- schema


def test_parses_all_variants_in_order():
    raw = json.dumps(
        {
            "message": "ok",
            "actions": [
                {"type": "watchlist_remove", "ticker": "X"},
                {"type": "trade", "ticker": "AAPL", "side": "buy", "quantity": 10},
                {"type": "watchlist_add", "ticker": "PYPL"},
                {"type": "trade", "ticker": "TSLA", "side": "sell", "quantity": 0.5},
            ],
        }
    )
    r = LLMResponse.model_validate_json(raw)
    assert [type(a) for a in r.actions] == [
        WatchlistRemoveAction,
        TradeAction,
        WatchlistAddAction,
        TradeAction,
    ]
    assert r.actions[1].quantity == 10.0


def test_empty_actions_ok():
    assert LLMResponse.model_validate_json('{"message": "hi", "actions": []}').actions == []


@pytest.mark.parametrize(
    "raw",
    [
        '{"message": "hi"}',  # actions required
        '{"actions": []}',  # message required
        '{"message": "hi", "actions": [], "extra": 1}',
        '{"message": "hi", "actions": [{"type": "trade", "ticker": "A", "side": "buy"}]}',
        '{"message": "hi", "actions": [{"type": "trade", "ticker": "A", "side": "hold", "quantity": 1}]}',
        '{"message": "hi", "actions": [{"type": "watchlist_add", "ticker": "A", "quantity": 1}]}',
        '{"message": "hi", "actions": [{"type": "short", "ticker": "A"}]}',
        "not json",
    ],
)
def test_rejects_invalid(raw):
    with pytest.raises(ValidationError):
        LLMResponse.model_validate_json(raw)


def test_json_schema_is_strict_compatible():
    schema = LLMResponse.model_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"message", "actions"}
    for name in ("TradeAction", "WatchlistAddAction", "WatchlistRemoveAction"):
        d = schema["$defs"][name]
        assert d["additionalProperties"] is False
        assert set(d["required"]) == set(d["properties"])
    assert "anyOf" in schema["properties"]["actions"]["items"]


# ---------------------------------------------------------------- prompt

PORTFOLIO = {
    "cash_balance": 8095.0,
    "total_value": 10012.4,
    "market_value": 1917.4,
    "unrealized_pnl": 12.4,
    "valuation_complete": True,
    "positions": [
        {
            "ticker": "AAPL",
            "quantity": 10.0,
            "cost_basis": "1905.00",
            "avg_cost": "190.500000000000",
            "current_price": 191.74,
            "price_status": "live",
            "market_value": 1917.4,
            "unrealized_pnl": 12.4,
            "unrealized_pnl_pct": 0.6509,
        }
    ],
}
WATCHLIST = [
    {"ticker": "AAPL", "price": 191.74, "daily_change_percent": 0.7509, "status": "live"},
    {"ticker": "PYPL", "price": None, "daily_change_percent": None, "status": "pending"},
]


def test_system_prompt_identity():
    assert "FinAlly, an AI trading assistant" in SYSTEM_PROMPT
    assert "$1" in SYSTEM_PROMPT


def test_build_context_contents():
    ctx = build_context(PORTFOLIO, WATCHLIST, {"state": "closed", "session": None})
    assert "Market: closed" in ctx
    assert "Cash: $8,095.00" in ctx
    assert "Total value: $10,012.40" in ctx
    assert "AAPL: 10 sh" in ctx and "avg cost $190.50" in ctx and "+0.65%" in ctx
    assert "PYPL: n/a" in ctx and "pending" in ctx


def test_build_context_incomplete_valuation():
    p = dict(
        PORTFOLIO,
        total_value=None,
        market_value=None,
        unrealized_pnl=None,
        valuation_complete=False,
    )
    p["positions"] = [
        dict(
            PORTFOLIO["positions"][0],
            current_price=None,
            market_value=None,
            unrealized_pnl=None,
            unrealized_pnl_pct=None,
            price_status="pending",
        )
    ]
    ctx = build_context(p, [], {"state": "open", "session": "regular"})
    assert "unavailable" in ctx
    assert "Market: open (regular)" in ctx
    assert "(empty)" in ctx


def test_assistant_turn_includes_action_results():
    actions = [
        {
            "index": 0,
            "type": "trade",
            "ticker": "NVDA",
            "side": "buy",
            "quantity": 5,
            "price": 875.2,
            "status": "executed",
            "error": None,
        },
        {
            "index": 1,
            "type": "watchlist_add",
            "ticker": "PYPL",
            "status": "failed",
            "error": {"code": "already_exists", "message": "PYPL is already on the watchlist"},
        },
    ]
    assert assistant_turn_text("Done — bought 5 NVDA at $875.20.", actions) == (
        "Done — bought 5 NVDA at $875.20.\n"
        "[Action results: buy 5 NVDA executed @ $875.20; add PYPL failed "
        "(already_exists: PYPL is already on the watchlist)]"
    )


def test_assistant_turn_failed_trade_and_remove():
    actions = [
        {
            "index": 0,
            "type": "watchlist_remove",
            "ticker": "X",
            "status": "executed",
            "error": None,
        },
        {
            "index": 1,
            "type": "trade",
            "ticker": "AAPL",
            "side": "sell",
            "quantity": 0.12345,
            "price": None,
            "status": "failed",
            "error": {"code": "insufficient_shares", "message": "nope"},
        },
    ]
    assert assistant_turn_text("m", actions).endswith(
        "[Action results: remove X executed; sell 0.12345 AAPL failed (insufficient_shares: nope)]"
    )


def test_assistant_turn_without_actions_is_plain():
    assert assistant_turn_text("hello", []) == "hello"
    assert assistant_turn_text("hello", None) == "hello"


def test_history_messages_from_rows_and_dicts():
    rows = [
        SimpleNamespace(role="user", content="buy 1 AAPL", actions=None),
        SimpleNamespace(
            role="assistant",
            content="Buying 1 AAPL.",
            actions=[
                {
                    "index": 0,
                    "type": "trade",
                    "ticker": "AAPL",
                    "side": "buy",
                    "quantity": 1,
                    "price": 190.123456,
                    "status": "executed",
                    "error": None,
                }
            ],
        ),
        {"role": "user", "content": "thanks", "actions": None},
        {"role": "assistant", "content": "np", "actions": "[]"},
    ]
    msgs = history_messages(rows)
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert msgs[1]["content"].endswith("[Action results: buy 1 AAPL executed @ $190.1235]")
    assert msgs[3]["content"] == "np"


def test_build_messages_order():
    msgs = build_messages("CTX", [{"role": "user", "content": "old", "actions": None}], "new")
    assert msgs[0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert msgs[1] == {"role": "system", "content": "CTX"}
    assert msgs[2] == {"role": "user", "content": "old"}
    assert msgs[-1] == {"role": "user", "content": "new"}


# ---------------------------------------------------------------- client


def _resp(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")


async def test_client_success_passes_skill_params(monkeypatch, with_key):
    seen = {}

    async def fake(**kwargs):
        seen.update(kwargs)
        return _resp('{"message": "hi", "actions": []}')

    monkeypatch.setattr(client, "_acompletion", fake)
    r = await client.complete([{"role": "user", "content": "x"}])
    assert r.message == "hi"
    assert seen["model"] == "openrouter/openai/gpt-oss-120b"
    assert seen["extra_body"] == {"provider": {"order": ["cerebras"]}}
    assert seen["reasoning_effort"] == "low"
    assert seen["allowed_openai_params"] == ["reasoning_effort"]
    assert seen["response_format"] is LLMResponse


async def test_client_missing_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    async def fake(**kwargs):  # pragma: no cover - must not be called
        raise AssertionError("network call attempted")

    monkeypatch.setattr(client, "_acompletion", fake)
    with pytest.raises(client.LLMError) as ei:
        await client.complete([])
    assert ei.value.user_message == client.MSG_NO_KEY


async def test_client_network_error(monkeypatch, with_key):
    async def fake(**kwargs):
        raise ConnectionError("boom")

    monkeypatch.setattr(client, "_acompletion", fake)
    with pytest.raises(client.LLMError) as ei:
        await client.complete([])
    assert ei.value.user_message == client.MSG_UNREACHABLE


async def test_client_timeout(monkeypatch, with_key):
    async def fake(**kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(client, "_acompletion", fake)
    monkeypatch.setattr(client, "TIMEOUT_SECONDS", -4.95)  # wait_for timeout = 0.05s
    with pytest.raises(client.LLMError) as ei:
        await client.complete([])
    assert ei.value.user_message == client.MSG_UNREACHABLE


@pytest.mark.parametrize("content", ['{"message": "hi"}', "garbage", "", None])
async def test_client_bad_output(monkeypatch, with_key, content):
    async def fake(**kwargs):
        return _resp(content)

    monkeypatch.setattr(client, "_acompletion", fake)
    with pytest.raises(client.LLMError) as ei:
        await client.complete([])
    assert ei.value.user_message == client.MSG_BAD_OUTPUT


def test_mock_mode_flag(monkeypatch):
    monkeypatch.setenv("LLM_MOCK", "true")
    assert client.is_mock_mode()
    monkeypatch.setenv("LLM_MOCK", "false")
    assert not client.is_mock_mode()
