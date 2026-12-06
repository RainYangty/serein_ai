from __future__ import annotations

import sqlite3

import pytest

from serein_ai.history import HistoryStore


@pytest.mark.asyncio
async def test_migrates_old_messages_table(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE groups (
            group_id TEXT PRIMARY KEY, platform TEXT NOT NULL,
            history_enabled INTEGER NOT NULL DEFAULT 0,
            topic_enabled INTEGER NOT NULL DEFAULT 1,
            random_enabled INTEGER NOT NULL DEFAULT 1,
            active_enabled INTEGER NOT NULL DEFAULT 1,
            granted_by TEXT, granted_at REAL, full_mode_seen INTEGER NOT NULL DEFAULT 0,
            last_bot_at REAL, last_message_at REAL, next_random_at REAL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
            platform TEXT NOT NULL, message_id TEXT NOT NULL, user_id TEXT NOT NULL,
            nickname TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL,
            is_bot INTEGER NOT NULL DEFAULT 0, role TEXT NOT NULL DEFAULT 'member',
            quoted_at REAL, UNIQUE(group_id, message_id)
        );
        """
    )
    conn.close()
    store = HistoryStore(db, 100, 7)
    await store.open()
    try:
        await store.ensure_group("g", "api")
        await store.set_permission("g", True, "owner", "api")
        await store.add_message("g", "api", "m1", "u1", "小明", "迁移后的消息", 1.0)
        session = await store.latest_session("g", "api")
        assert session is not None
        assert session.message_count == 1
    finally:
        await store.close()
