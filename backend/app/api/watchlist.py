"""Watchlist routes (PLAN.md §8)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict

from app.context import AppContext, get_ctx
from app.portfolio import service

router = APIRouter()


class WatchlistAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticker: Any


@router.get("/watchlist")
async def list_watchlist(ctx: AppContext = Depends(get_ctx)) -> list[dict]:
    return service.get_watchlist(ctx)


@router.post("/watchlist", status_code=201)
async def add(body: WatchlistAdd, ctx: AppContext = Depends(get_ctx)) -> dict:
    return await service.add_to_watchlist(ctx, body.ticker)


@router.delete("/watchlist/{ticker}", status_code=204)
async def remove(ticker: str, ctx: AppContext = Depends(get_ctx)) -> Response:
    await service.remove_from_watchlist(ctx, ticker)
    return Response(status_code=204)
