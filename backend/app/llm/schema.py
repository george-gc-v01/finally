"""Structured-output model for the chat LLM (PLAN.md §9).

One Pydantic model, ``LLMResponse``, is both the ``response_format`` passed to
LiteLLM (which derives the strict JSON schema from it) and the parser
(``LLMResponse.model_validate_json``). Mock mode builds the same model.

The action union is a plain ``Union`` of variants that each carry a ``Literal``
``type`` tag. Pydantic still selects the right variant from the tag, and the
generated JSON schema uses ``anyOf`` (accepted by strict structured outputs)
rather than ``oneOf``.
"""

from __future__ import annotations

from typing import Literal, Union

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TradeAction(_Strict):
    type: Literal["trade"]
    ticker: str
    side: Literal["buy", "sell"]
    quantity: float


class WatchlistAddAction(_Strict):
    type: Literal["watchlist_add"]
    ticker: str


class WatchlistRemoveAction(_Strict):
    type: Literal["watchlist_remove"]
    ticker: str


Action = Union[TradeAction, WatchlistAddAction, WatchlistRemoveAction]


class LLMResponse(_Strict):
    message: str = Field(description="Conversational reply shown to the user")
    actions: list[Action] = Field(
        description="Ordered actions to execute; [] when there is nothing to do"
    )
