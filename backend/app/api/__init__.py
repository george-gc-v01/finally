"""The isolated ``/api`` application boundary (PLAN.md §8 Errors).

A separate FastAPI sub-application mounted at ``/api`` before the static files,
so unknown API paths get a JSON ``404 not_found`` and wrong methods on known
routes get ``405 method_not_allowed`` with an ``Allow`` header (no catch-all
route masks method mismatches).
"""

from __future__ import annotations

import importlib
import logging

from fastapi import FastAPI

from app.errors import install_error_handlers

logger = logging.getLogger(__name__)


def create_api_app() -> FastAPI:
    api = FastAPI(title="FinAlly API", docs_url=None, redoc_url=None, openapi_url=None)
    install_error_handlers(api)
    from . import health, portfolio, stream, watchlist

    for module in (health, portfolio, watchlist, stream):
        api.include_router(module.router)
    try:
        chat = importlib.import_module("app.api.chat")
        api.include_router(chat.router)
    except Exception:  # chat is owned by llm-engineer; the API works without it
        logger.exception("Chat route unavailable")
    return api
