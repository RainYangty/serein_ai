from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from serein_ai.adapters.api import ApiAdapter
from serein_ai.api_server import create_api_app
from serein_ai.config import Settings
from serein_ai.engine import ChatEngine
from serein_ai.history import HistoryStore
from serein_ai.llm import LLMService
from serein_ai.llm.base import GenerationOptions, GenerationResult
from serein_ai.llm.mock import MockBackend
from serein_ai.models import ChatMessage


async def build_api(tmp_path: Path, token: str = ""):
    settings = Settings(
        qq_adapter="api",
        llm_backend="mock",
        database_path=str(tmp_path / "api.db"),
        enable_status_server=False,
        maintenance_enabled=False,
        random_enabled=True,
        qq_require_full_mode=True,
        pure_chat=False,
        retrieval_enabled=True,
        api_token=token,
        api_reply_timeout_seconds=5,
    )
    store = HistoryStore(settings.database_file, 100, 7)
    await store.open()
    group = "g-api"
    await store.ensure_group(group, "api")
    await store.set_permission(group, True, "owner", "api")
    await store.mark_full_mode(group, "api")
    await store.add_message(
        group, "api", "seed-1", "u-a", "阿岚", "街角那家猫咖不错，猫很多", time.time() - 60
    )
    llm = LLMService(MockBackend(latency=0.01))
    await llm.start()
    holder = {}

    async def on_message(message):
        return await holder["engine"].handle_message(message)

    adapter = ApiAdapter(on_message)
    engine = ChatEngine(settings, store, llm, adapter)
    holder["engine"] = engine
    await engine.start()
    return settings, store, llm, adapter, engine


@pytest.mark.asyncio
async def test_api_messages_mention_and_history(tmp_path):
    settings, store, llm, adapter, engine = await build_api(tmp_path, token="secret")
    try:
        app = create_api_app(engine, store, adapter, settings)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/healthz")).status_code == 200
            unauthorized = await client.post(
                "/api/v1/messages",
                json={"group_id": "g-api", "user_id": "u1", "content": "hi", "is_at": True},
            )
            assert unauthorized.status_code == 401

            response = await client.post(
                "/api/v1/messages",
                headers={"Authorization": "Bearer secret"},
                json={
                    "group_id": "g-api",
                    "user_id": "u1",
                    "nickname": "团子",
                    "content": "@小朵 周末去哪家猫咖比较好呀？",
                    "is_at": True,
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert data["reply"]
            assert data["trigger"] == "mention"
            assert data["used_history"] is True
            assert data["session_id"]

            sessions = await client.get(
                "/api/v1/groups/g-api/sessions",
                headers={"Authorization": "Bearer secret"},
            )
            assert sessions.status_code == 200
            assert sessions.json()["sessions"]
            session_id = sessions.json()["sessions"][0]["session_id"]
            detail = await client.get(
                f"/api/v1/sessions/{session_id}",
                headers={"Authorization": "Bearer secret"},
            )
            assert detail.status_code == 200
            assert detail.json()["session"]["message_count"] >= 1

            status = await client.get(
                "/api/v1/groups/g-api", headers={"Authorization": "Bearer secret"}
            )
            assert status.status_code == 200
            assert status.json()["message_count"] >= 1

            model = await client.post(
                "/api/v1/model/chat",
                headers={"Authorization": "Bearer secret"},
                json={"messages": [{"role": "user", "content": "在吗"}]},
            )
            assert model.status_code == 200
            assert model.json()["text"]

            models = await client.get("/v1/models", headers={"Authorization": "Bearer secret"})
            assert models.status_code == 200
            assert any(item["id"] == "serein-qwen" for item in models.json()["data"])

            completion = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer secret"},
                json={
                    "model": "serein-qwen",
                    "messages": [{"role": "user", "content": "你好"}],
                    "max_tokens": 32,
                },
            )
            assert completion.status_code == 200
            assert completion.json()["choices"][0]["message"]["content"]

            streamed = await client.post(
                "/api/v1/chat/completions",
                headers={"Authorization": "Bearer secret"},
                json={
                    "model": "serein-qwen",
                    "messages": [{"role": "user", "content": "你好"}],
                    "stream": True,
                },
            )
            assert streamed.status_code == 200
            assert "data: [DONE]" in streamed.text
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_api_authorize_endpoint(tmp_path):
    settings, store, llm, adapter, engine = await build_api(tmp_path)
    try:
        app = create_api_app(engine, store, adapter, settings)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/groups/new-group/authorize",
                json={"actor_id": "admin", "role": "owner", "enabled": True},
            )
            assert response.status_code == 200
            assert response.json()["history_enabled"] is True
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


class SilentMockBackend(MockBackend):
    async def generate(self, messages, options: GenerationOptions):
        return GenerationResult(text="（不说话）", latency_ms=1)


@pytest.mark.asyncio
async def test_api_topic_stays_silent_without_timeout(tmp_path):
    settings, store, llm, adapter, engine = await build_api(tmp_path)
    try:
        engine.llm.backend = SilentMockBackend()
        settings.topic_min_gap_messages = 0
        settings.topic_cooldown_seconds = 0
        settings.topic_min_score = 0.0
        settings.interest_keywords = ["猫咖"]
        started = time.time()
        result = await adapter.submit(
            ChatMessage(
                platform="api",
                group_id="g-api",
                message_id="topic-1",
                user_id="u1",
                nickname="团子",
                content="有人去过那家猫咖吗",
                timestamp=time.time(),
            ),
            timeout=5,
        )
        assert result.text is None
        assert time.time() - started < 2
    finally:
        await engine.stop()
        await llm.close()
        await store.close()


@pytest.mark.asyncio
async def test_api_adapter_submit_no_reply(tmp_path):
    settings, store, llm, adapter, engine = await build_api(tmp_path)
    try:
        result = await adapter.submit(
            ChatMessage(
                platform="api",
                group_id="g-api",
                message_id="n1",
                user_id="u1",
                nickname="团子",
                content="今天天气不错",
                timestamp=time.time(),
            ),
            timeout=1,
        )
        assert result.text is None
        assert result.trigger == "none"
    finally:
        await engine.stop()
        await llm.close()
        await store.close()
