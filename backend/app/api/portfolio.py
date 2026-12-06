"""Portfolio routes (PLAN.md §8)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from app.context import AppContext, get_ctx
from app.portfolio import service

router = APIRouter()


class TradeRequest(BaseModel):
    # Values are validated by the service (same rules as chat actions).
    model_config = ConfigDict(extra="forbid")

    ticker: Any
    quantity: Any
    side: Any


@router.get("/portfolio")
async def get_portfolio(ctx: AppContext = Depends(get_ctx)) -> dict:
    return service.get_portfolio(ctx)


@router.post("/portfolio/trade")
async def trade(body: TradeRequest, ctx: AppContext = Depends(get_ctx)) -> dict:
    return await service.execute_trade(ctx, body.ticker, body.quantity, body.side)


@router.get("/portfolio/history")
async def history(ctx: AppContext = Depends(get_ctx)) -> list[dict]:
    return service.get_history(ctx)


@router.post("/portfolio/reset")
async def reset(ctx: AppContext = Depends(get_ctx)) -> dict:
    return await service.reset_portfolio(ctx)
