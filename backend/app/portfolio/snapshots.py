"""Periodic 30-second portfolio snapshot task (PLAN.md §8 Snapshots)."""

from __future__ import annotations

import asyncio
import logging

from app.context import AppContext

from .service import record_periodic_snapshot

logger = logging.getLogger(__name__)

SNAPSHOT_INTERVAL = 30.0


async def snapshot_loop(ctx: AppContext, interval: float = SNAPSHOT_INTERVAL) -> None:
    """Record a snapshot immediately, then every ``interval`` seconds."""
    while True:
        try:
            await record_periodic_snapshot(ctx)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Periodic snapshot failed")
        await asyncio.sleep(interval)
