import pytest

from app.db import Database, init_db


@pytest.fixture
def db(tmp_path) -> Database:
    return init_db(tmp_path / "finally.db")
