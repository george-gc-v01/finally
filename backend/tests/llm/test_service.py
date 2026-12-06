"""Chat service lifecycle with a fake backend (PLAN.md §9, §12 REVIEW-2 cases)."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.llm import client
from app.llm.schema import LLMResponse, TradeAction, WatchlistAddAction, WatchlistRemoveAction
from app.llm.service import ChatContext, ChatService, TradeFill


class FakeApiError(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class ChatInvalidatedError(FakeApiError):
    def __init__(self):
        super().__init__("chat_invalidated_by_reset", "reset", 409)


class FakeBackend:
    """In-memory portfolio with a cap, mirroring the real rules loosely."""

    CAP = 50

    def __init__(self, cash=10000.0, price=100.0):
        self.lock = asyncio.Lock()
        self.epoch = 0
        self.cash = cash
        self.price = price
        self.positions: dict[str, float] = {}
        self.watchlist: list[str] = []
        self.history: list[dict] = []
        self.log: list[str] = []
        self.contexts: list[ChatContext] = []
        self.on_prepare = None  # async hook

    # -- helpers
    def tracked(self):
        return set(self.watchlist) | set(self.positions)

    def reset(self):
        self.cash = 10000.0
        self.positions.clear()
        self.history.clear()
        self.epoch += 1

    async def reset_async(self):
        async with self.lock:
            self.reset()

    # -- protocol
    async def capture_epoch(self):
        async with self.lock:
            return self.epoch

    def _check(self, expected):
        assert self.lock.locked()
        if expected is not None and expected != self.epoch:
            raise ChatInvalidatedError()

    @asynccontextmanager
    async def locked(self, expected_epoch=None):
        async with self.lock:
            self._check(expected_epoch)
            yield

    async def trade(self, ticker, side, quantity, *, expected_epoch):
        prepared = await self.prepare_trade(ticker, side, quantity)  # pre-lock lookup
        async with self.locked(expected_epoch):
            return await self.trade_locked(ticker, side, quantity, prepared)

    async def watchlist_add(self, ticker, *, expected_epoch):
        prepared = await self.prepare_watchlist_add(ticker)
        async with self.locked(expected_epoch):
            return await self.watchlist_add_locked(ticker, prepared)

    async def watchlist_remove(self, ticker, *, expected_epoch):
        async with self.locked(expected_epoch):
            return await self.watchlist_remove_locked(ticker)

    async def load_context_locked(self, history_limit):
        assert self.lock.locked()
        ctx = ChatContext(
            portfolio={
                "cash_balance": self.cash,
                "total_value": self.cash,
                "market_value": 0,
                "unrealized_pnl": 0,
                "valuation_complete": True,
                "positions": [
                    {"ticker": t, "quantity": q, "avg_cost": "100", "current_price": 100}
                    for t, q in self.positions.items()
                ],
            },
            watchlist=[{"ticker": t, "price": 100, "status": "live"} for t in self.watchlist],
            market={"state": "open", "session": "regular"},
            history=list(self.history[-history_limit:]),
        )
        self.contexts.append(ctx)
        return ctx

    async def prepare_trade(self, ticker, side, quantity):
        self.log.append(f"prepare_trade {ticker}")
        if self.on_prepare:
            await self.on_prepare(ticker)
        if ticker == "BAD":
            raise FakeApiError("unknown_symbol", "BAD is not supported", 404)
        return {"quote": self.price}

    async def trade_locked(self, ticker, side, quantity, prepared):
        assert self.lock.locked()
        ticker = ticker.upper()
        self.log.append(f"trade {side} {quantity} {ticker}")
        if quantity <= 0:
            raise FakeApiError("validation_error", "quantity must be > 0", 422)
        if side == "buy":
            if ticker not in self.tracked() and len(self.tracked()) >= self.CAP:
                raise FakeApiError("tracking_limit_reached", "Tracking limit reached")
            cost = quantity * self.price
            if cost > self.cash:
                raise FakeApiError("insufficient_cash", "Insufficient cash")
            self.cash -= cost
            self.positions[ticker] = self.positions.get(ticker, 0) + quantity
        else:
            if self.positions.get(ticker, 0) < quantity:
                raise FakeApiError("insufficient_shares", "Insufficient shares")
            self.positions[ticker] -= quantity
            if self.positions[ticker] <= 0:
                del self.positions[ticker]
        return TradeFill(quantity=round(quantity, 5), price=self.price)

    async def prepare_watchlist_add(self, ticker):
        if self.on_prepare:
            await self.on_prepare(ticker)
        return None

    async def watchlist_add_locked(self, ticker, prepared):
        assert self.lock.locked()
        self.log.append(f"add {ticker}")
        if ticker in self.watchlist:
            raise FakeApiError("already_exists", f"{ticker} is already on the watchlist")
        if ticker not in self.tracked() and len(self.tracked()) >= self.CAP:
            raise FakeApiError("tracking_limit_reached", "Tracking limit reached")
        self.watchlist.append(ticker)

    async def watchlist_remove_locked(self, ticker):
        assert self.lock.locked()
        self.log.append(f"remove {ticker}")
        if ticker not in self.watchlist:
            raise FakeApiError("not_found", f"{ticker} is not on the watchlist", 404)
        self.watchlist.remove(ticker)

    async def save_exchange_locked(self, user_message, assistant_message, actions):
        assert self.lock.locked()
        self.history.append({"role": "user", "content": user_message, "actions": None})
        self.history.append({"role": "assistant", "content": assistant_message, "actions": actions})

    async def save_user_message_locked(self, user_message):
        assert self.lock.locked()
        self.history.append({"role": "user", "content": user_message, "actions": None})


def scripted(service, replies):
    """Make the service return scripted LLMResponses (or raise) in order."""
    it = iter(replies)

    async def infer(messages, user_message):
        r = next(it)
        if callable(r):
            r = await r()
        if isinstance(r, Exception):
            raise r
        return r

    service._infer = infer


def resp(*actions, message="ok"):
    return LLMResponse(message=message, actions=list(actions))


def trade(t, side, q):
    return TradeAction(type="trade", ticker=t, side=side, quantity=q)


def add(t):
    return WatchlistAddAction(type="watchlist_add", ticker=t)


def rem(t):
    return WatchlistRemoveAction(type="watchlist_remove", ticker=t)


# --------------------------------------------------------------------------


async def test_mock_mode_end_to_end_executes_and_stores():
    be = FakeBackend()
    svc = ChatService(be, mock=True)
    out = await svc.handle("buy 1 AAPL")
    assert out == {
        "message": "Buying 1 AAPL.",
        "actions": [
            {
                "index": 0,
                "type": "trade",
                "ticker": "AAPL",
                "side": "buy",
                "quantity": 1.0,
                "price": 100.0,
                "status": "executed",
                "error": None,
            }
        ],
        "error": False,
    }
    assert be.positions == {"AAPL": 1.0}
    assert [h["role"] for h in be.history] == ["user", "assistant"]
    assert be.history[1]["actions"] == out["actions"]


async def test_mock_negation_executes_nothing():
    be = FakeBackend()
    out = await ChatService(be, mock=True).handle("I don't want to buy AAPL")
    assert out["actions"] == [] and out["error"] is False
    assert be.positions == {}


async def test_ordered_actions_with_failures_continue():
    be = FakeBackend(cash=150.0)
    be.watchlist = ["PYPL"]
    svc = ChatService(be, mock=False)
    scripted(
        svc,
        [
            resp(
                trade("AAPL", "buy", 1),
                add("PYPL"),  # already_exists
                trade("MSFT", "buy", 5),  # insufficient_cash
                trade("BAD", "buy", 1),  # unknown_symbol at prepare
                rem("PYPL"),
                trade("aapl", "sell", 1),
            )
        ],
    )
    out = await svc.handle("go")
    statuses = [
        (a["index"], a["status"], a["error"] and a["error"]["code"]) for a in out["actions"]
    ]
    assert statuses == [
        (0, "executed", None),
        (1, "failed", "already_exists"),
        (2, "failed", "insufficient_cash"),
        (3, "failed", "unknown_symbol"),
        (4, "executed", None),
        (5, "executed", None),
    ]
    assert out["actions"][2]["price"] is None
    assert out["actions"][2]["quantity"] == 5
    assert out["actions"][5]["ticker"] == "AAPL"
    assert out["actions"][1]["error"]["message"] == "PYPL is already on the watchlist"
    assert "side" not in out["actions"][1]
    assert be.history[1]["actions"] == out["actions"]


async def test_unexpected_exception_becomes_internal_error_and_continues():
    be = FakeBackend()
    svc = ChatService(be, mock=False)

    async def boom(*a):
        raise RuntimeError("kaboom")

    be.watchlist_remove_locked = boom
    scripted(svc, [resp(rem("X"), add("Y"))])
    out = await svc.handle("go")
    assert out["actions"][0]["error"] == {
        "code": "internal_error",
        "message": "Internal server error",
    }
    assert out["actions"][1]["status"] == "executed"


async def test_llm_failure_stores_only_user_message():
    be = FakeBackend()
    svc = ChatService(be, mock=False)
    scripted(svc, [client.LLMError(client.MSG_UNREACHABLE)])
    out = await svc.handle("hello")
    assert out == {"message": client.MSG_UNREACHABLE, "actions": [], "error": True}
    assert be.history == [{"role": "user", "content": "hello", "actions": None}]


async def test_missing_key_path_real_client(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    be = FakeBackend()
    out = await ChatService(be, mock=False).handle("hello")
    assert out["error"] is True and out["actions"] == []
    assert out["message"] == client.MSG_NO_KEY


async def test_history_passed_with_action_results():
    be = FakeBackend()
    svc = ChatService(be, mock=True)
    await svc.handle("buy 2 NVDA")
    seen = {}

    async def infer(messages, user_message):
        seen["messages"] = messages
        return resp(message="You bought 2.")

    svc._infer = infer
    await svc.handle("how many did you buy?")
    msgs = seen["messages"]
    assert msgs[2] == {"role": "user", "content": "buy 2 NVDA"}
    assert msgs[3]["content"] == ("Buying 2 NVDA.\n[Action results: buy 2 NVDA executed @ $100.00]")
    assert msgs[-1] == {"role": "user", "content": "how many did you buy?"}


# ---------------------------------------------------------------- REVIEW-2: reset races


async def test_reset_during_inference_invalidates_and_saves_nothing():
    be = FakeBackend()
    svc = ChatService(be, mock=False)
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow():
        started.set()
        await gate.wait()
        return resp(trade("AAPL", "buy", 1))

    scripted(svc, [slow])
    task = asyncio.create_task(svc.handle("buy"))
    await started.wait()
    await be.reset_async()
    gate.set()
    with pytest.raises(ChatInvalidatedError) as ei:
        await task
    assert ei.value.code == "chat_invalidated_by_reset" and ei.value.status == 409
    assert be.positions == {} and be.history == []
    assert not any(line.startswith("trade") for line in be.log)


async def test_reset_invalidates_queued_requests():
    be = FakeBackend()
    svc = ChatService(be, mock=False)
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow():
        started.set()
        await gate.wait()
        return resp()

    scripted(svc, [slow, resp(add("MSFT"))])
    first = asyncio.create_task(svc.handle("one"))
    await started.wait()
    second = asyncio.create_task(svc.handle("two"))  # accepted + queued pre-reset
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await be.reset_async()
    gate.set()
    for t in (first, second):
        with pytest.raises(ChatInvalidatedError):
            await t
    assert be.watchlist == [] and be.history == []
    # A request accepted after the reset works normally.
    scripted(svc, [resp(add("MSFT"))])
    out = await svc.handle("three")
    assert out["actions"][0]["status"] == "executed"


async def test_reset_between_actions_stops_remaining_work():
    be = FakeBackend()
    svc = ChatService(be, mock=False)

    async def hook(ticker):
        if ticker == "MSFT":
            await be.reset_async()

    be.on_prepare = hook
    scripted(svc, [resp(trade("AAPL", "buy", 1), trade("MSFT", "buy", 1), add("TSLA"))])
    with pytest.raises(ChatInvalidatedError):
        await svc.handle("go")
    assert be.log == ["prepare_trade AAPL", "trade buy 1.0 AAPL", "prepare_trade MSFT"]
    assert be.positions == {}  # AAPL erased by reset
    assert be.watchlist == [] and be.history == []


async def test_reset_during_llm_failure_cannot_restore_user_message():
    be = FakeBackend()
    svc = ChatService(be, mock=False)

    async def fail_after_reset():
        await be.reset_async()
        return client.LLMError(client.MSG_UNREACHABLE)

    scripted(svc, [fail_after_reset])
    with pytest.raises(ChatInvalidatedError):
        await svc.handle("hello")
    assert be.history == []


async def test_fifo_second_chat_sees_first_chats_committed_context():
    be = FakeBackend()
    svc = ChatService(be, mock=False)
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow():
        started.set()
        await gate.wait()
        return resp(trade("AAPL", "buy", 3), message="first")

    scripted(svc, [slow, resp(message="second")])
    t1 = asyncio.create_task(svc.handle("one"))
    await started.wait()
    t2 = asyncio.create_task(svc.handle("two"))
    await asyncio.sleep(0.01)
    assert len(be.contexts) == 1  # second has not loaded context yet
    gate.set()
    await t1
    await t2
    second_ctx = be.contexts[1]
    assert second_ctx.portfolio["positions"][0]["quantity"] == 3
    assert [h["content"] for h in second_ctx.history] == ["one", "first"]


async def test_inference_does_not_hold_coordinator_lock():
    be = FakeBackend()
    svc = ChatService(be, mock=False)
    observed = {}

    async def check():
        observed["locked"] = be.lock.locked()
        return resp()

    scripted(svc, [check])
    await svc.handle("x")
    assert observed["locked"] is False


# ---------------------------------------------------------------- REVIEW-2: cap ordering


async def test_cap_unheld_removal_frees_slot():
    be = FakeBackend()
    be.watchlist = [f"T{i}" for i in range(50)]
    svc = ChatService(be, mock=False)
    scripted(svc, [resp(rem("T0"), trade("NEW", "buy", 1))])
    out = await svc.handle("go")
    assert [a["status"] for a in out["actions"]] == ["executed", "executed"]


async def test_cap_held_removal_does_not_free_slot():
    be = FakeBackend()
    be.watchlist = [f"T{i}" for i in range(50)]
    be.positions = {"T0": 1.0}
    svc = ChatService(be, mock=False)
    scripted(svc, [resp(rem("T0"), trade("NEW", "buy", 1), add("ZZZ"))])
    out = await svc.handle("go")
    assert [(a["status"], a["error"] and a["error"]["code"]) for a in out["actions"]] == [
        ("executed", None),
        ("failed", "tracking_limit_reached"),
        ("failed", "tracking_limit_reached"),
    ]
