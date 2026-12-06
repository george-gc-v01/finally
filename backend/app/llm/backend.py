"""Adapter from ``ChatService`` to the real backend (planning/BACKEND_INTERFACES.md).

Imports of ``app.portfolio`` happen lazily so this package can be imported (and
unit-tested) independently of the rest of the backend.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any

from app import db as dbmod
from app.llm.service import ChatContext, ChatService, TradeFill


class AppChatBackend:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.db = dbmod.Database(ctx.db_path)

    @staticmethod
    def _svc() -> Any:
        from app.portfolio import service

        return service

    async def capture_epoch(self) -> int:
        return await self.ctx.coordinator.capture_epoch()

    def locked(self, expected_epoch: int) -> AbstractAsyncContextManager[Any]:
        return self.ctx.coordinator.locked(expected_epoch=expected_epoch)

    async def load_context_locked(self, history_limit: int) -> ChatContext:
        svc = self._svc()
        summary = svc.market_summary(self.ctx)
        with self.db.read() as conn:
            history = dbmod.get_recent_chat_messages(conn, history_limit)
        return ChatContext(
            portfolio=svc.get_portfolio(self.ctx),
            watchlist=svc.get_watchlist(self.ctx),
            market=summary.get("market"),
            provider=summary.get("provider"),
            history=history,
        )

    async def save_exchange_locked(
        self, user_message: str, assistant_message: str, actions: list[dict[str, Any]]
    ) -> None:
        with self.db.transaction() as conn:
            dbmod.save_chat_exchange(conn, user_message, assistant_message, actions)

    async def save_user_message_locked(self, user_message: str) -> None:
        with self.db.transaction() as conn:
            dbmod.insert_chat_message(conn, "user", user_message)

    async def trade(
        self, ticker: str, side: str, quantity: float, *, expected_epoch: int
    ) -> TradeFill:
        result = await self._svc().execute_trade(
            self.ctx, ticker, quantity, side, expected_epoch=expected_epoch
        )
        t = result["trade"]
        return TradeFill(quantity=t["quantity"], price=t["price"])

    async def watchlist_add(self, ticker: str, *, expected_epoch: int) -> None:
        await self._svc().add_to_watchlist(self.ctx, ticker, expected_epoch=expected_epoch)

    async def watchlist_remove(self, ticker: str, *, expected_epoch: int) -> None:
        await self._svc().remove_from_watchlist(self.ctx, ticker, expected_epoch=expected_epoch)


def create_chat_service(ctx: Any) -> ChatService:
    """Factory called from the app lifespan; mock mode follows ``LLM_MOCK``."""
    settings = getattr(ctx, "settings", None)
    mock = getattr(settings, "llm_mock", None)
    return ChatService(AppChatBackend(ctx), mock=mock)
