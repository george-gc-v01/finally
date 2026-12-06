"""Chat lifecycle (PLAN.md §9 "How It Works", "Acceptance, ordering and reset").

``ChatService.handle(message)`` runs one chat request:

1. Accept: capture ``portfolio_epoch`` under the coordinator lock, then wait in a
   FIFO queue (one lifecycle at a time).
2. Under the lock: verify the epoch, load the portfolio context and the last 20
   chat messages.
3. Outside the lock: one LLM call (or the deterministic mock).
4. For each action in order: the backend's trade/watchlist services, given the
   captured epoch; they do any pre-lock symbol lookup, then check the epoch in the
   same lock scope as the mutation. Failed actions don't stop later ones.
5. Under the lock: verify the epoch and store the user and assistant messages
   atomically.

An epoch mismatch at any check raises the API's ``ChatInvalidatedError`` (409
``chat_invalidated_by_reset``); nothing from that request is stored.

The service talks to the rest of the backend only through ``ChatBackend``, so it
can be unit-tested with fakes; ``app.llm.backend`` adapts the real services.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.llm import client
from app.llm.mock import mock_response, normalize_ticker
from app.llm.prompt import HISTORY_LIMIT, build_context, build_messages
from app.llm.schema import Action, LLMResponse, TradeAction, WatchlistAddAction

logger = logging.getLogger(__name__)

INVALIDATED_CODE = "chat_invalidated_by_reset"


def is_invalidation(exc: BaseException) -> bool:
    return getattr(exc, "code", None) == INVALIDATED_CODE


@dataclass
class ChatContext:
    portfolio: dict[str, Any]
    watchlist: list[dict[str, Any]]
    market: dict[str, Any] | None = None
    provider: dict[str, Any] | None = None
    history: Sequence[Any] = field(default_factory=list)


@dataclass
class TradeFill:
    quantity: float
    price: float


class ChatBackend(Protocol):
    """What the chat service needs from the rest of the backend.

    ``locked(expected_epoch)`` holds the tracking coordinator lock and raises the
    ``chat_invalidated_by_reset`` error (an exception whose ``code`` is that
    string) before yielding if the epoch changed. ``*_locked`` methods are called
    inside it. The mutation methods take the lock themselves, check
    ``expected_epoch`` in the same lock scope as their mutation, and raise the
    API's ``ApiError`` (``code``/``message``) for business failures.
    """

    async def capture_epoch(self) -> int: ...

    def locked(self, expected_epoch: int) -> AbstractAsyncContextManager[Any]: ...

    async def load_context_locked(self, history_limit: int) -> ChatContext: ...

    async def save_exchange_locked(
        self, user_message: str, assistant_message: str, actions: list[dict[str, Any]]
    ) -> None: ...

    async def save_user_message_locked(self, user_message: str) -> None: ...

    async def trade(
        self, ticker: str, side: str, quantity: float, *, expected_epoch: int
    ) -> TradeFill: ...

    async def watchlist_add(self, ticker: str, *, expected_epoch: int) -> None: ...

    async def watchlist_remove(self, ticker: str, *, expected_epoch: int) -> None: ...


def _error_of(exc: BaseException) -> dict[str, str]:
    code = getattr(exc, "code", None)
    message = getattr(exc, "message", None)
    if isinstance(code, str) and code:
        return {"code": code, "message": str(message) if message else str(exc)}
    logger.error("Unexpected error executing chat action", exc_info=exc)
    return {"code": "internal_error", "message": "Internal server error"}


def _display_ticker(raw: str) -> str:
    return normalize_ticker(raw) or raw


class ChatService:
    def __init__(self, backend: ChatBackend, *, mock: bool | None = None) -> None:
        self.backend = backend
        self._mock = mock
        self._queue = asyncio.Lock()  # FIFO: asyncio.Lock wakes waiters in arrival order

    @property
    def mock(self) -> bool:
        return client.is_mock_mode() if self._mock is None else self._mock

    async def handle(self, message: str) -> dict[str, Any]:
        """Run one chat request. Raises the backend's invalidation error on reset."""
        epoch = await self.backend.capture_epoch()
        async with self._queue:
            return await self._lifecycle(message, epoch)

    async def aclose(self) -> None:
        return None

    async def _infer(self, messages: list[dict[str, str]], user_message: str) -> LLMResponse:
        if self.mock:
            return mock_response(user_message)
        return await client.complete(messages)

    async def _lifecycle(self, message: str, epoch: int) -> dict[str, Any]:
        be = self.backend

        async with be.locked(epoch):
            ctx = await be.load_context_locked(HISTORY_LIMIT)

        messages = build_messages(
            build_context(ctx.portfolio, ctx.watchlist, ctx.market, ctx.provider),
            ctx.history,
            message,
        )

        try:
            reply = await self._infer(messages, message)
        except client.LLMError as exc:
            async with be.locked(epoch):
                await be.save_user_message_locked(message)
            return {"message": exc.user_message, "actions": [], "error": True}

        results: list[dict[str, Any]] = []
        for index, action in enumerate(reply.actions):
            results.append(await self._run_action(index, action, epoch))

        async with be.locked(epoch):
            await be.save_exchange_locked(message, reply.message, results)

        return {"message": reply.message, "actions": results, "error": False}

    async def _run_action(self, index: int, action: Action, epoch: int) -> dict[str, Any]:
        be = self.backend
        result: dict[str, Any] = {
            "index": index,
            "type": action.type,
            "ticker": _display_ticker(action.ticker),
        }
        if isinstance(action, TradeAction):
            result.update(side=action.side, quantity=action.quantity, price=None)
        result.update(status="failed", error=None)

        try:
            if isinstance(action, TradeAction):
                fill = await be.trade(
                    action.ticker, action.side, action.quantity, expected_epoch=epoch
                )
                result.update(quantity=fill.quantity, price=fill.price)
            elif isinstance(action, WatchlistAddAction):
                await be.watchlist_add(action.ticker, expected_epoch=epoch)
            else:
                await be.watchlist_remove(action.ticker, expected_epoch=epoch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if is_invalidation(exc):
                raise
            result["error"] = _error_of(exc)
            return result

        result["status"] = "executed"
        return result
