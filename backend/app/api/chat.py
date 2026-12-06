"""``POST /api/chat`` (PLAN.md §8 API Contract, §9). Owned by llm-engineer.

Declared without the ``/api`` prefix; ``create_api_app()`` includes ``router``
in the ``/api`` sub-application.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictStr, field_validator

from app.context import AppContext, get_ctx
from app.llm import create_chat_service

router = APIRouter()


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: StrictStr

    @field_validator("message")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be empty")
        return v


@router.post("/chat")
async def chat(body: ChatRequest, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if ctx.chat is None:
        ctx.chat = create_chat_service(ctx)
    # ChatInvalidatedError (409 chat_invalidated_by_reset) propagates to the API
    # error handler, which renders the standard envelope.
    return await ctx.chat.handle(body.message)
