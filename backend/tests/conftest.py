"""Pytest configuration. Tests never touch the network (PLAN §12)."""

import os

# Set before any app import: no live seeds, deterministic mock LLM, simulator provider.
os.environ["SIMULATOR_LIVE_SEEDS"] = "false"
os.environ["LLM_MOCK"] = "true"
os.environ["MARKET_DATA_PROVIDER"] = "simulator"
