"""POST /api/chat through the real app (mock LLM, simulator, temp DB)."""

import time

import pytest

main = pytest.importorskip("app.main")
from fastapi.testclient import TestClient  # noqa: E402

from app import db as dbmod  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("LLM_MOCK", "true")
    monkeypatch.setenv("MARKET_DATA_PROVIDER", "simulator")
    monkeypatch.setenv("SIMULATOR_LIVE_SEEDS", "false")
    with TestClient(main.create_app()) as c:
        c.db = dbmod.Database(tmp_path / "chat.db")
        yield c


def _chat(c, message, attempts=20):
    """Retry briefly while the simulator's first prices arrive."""
    for _ in range(attempts):
        r = c.post("/api/chat", json={"message": message})
        acts = r.json().get("actions") or []
        if not any(
            (a.get("error") or {}).get("code") == "price_unavailable_or_stale" for a in acts
        ):
            return r
        time.sleep(0.25)
    return r


def _history(c):
    with c.db.read() as conn:
        return dbmod.get_recent_chat_messages(conn, 50)


def test_buy_executes_and_is_stored(client):
    r = _chat(client, "buy 1 AAPL")
    assert r.status_code == 200
    body = r.json()
    assert body["error"] is False
    assert body["message"] == "Buying 1 AAPL."
    (a,) = body["actions"]
    assert a["index"] == 0 and a["type"] == "trade" and a["ticker"] == "AAPL"
    assert a["status"] == "executed" and a["error"] is None
    assert a["quantity"] == 1.0 and a["price"] > 0

    port = client.get("/api/portfolio").json()
    assert [p["ticker"] for p in port["positions"]] == ["AAPL"]

    hist = _history(client)
    assert [(m.role, m.content) for m in hist][-2:] == [
        ("user", "buy 1 AAPL"),
        ("assistant", "Buying 1 AAPL."),
    ]
    assert hist[-1].actions == body["actions"]


def test_negated_command_executes_nothing(client):
    body = client.post("/api/chat", json={"message": "I don't want to buy AAPL"}).json()
    assert body["actions"] == [] and body["error"] is False
    assert client.get("/api/portfolio").json()["positions"] == []


def test_failed_action_reported_inline(client):
    body = client.post("/api/chat", json={"message": "add AAPL"}).json()  # default watchlist
    (a,) = body["actions"]
    assert a["status"] == "failed"
    assert a["error"]["code"] == "already_exists"
    assert "AAPL" in a["error"]["message"]


def test_sell_more_than_owned_fails(client):
    body = client.post("/api/chat", json={"message": "sell 5 MSFT"}).json()
    (a,) = body["actions"]
    assert a["status"] == "failed" and a["price"] is None
    assert a["error"]["code"] == "insufficient_shares"


@pytest.mark.parametrize(
    "payload",
    [{"message": ""}, {"message": "   "}, {}, {"message": 5}, {"message": "hi", "extra": 1}],
)
def test_validation_errors(client, payload):
    r = client.post("/api/chat", json=payload)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert isinstance(err["details"], list) and err["details"]


def test_malformed_json(client):
    r = client.post("/api/chat", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_request"


def test_wrong_method(client):
    r = client.get("/api/chat")
    assert r.status_code == 405
    assert r.json()["error"]["code"] == "method_not_allowed"
    assert "POST" in r.headers.get("allow", "")


def test_reset_clears_chat_history_and_chat_still_works(client):
    client.post("/api/chat", json={"message": "hello"})
    assert _history(client)
    assert client.post("/api/portfolio/reset").status_code == 200
    assert _history(client) == []
    body = client.post("/api/chat", json={"message": "hello again"}).json()
    assert body["message"] == "This is a mock response from FinAlly."
    assert len(_history(client)) == 2
