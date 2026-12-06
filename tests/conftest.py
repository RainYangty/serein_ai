from __future__ import annotations

import pytest

from serein_ai.config import Settings
from serein_ai.history import HistoryStore


@pytest.fixture
async def store(tmp_path):
    db = tmp_path / "test.db"
    item = HistoryStore(db, limit=100, ttl_days=7)
    await item.open()
    yield item
    await item.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(
        qq_adapter="mock",
        llm_backend="mock",
        database_path=str(tmp_path / "test.db"),
        enable_status_server=False,
        random_enabled=False,
        qq_require_full_mode=False,
        pure_chat=False,
        admin_prefix="/serein",
    )
