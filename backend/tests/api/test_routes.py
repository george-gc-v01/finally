"""HTTP status codes, response shapes and the error envelope (PLAN.md §8)."""

import os

import pytest
from fastapi.testclient import TestClient


def envelope(r, status, code):
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    return body["error"]


class TestShapes:
    def test_health(self, api_client):
        assert api_client.get("/health").json() == {"status": "ok"}

    def test_portfolio_shape(self, api_client):
        p = api_client.get("/portfolio").json()
        assert set(p) == {"cash_balance", "total_value", "market_value", "unrealized_pnl",
                          "valuation_complete", "positions"}
        assert p["cash_balance"] == 10000.0 and p["positions"] == []

    def test_trade_and_portfolio(self, api_client):
        r = api_client.post("/portfolio/trade", json={"ticker": "aapl", "quantity": 10,
                                                      "side": "buy"})
        assert r.status_code == 200
        body = r.json()
        assert set(body) == {"trade", "portfolio"}
        assert set(body["trade"]) == {"ticker", "side", "quantity", "price", "executed_at"}
        pos = body["portfolio"]["positions"][0]
        assert set(pos) == {"ticker", "quantity", "cost_basis", "avg_cost", "current_price",
                            "price_status", "market_value", "unrealized_pnl",
                            "unrealized_pnl_pct"}
        assert isinstance(pos["cost_basis"], str) and isinstance(pos["avg_cost"], str)

    def test_history(self, api_client):
        api_client.post("/portfolio/trade", json={"ticker": "AAPL", "quantity": 1,
                                                  "side": "buy"})
        h = api_client.get("/portfolio/history").json()
        assert h and set(h[0]) == {"total_value", "recorded_at"}

    def test_watchlist_crud(self, api_client, ctx):
        items = api_client.get("/watchlist").json()
        assert [i["ticker"] for i in items] == ["AAPL", "MSFT"]
        for key in ("ticker", "price", "previous_price", "previous_close",
                    "daily_change_percent", "direction", "status", "age_seconds"):
            assert key in items[0]
        ctx.lookup.prices["PYPL"] = 61.0
        r = api_client.post("/watchlist", json={"ticker": "pypl"})
        assert r.status_code == 201 and r.json()["ticker"] == "PYPL"
        envelope(api_client.post("/watchlist", json={"ticker": "PYPL"}), 409, "already_exists")
        r = api_client.delete("/watchlist/pypl")
        assert r.status_code == 204 and r.content == b""
        envelope(api_client.delete("/watchlist/PYPL"), 404, "not_found")

    def test_delete_path_normalizes_hyphen(self, api_client, ctx):
        ctx.lookup.prices["BRK.B"] = 500.0
        api_client.post("/watchlist", json={"ticker": "BRK.B"})
        assert api_client.delete("/watchlist/brk-b").status_code == 204

    def test_reset(self, api_client):
        api_client.post("/portfolio/trade", json={"ticker": "AAPL", "quantity": 1,
                                                  "side": "buy"})
        p = api_client.post("/portfolio/reset").json()
        assert p["cash_balance"] == 10000.0 and p["positions"] == []


class TestErrors:
    def test_malformed_json(self, api_client):
        r = api_client.post("/portfolio/trade", content="{bad",
                            headers={"content-type": "application/json"})
        envelope(r, 400, "invalid_request")

    @pytest.mark.parametrize("body", ["[1, 2]", '"text"', "5"])
    def test_non_object_body(self, api_client, body):
        r = api_client.post("/portfolio/trade", content=body,
                            headers={"content-type": "application/json"})
        envelope(r, 400, "invalid_request")

    def test_missing_and_extra_fields(self, api_client):
        e = envelope(api_client.post("/portfolio/trade", json={"ticker": "AAPL"}),
                     422, "validation_error")
        fields = {d["field"] for d in e["details"]}
        assert {"quantity", "side"} <= fields
        e = envelope(api_client.post("/portfolio/trade",
                                     json={"ticker": "AAPL", "quantity": 1, "side": "buy",
                                           "x": 1}), 422, "validation_error")
        assert e["details"][0]["field"] == "x"

    @pytest.mark.parametrize("q", ["NaN", "Infinity", "-Infinity"])
    def test_nan_infinite(self, api_client, q):
        r = api_client.post("/portfolio/trade",
                            content='{"ticker":"AAPL","quantity":%s,"side":"buy"}' % q,
                            headers={"content-type": "application/json"})
        e = envelope(r, 422, "validation_error")
        assert e["details"] == [{"field": "quantity", "problem": "must be a finite number"}]

    def test_business_rule_409(self, api_client):
        e = envelope(api_client.post("/portfolio/trade",
                                     json={"ticker": "AAPL", "quantity": 0.001, "side": "buy"}),
                     409, "below_minimum_trade_value")
        assert e["details"] is None

    def test_unknown_symbol_and_503(self, api_client, ctx):
        envelope(api_client.post("/watchlist", json={"ticker": "ZZZZ"}), 404, "unknown_symbol")
        ctx.lookup.fail = True
        e = envelope(api_client.post("/watchlist", json={"ticker": "ZZZZ"}), 503,
                     "provider_unavailable")
        assert e["message"] == "Couldn't reach the market data provider — try again"

    def test_invalid_ticker_grammar(self, api_client):
        envelope(api_client.post("/watchlist", json={"ticker": "!!"}), 422, "validation_error")
        envelope(api_client.delete("/watchlist/1BAD"), 422, "validation_error")

    def test_unknown_api_path(self, api_client):
        envelope(api_client.get("/nope"), 404, "not_found")
        envelope(api_client.post("/portfolio/nope"), 404, "not_found")

    @pytest.mark.parametrize("method,path,allow", [
        ("post", "/health", "GET"),
        ("delete", "/portfolio", "GET"),
        ("get", "/portfolio/trade", "POST"),
        ("put", "/portfolio/history", "GET"),
        ("get", "/portfolio/reset", "POST"),
        ("put", "/watchlist", "GET, POST"),
        ("get", "/watchlist/AAPL", "DELETE"),
        ("post", "/stream/prices", "GET"),
        ("get", "/chat", "POST"),
    ])
    def test_wrong_method_405_with_allow(self, api_client, method, path, allow):
        r = getattr(api_client, method)(path)
        envelope(r, 405, "method_not_allowed")
        assert sorted(x.strip() for x in r.headers["allow"].split(",")) == \
            sorted(x.strip() for x in allow.split(","))

    def test_unhandled_error_is_500_envelope(self, api_client, monkeypatch):
        def boom(ctx):
            raise RuntimeError("x")

        monkeypatch.setattr("app.portfolio.service.get_portfolio", boom)
        envelope(api_client.get("/portfolio"), 500, "internal_error")


class TestFullApp:
    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DB_PATH", str(tmp_path / "app.db"))
        static = tmp_path / "static"
        static.mkdir()
        (static / "index.html").write_text("<html>FinAlly</html>")
        monkeypatch.setenv("STATIC_DIR", str(static))
        from app.main import create_app

        with TestClient(create_app()) as c:
            yield c

    def test_lifespan_and_static(self, client):
        assert client.get("/api/health").json() == {"status": "ok"}
        assert "FinAlly" in client.get("/").text
        wl = client.get("/api/watchlist").json()
        assert len(wl) == 10 and all(i["status"] == "live" for i in wl)

    def test_api_boundary_not_masked_by_static(self, client):
        envelope(client.get("/api/unknown"), 404, "not_found")
        r = client.delete("/api/portfolio")
        envelope(r, 405, "method_not_allowed")
        assert r.headers["allow"] == "GET"

    def test_chat_mock_through_services(self, client):
        r = client.post("/api/chat", json={"message": "buy 1 AAPL"})
        body = r.json()
        assert body["actions"][0]["status"] == "executed"
        assert client.get("/api/portfolio").json()["positions"][0]["ticker"] == "AAPL"

    def test_startup_log(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("DB_PATH", str(tmp_path / "b.db"))
        import logging

        from app.main import create_app

        with caplog.at_level(logging.INFO):
            with TestClient(create_app()):
                pass
        assert "FinAlly running at http://localhost:8000" in caplog.text

    def test_bad_provider_stops_startup(self, tmp_path, monkeypatch):
        from app.main import create_app
        from app.market import MarketConfigError

        monkeypatch.setenv("DB_PATH", str(tmp_path / "c.db"))
        monkeypatch.setenv("MARKET_DATA_PROVIDER", "massive")
        with pytest.raises(MarketConfigError):
            with TestClient(create_app()):
                pass
        assert os.environ["MARKET_DATA_PROVIDER"] == "massive"
