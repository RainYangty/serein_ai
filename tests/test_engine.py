from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from serein_ai.adapters.mock import MockAdapter
from serein_ai.engine import ChatEngine
from serein_ai.history import HistoryStore
from serein_ai.llm import LLMService
from serein_ai.llm.mock import MockBackend
from serein_ai.models import ChatMessage, MediaAttachment


async def wait_for(predicate, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


async def build_engine(settings, seed=None, grant=True, full_mode=True):
    store = HistoryStore(settings.database_file, settings.history_limit, settings.history_ttl_days)
    await store.open()
    group = "g1"
    await store.ensure_group(group, "mock")
    if grant:
        await store.set_permission(group, True, "owner", "mock")
    if full_mode:
        await store.mark_full_mode(group, "mock")
    if seed:
        base = time.time() - 600
        for idx, (nick, text) in enumerate(seed):
            await store.add_message(
                group, "mock", f"s{idx}", f"u-{nick}", nick, text, base + idx * 30
            )
    llm = LLMService(MockBackend(latency=0.01))
    await llm.start()
    holder = {}

    async def on_message(message):
        await holder["engine"].handle_message(message)

    adapter = MockAdapter(on_message, echo=False)
    engine = ChatEngine(settings, store, llm, adapter)
    holder["engine"] = engine
    await engine.start()
    return store, llm, adapter, engine


def mention(text: str, mid: str = "q1") -> ChatMessage:
    return ChatMessage(
        platform="mock",
        group_id="g1",
        message_id=mid,
        user_id="u1",
        nickname="团子",
        content=text,
        timestamp=time.time(),
        is_at=True,
    )


@pytest.mark.asyncio
async def test_mention_reuses_history(settings):
    settings.retrieval_enabled = True
    settings.retrieval_min_score = 0.0
    store, llm, adapter, engine = await build_engine(
        settings,
        seed=[
            ("阿岚", "有人知道周末去哪家猫咖比较好吗？"),
            ("团子", "街角那家猫咖不错，猫很多，周末人也不算多"),
            ("阿岚", "下午三点去，猫刚睡醒，比较亲人"),
        ],
    )
    try:
        await engine.handle_message(mention("小朵，周末去哪家猫咖比较好呀？"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert adapter.sent[0]["reply_to"] == "q1"
        assert engine.stats["history_reuse"] == 1
        assert "之前群友" in adapter.sent[0]["text"]
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_pure_chat_stores_history_and_replies_only_on_mention(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        normal = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="p1",
            user_id="u1",
            nickname="团子",
            content="今天去了猫咖，猫很可爱",
            timestamp=time.time(),
        )
        await engine.handle_message(normal)
        assert await store.count_messages("g1") == 1
        assert not adapter.sent

        await engine.handle_message(mention("小朵，我刚才说去哪了？", mid="p2"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert adapter.sent[0]["reply_to"] == "p2"
        assert await store.count_messages("g1") >= 3
        assert llm.backend.calls == 1

        command = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="p3",
            user_id="u1",
            nickname="路人",
            content="/serein 授权",
            timestamp=time.time(),
        )
        await engine.handle_message(command)
        group = await store.get_group("g1")
        assert group.history_enabled is False
        assert await store.count_messages("g1") == 3
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_maintenance_pure_chat_replies_without_model(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        engine.set_maintenance(True, "test")
        await engine.handle_message(mention("在吗", mid="m1"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert adapter.sent[-1]["text"] == "我累了，半小时后再找我吧"
        assert llm.backend.calls == 0
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_silenced_pure_chat_replies_with_canned_line(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        engine.limiter.silence("g1", 30 * 60)
        await engine.handle_message(mention("在吗", mid="s1"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert adapter.sent[-1]["text"] == "我累了，半小时后再找我吧"
        assert llm.backend.calls == 0
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_pure_chat_includes_fetched_web_text(settings):
    settings.pure_chat = True
    settings.web_fetch_enabled = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:

        async def fake_fetch(url: str):
            assert url == "https://example.com/a"
            return "URL: https://example.com/a\n标题: 示例\n正文:\n网页里的正文"

        engine.web_fetcher.fetch = fake_fetch  # type: ignore[method-assign]
        await engine.handle_message(mention("看看 https://example.com/a 说了什么"))
        assert await wait_for(lambda: llm.backend.calls == 1)
        prompt = "\n".join(m["content"] for m in llm.backend.last_messages)
        assert "【网页内容】" in prompt
        assert "网页里的正文" in prompt
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_insult_mutes_member_but_not_admin(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        member = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="i1",
            user_id="u1",
            nickname="团子",
            content="你好笨",
            role="member",
            is_at=True,
            timestamp=time.time(),
        )
        await engine.handle_message(member)
        assert await wait_for(lambda: bool(adapter.mutes))
        assert adapter.mutes[-1]["seconds"] == 60
        assert any(word in adapter.sent[-1]["text"] for word in ("就你聪明", "禁言", "你好聪明"))
        assert llm.backend.calls == 0

        admin = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="i2",
            user_id="u2",
            nickname="群主",
            content="你好笨",
            role="owner",
            is_at=True,
            timestamp=time.time(),
        )
        before = len(adapter.mutes)
        await engine.handle_message(admin)
        assert await wait_for(lambda: len(adapter.sent) >= 2)
        assert len(adapter.mutes) == before
        assert "管理员" in adapter.sent[-1]["text"]
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_start_and_fire_mutes_shooter(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        start = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="r1",
            user_id="u1",
            nickname="团子",
            content="/serein 轮盘赌",
            role="member",
            timestamp=time.time(),
        )
        await engine.handle_message(start)
        assert await wait_for(lambda: bool(adapter.sent))
        assert "左轮手枪" in adapter.sent[0]["text"]
        assert adapter.sent[0]["reply_to"] is None

        engine._rng.random = lambda: 0.99
        engine._roulette["g1"] = {"bullet": 1, "position": 0}
        fire = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="r2",
            user_id="u1",
            nickname="团子",
            content="/serein 开枪",
            role="member",
            timestamp=time.time(),
        )
        await engine.handle_message(fire)
        assert await wait_for(lambda: len(adapter.sent) >= 2)
        assert "舍弃了荣耀" in adapter.sent[-1]["text"]
        assert adapter.mutes == [{"group_id": "g1", "user_id": "u1", "seconds": 60}]
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_new_command_starts_fresh_context(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(
        settings,
        grant=True,
        seed=[("阿岚", "旧对话暗号是蓝莓蛋糕")],
    )
    try:
        old = await store.latest_session("g1", "mock")
        non_at = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="n0",
            user_id="u2",
            nickname="群主",
            content="/new",
            role="owner",
            timestamp=time.time(),
        )
        await engine.handle_message(non_at)
        assert not adapter.sent
        assert (await store.latest_session("g1", "mock")).session_id == old.session_id

        owner = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="n1",
            user_id="u2",
            nickname="群主",
            content="/new",
            role="owner",
            is_at=True,
            timestamp=time.time(),
        )
        await engine.handle_message(owner)
        assert await wait_for(lambda: bool(adapter.sent))
        new = await store.latest_session("g1", "mock")
        assert old is not None and new is not None and new.session_id != old.session_id

        await engine.handle_message(mention("新话题，推荐点吃的", mid="n2"))
        assert await wait_for(lambda: llm.backend.calls == 1)
        prompt = "\n".join(m["content"] for m in llm.backend.last_messages)
        assert "旧对话暗号" not in prompt
        assert "新话题" in prompt
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_odds_follow_one_bullet_in_six_slots(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        # bullet in slot 6: first five shots are safe, with 1/6..1/2 odds.
        engine._roulette["g1"] = {"bullet": 6, "position": 0}
        for idx, expected in enumerate(["1 / 6", "2 / 6", "3 / 6", "4 / 6", "5 / 6"]):
            await engine.handle_message(mention("开枪", mid=f"q{idx}"))
            assert expected in adapter.sent[-1]["text"]
            assert adapter.sent[-1]["reply_to"] is None
            assert not adapter.mutes

        # sixth shot always fires; force the non-jam branch.
        engine._rng.random = lambda: 0.99
        await engine.handle_message(mention("开枪", mid="q6"))
        assert "舍弃了荣耀" in adapter.sent[-1]["text"]
        assert adapter.mutes[-1]["seconds"] == 60
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_sixth_shot_can_jam_then_judge_and_mute(settings):
    settings.pure_chat = True
    settings.roulette_jam_delay_seconds = 0
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        engine._roulette["g1"] = {"bullet": 6, "position": 5}
        engine._rng.random = lambda: 0.0
        await engine.handle_message(mention("开枪", mid="j1"))
        assert adapter.sent[-2]["text"] == "呀？卡壳了？"
        assert adapter.sent[-2]["reply_to"] is None
        assert adapter.sent[-1]["text"].startswith("没人躲得过审判")
        assert adapter.sent[-1]["reply_to"] is None
        assert adapter.mutes[-1]["seconds"] == 60
        assert "舍弃了荣耀" not in adapter.sent[-1]["text"]
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_forgot_bullet_ends_with_miracle(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        engine._roulette["g1"] = {"bullet": 7, "position": 5}
        engine._rng.random = lambda: 0.99
        await engine.handle_message(mention("开枪", mid="m1"))
        assert adapter.sent[-1]["text"] == "难道奇迹真的存在？！（6/6）"
        assert adapter.sent[-1]["reply_to"] is None
        assert not adapter.mutes
        assert "g1" not in engine._roulette
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_start_can_forget_bullet(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        engine._rng.random = lambda: 0.05
        await engine.handle_message(mention("轮盘赌", mid="m2"))
        assert engine._roulette["g1"]["bullet"] == 7
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_special_plot_can_trigger_on_early_bullet(settings):
    settings.pure_chat = True
    settings.roulette_jam_delay_seconds = 0
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        # Bullet fixed in slot 2; shot 1 is safe, shot 2 fires and jams.
        engine._roulette["g1"] = {"bullet": 2, "position": 0}
        engine._rng.random = lambda: 0.0
        await engine.handle_message(mention("开枪", mid="e1"))
        assert "1 / 6" in adapter.sent[-1]["text"]
        await engine.handle_message(mention("开枪", mid="e2"))
        assert adapter.sent[-2]["text"] == "呀？卡壳了？"
        assert adapter.sent[-2]["reply_to"] is None
        assert adapter.sent[-1]["text"].startswith("没人躲得过审判")
        assert adapter.sent[-1]["reply_to"] is None
        assert adapter.mutes[-1]["seconds"] == 60
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_roulette_can_be_triggered_by_at_message(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        await engine.handle_message(mention("来玩轮盘赌吧", mid="a1"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert "左轮手枪" in adapter.sent[0]["text"]

        engine._rng.random = lambda: 0.99
        engine._roulette["g1"] = {"bullet": 1, "position": 0}
        await engine.handle_message(mention("开枪！", mid="a2"))
        assert await wait_for(lambda: len(adapter.sent) >= 2)
        assert "舍弃了荣耀" in adapter.sent[-1]["text"]
        assert adapter.mutes[-1]["seconds"] == 60
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_pure_chat_downloads_incoming_image(settings, tmp_path):
    settings.pure_chat = True
    settings.data_dir = str(tmp_path / "data")
    image = tmp_path / "incoming.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        message = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="img1",
            user_id="u1",
            nickname="团子",
            content="[图片]",
            timestamp=time.time(),
            media=[MediaAttachment(url=f"file://{image}", content_type="image/png")],
        )
        await engine.handle_message(message)

        async def has_media():
            return await store.random_media_candidate("g1", min_age_seconds=0) is not None

        for _ in range(100):
            if await has_media():
                break
            await asyncio.sleep(0.02)
        record = await store.random_media_candidate("g1", min_age_seconds=0)
        assert record is not None
        assert Path(record.path).exists()
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_random_replay_can_send_image(settings, tmp_path):
    settings.pure_chat = True
    settings.replay_enabled = True
    settings.replay_min_minutes = 1
    settings.replay_max_minutes = 1
    settings.replay_min_history = 0
    settings.replay_min_age_minutes = 0
    settings.replay_quiet_start = "00:00"
    settings.replay_quiet_end = "00:00"
    image = tmp_path / "sticker.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    store, llm, adapter, engine = await build_engine(
        settings, grant=True, seed=[("阿岚", "这是一条陪跑文本")]
    )
    try:
        await store.add_media(
            "g1", "mock", "img1", "u2", "派尔方", str(image), timestamp=time.time() - 10
        )
        await store.update_group(
            "g1",
            active_enabled=1,
            next_random_at=0,
            full_mode_seen=1,
            last_message_at=time.time(),
        )
        engine._rng.random = lambda: 0.0
        await engine._replay_tick()
        assert adapter.images
        assert adapter.images[-1]["path"] == str(image)
        assert engine.stats["media_replays"] == 1
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_random_replay_is_verbatim_and_does_not_call_model(settings):
    settings.pure_chat = True
    settings.replay_enabled = True
    settings.replay_min_minutes = 1
    settings.replay_max_minutes = 1
    settings.replay_min_history = 1
    settings.replay_min_age_minutes = 0
    settings.replay_quiet_start = "00:00"
    settings.replay_quiet_end = "00:00"
    store, llm, adapter, engine = await build_engine(
        settings,
        grant=True,
        seed=[("阿岚", "今天猫咖那只布偶特别黏人")],
    )
    try:
        await store.update_group("g1", active_enabled=1, next_random_at=0, full_mode_seen=1)
        await engine._replay_tick()
        assert adapter.sent
        assert adapter.sent[-1]["text"] == "今天猫咖那只布偶特别黏人"
        assert adapter.sent[-1]["active"] is True
        assert engine.stats["replays"] == 1
        assert llm.backend.calls == 0
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_pure_chat_admin_status_command(settings):
    settings.pure_chat = True
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        owner = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="c1",
            user_id="u2",
            nickname="群主",
            content="/serein 状态",
            role="owner",
            timestamp=time.time(),
        )
        await engine.handle_message(owner)
        assert await wait_for(lambda: bool(adapter.sent))
        assert "纯聊天" in adapter.sent[0]["text"]
        assert await store.count_messages("g1") == 0
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_greeting_skips_retrieval_judge(settings):
    settings.retrieval_min_score = 0.0
    store, llm, adapter, engine = await build_engine(
        settings,
        seed=[("阿岚", "你好呀"), ("团子", "你好")],
    )
    try:
        await engine.handle_message(mention("小朵 你好呀"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert engine.stats["history_reuse"] == 0
        assert llm.backend.calls == 1
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_mention_direct_generation_by_default(settings):
    store, llm, adapter, engine = await build_engine(
        settings,
        seed=[("阿岚", "街角那家猫咖不错"), ("团子", "下午三点去猫刚睡醒")],
    )
    try:
        await engine.handle_message(mention("小朵，周末去哪家猫咖比较好呀？"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert engine.stats["history_reuse"] == 0
        assert llm.backend.calls == 1
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_mention_without_history_writes_fresh(settings):
    store, llm, adapter, engine = await build_engine(
        settings,
        seed=[("阿岚", "今天天气不错"), ("团子", "晚饭吃什么")],
    )
    try:
        await engine.handle_message(mention("小朵，帮我写个快速排序"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert engine.stats["history_reuse"] == 0
        assert adapter.sent[0]["reply_to"] == "q1"
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_mention_without_permission_replies_but_stores_nothing(settings):
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        await engine.handle_message(mention("小朵在吗？"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert await store.count_messages("g1") == 0
        assert engine.stats["mentions"] == 1
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_admin_authorization_and_purge(settings):
    store, llm, adapter, engine = await build_engine(settings, grant=False, full_mode=False)
    try:
        member = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="c1",
            user_id="u1",
            nickname="路人",
            content="/serein 授权",
            role="member",
        )
        await engine.handle_message(member)
        assert await wait_for(lambda: bool(adapter.sent))
        group = await store.get_group("g1")
        assert group.history_enabled is False

        owner = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="c2",
            user_id="u2",
            nickname="群主",
            content="/serein 授权",
            role="owner",
        )
        await engine.handle_message(owner)
        assert await wait_for(lambda: len(adapter.sent) >= 2)
        group = await store.get_group("g1")
        assert group.history_enabled is True

        await store.add_message("g1", "mock", "x1", "u1", "路人", "要删掉", time.time())
        purge = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="c3",
            user_id="u2",
            nickname="群主",
            content="/serein 清除",
            role="owner",
        )
        await engine.handle_message(purge)
        assert await store.count_messages("g1") == 0
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_topic_trigger(settings):
    settings.topic_enabled = True
    settings.topic_min_gap_messages = 0
    settings.topic_cooldown_seconds = 0
    settings.topic_min_score = 0.1
    settings.interest_keywords = ["猫咖"]
    settings.qq_require_full_mode = False
    store, llm, adapter, engine = await build_engine(
        settings, seed=[("阿岚", "今天路过一家新开的猫咖")]
    )
    try:
        msg = ChatMessage(
            platform="mock",
            group_id="g1",
            message_id="t1",
            user_id="u3",
            nickname="小满",
            content="有人去过那家猫咖吗？",
            timestamp=time.time(),
        )
        await engine.handle_message(msg)
        assert await wait_for(lambda: bool(adapter.sent))
        assert adapter.sent[0]["reply_to"] == "t1"
        assert engine.stats["topics"] == 1
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_pause_drops_messages_until_resume(settings):
    store, llm, adapter, engine = await build_engine(settings, seed=[("阿岚", "今天天气不错")])
    try:
        assert await engine.pause() is True
        await engine.handle_message(mention("小朵在吗？", mid="paused"))
        await asyncio.sleep(0.1)
        assert not adapter.sent
        engine.resume()
        await engine.handle_message(mention("小朵在吗？", mid="resumed"))
        assert await wait_for(lambda: bool(adapter.sent))
        assert adapter.sent[0]["reply_to"] == "resumed"
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_random_interjection_quotes_old_message(settings):
    settings.random_enabled = False  # no background loop in this test
    settings.random_use_model = False
    settings.random_min_history = 1
    settings.random_min_age_minutes = 0
    settings.random_quiet_start = "00:00"
    settings.random_quiet_end = "00:00"
    store, llm, adapter, engine = await build_engine(
        settings,
        seed=[("阿岚", "今天去猫咖看到了三只猫"), ("团子", "在吗")],
    )
    try:
        await store.update_group("g1", next_random_at=0)
        await store.add_message("g1", "mock", "recent", "u9", "小满", "刚刚好饿", time.time())
        await engine._random_tick()
        assert adapter.sent and adapter.sent[0]["active"] is True
        assert adapter.sent[0]["text"]
        assert engine.stats["random"] == 1
    finally:
        await engine.stop()
        await llm.close()
        await store.close()
