from __future__ import annotations

import time

import pytest


@pytest.mark.asyncio
async def test_nothing_is_stored_before_permission(store):
    await store.ensure_group("g", "mock")
    saved = await store.add_message("g", "mock", "m1", "u1", "小明", "悄悄话", time.time())
    assert saved is False
    assert await store.count_messages("g") == 0


@pytest.mark.asyncio
async def test_permission_rolling_100_and_ttl(store):
    await store.ensure_group("g", "mock")
    await store.set_permission("g", True, "owner")
    now = time.time()
    for i in range(120):
        await store.add_message("g", "mock", f"m{i}", "u1", "小明", f"消息{i}", now + i)
    messages = await store.recent_messages("g", 200)
    assert len(messages) == 100
    assert messages[0].content == "消息20"
    assert messages[-1].content == "消息119"
    group = await store.get_group("g")
    assert group.history_enabled is True
    assert group.message_count == 100


@pytest.mark.asyncio
async def test_purge_and_revoke(store):
    await store.ensure_group("g", "mock")
    await store.set_permission("g", True, "owner")
    await store.add_message("g", "mock", "m1", "u1", "小明", "你好", time.time())
    count = await store.purge_group("g", "owner")
    assert count == 1
    assert await store.count_messages("g") == 0
    await store.set_permission("g", False, "owner")
    group = await store.get_group("g")
    assert group.history_enabled is False


@pytest.mark.asyncio
async def test_random_candidate_filters_sensitive_and_commands(store):
    await store.ensure_group("g", "mock")
    await store.set_permission("g", True, "owner")
    now = time.time()
    old = now - 3600
    await store.add_message("g", "mock", "safe", "u1", "小明", "今天去猫咖看到了三只猫", old)
    await store.add_message("g", "mock", "cmd", "u1", "小明", "/serein 授权", old + 1)
    await store.add_message("g", "mock", "url", "u1", "小明", "看这个 https://example.com", old + 2)
    await store.add_message("g", "mock", "phone", "u1", "小明", "我电话 13800138000", old + 3)
    candidate = await store.random_candidate("g", min_age_seconds=0, cooldown_seconds=0)
    assert candidate is not None
    assert candidate.message_id == "safe"
    await store.mark_quoted("g", "safe")
    again = await store.random_candidate("g", min_age_seconds=0, cooldown_seconds=3600)
    assert again is None


@pytest.mark.asyncio
async def test_full_mode_flag(store):
    await store.ensure_group("g", "official")
    await store.mark_full_mode("g", "official")
    group = await store.get_group("g")
    assert group.full_mode_seen is True
