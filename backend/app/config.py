"""Application settings parsed from the environment (PLAN.md §5)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_ROOT.parent


def env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    market_data_provider: str
    simulator_live_seeds: bool
    massive_api_key: str
    llm_mock: bool
    openrouter_api_key: str
    db_path: Path
    static_dir: Path


def load_settings() -> Settings:
    from app.db import resolve_db_path

    static = os.environ.get("STATIC_DIR", "").strip()
    return Settings(
        market_data_provider=os.environ.get("MARKET_DATA_PROVIDER", "").strip().lower()
        or "simulator",
        simulator_live_seeds=env_bool("SIMULATOR_LIVE_SEEDS", True),
        massive_api_key=os.environ.get("MASSIVE_API_KEY", "").strip(),
        llm_mock=env_bool("LLM_MOCK", False),
        openrouter_api_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
        db_path=resolve_db_path(os.environ.get("DB_PATH", "").strip() or None),
        static_dir=Path(static) if static else BACKEND_ROOT / "static",
    )
