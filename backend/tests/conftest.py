"""Pytest configuration shared by all backend tests.

Tests never touch the network: the simulator uses static seeds, the LLM is
mocked and the simulator is the provider unless a test builds another one.
Every variable is set explicitly (possibly empty) so that ``load_dotenv`` in
``app.main`` (override=False) can never inject values from the project .env.
"""

import os
import tempfile

os.environ["SIMULATOR_LIVE_SEEDS"] = "false"
os.environ["LLM_MOCK"] = "true"
os.environ["MARKET_DATA_PROVIDER"] = "simulator"
os.environ["MASSIVE_API_KEY"] = ""
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["STATIC_DIR"] = os.path.join(tempfile.mkdtemp(prefix="finally-static-"), "none")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="finally-test-"), "finally.db")

import socket  # noqa: E402

import pytest  # noqa: E402

_real_connect = socket.socket.connect


def _guarded_connect(self, address, *args, **kwargs):
    host = address[0] if isinstance(address, tuple) else address
    if self.family == socket.AF_UNIX or host in ("127.0.0.1", "::1", "localhost"):
        return _real_connect(self, address, *args, **kwargs)
    raise RuntimeError(f"Tests must not touch the network (attempted {address!r})")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
