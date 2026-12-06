"""Shared application context, stored on ``app.state.ctx``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Request

if TYPE_CHECKING:
    from app.config import Settings
    from app.coordinator import TrackingCoordinator
    from app.db import Database
    from app.market import MarketDataSource, PriceCache, SymbolLookup


@dataclass
class AppContext:
    settings: Settings
    db_path: Path
    db: Database
    cache: PriceCache
    source: MarketDataSource
    lookup: SymbolLookup
    coordinator: TrackingCoordinator
    chat: Any | None = None


def get_ctx(request: Request) -> AppContext:
    """FastAPI dependency returning the shared AppContext."""
    return request.app.state.ctx
