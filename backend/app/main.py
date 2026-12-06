"""FinAlly FastAPI application.

Run from ``backend/``: ``uvicorn app.main:app --host 0.0.0.0 --port 8000``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import REPO_ROOT, load_settings

# Local dev: load <repo>/.env once (resolved from the code location); shell vars win.
load_dotenv(REPO_ROOT / ".env", override=False)

from app.api import create_api_app  # noqa: E402
from app.context import AppContext  # noqa: E402
from app.coordinator import TrackingCoordinator  # noqa: E402
from app.db import init_db  # noqa: E402
from app.market import PriceCache, create_market_provider  # noqa: E402
from app.portfolio.snapshots import snapshot_loop  # noqa: E402

logger = logging.getLogger("app")


def _configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("app").setLevel(logging.INFO)


def _create_chat_service(ctx: AppContext):
    try:
        from app.llm import create_chat_service
    except Exception:
        logger.exception("Chat service unavailable")
        return None
    return create_chat_service(ctx)


def create_app() -> FastAPI:
    api = create_api_app()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        _configure_logging()
        settings = load_settings()
        db = init_db(settings.db_path)  # raises IncompatibleSchemaError -> startup stops
        cache = PriceCache()
        provider = create_market_provider(cache)  # raises MarketConfigError on bad config
        coordinator = TrackingCoordinator(db, cache, provider.source)
        ctx = AppContext(
            settings=settings,
            db_path=db.path,
            db=db,
            cache=cache,
            source=provider.source,
            lookup=provider.lookup,
            coordinator=coordinator,
        )
        app.state.ctx = ctx
        api.state.ctx = ctx
        await coordinator.startup()
        ctx.chat = _create_chat_service(ctx)
        snapshot_task = asyncio.create_task(snapshot_loop(ctx), name="portfolio-snapshots")
        logger.info("Market data provider: %s", cache.provider_name)
        logger.info("FinAlly running at http://localhost:8000")
        try:
            yield
        finally:
            snapshot_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await snapshot_task
            aclose = getattr(ctx.chat, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()
            await provider.source.stop()

    app = FastAPI(title="FinAlly", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.mount("/api", api)
    static_dir = load_settings().static_dir
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


app = create_app()
