from __future__ import annotations

import time

import pytest


@pytest.mark.asyncio
async def test_session_created_and_updated(store):
    await store.ensure_group("g", "api")
    await store.set_permission("g", True, "owner", "api")
    now = time.time()
    await store.add_message("g", "api", "m1", "u1", "小明", "第一条消息", now)
    await store.add_message("g", "api", "m2", "u2", "小红", "第二条消息", now + 5)
    session = await store.latest_session("g", "api")
    assert session is not None
    assert session.message_count == 2
    assert session.user_count == 2
    assert session.title == "第一条消息"
    messages = await store.session_messages(session.session_id)
    assert len(messages) == 2


@pytest.mark.asyncio
async def test_idle_creates_new_session(store):
    await store.ensure_group("g", "api")
    await store.set_permission("g", True, "owner", "api")
    t0 = time.time() - 3600
    await store.add_message("g", "api", "m1", "u1", "小明", "旧会话", t0)
    first = await store.latest_session("g", "api")
    assert first is not None
    await store.add_message("g", "api", "m2", "u1", "小明", "新会话", t0 + 31 * 60)
    latest = await store.latest_session("g", "api")
    assert latest is not None
    assert latest.session_id != first.session_id
    sessions = await store.list_sessions("g")
    assert len(sessions) == 2
