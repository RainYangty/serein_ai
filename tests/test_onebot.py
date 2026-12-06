from __future__ import annotations

import json

import httpx
import pytest

from serein_ai.adapters.onebot import OneBotAdapter
from serein_ai.config import Settings


def make_adapter() -> OneBotAdapter:
    settings = Settings(qq_adapter="onebot")
    adapter = OneBotAdapter(settings, lambda m: None)
    adapter.self_id = "100"
    return adapter


def test_normalize_segments():
    a = make_adapter()
    msg = a._normalize(
        {
            "post_type": "message",
            "message_type": "group",
            "self_id": 100,
            "group_id": 123,
            "message_id": 456,
            "user_id": 200,
            "time": 1700000000,
            "sender": {"nickname": "小明", "role": "admin"},
            "message": [
                {"type": "reply", "data": {"id": "99"}},
                {"type": "at", "data": {"qq": "100"}},
                {"type": "text", "data": {"text": " 在吗"}},
                {"type": "image", "data": {"file": "x.jpg"}},
            ],
        }
    )
    assert msg is not None
    assert msg.is_at is True
    assert msg.reply_to == "99"
    assert msg.role == "admin"
    assert "[图片]" in msg.content


def test_ignore_self_message():
    a = make_adapter()
    assert (
        a._normalize(
            {
                "post_type": "message",
                "message_type": "group",
                "self_id": 100,
                "group_id": 123,
                "message_id": 456,
                "user_id": 100,
                "message": [{"type": "text", "data": {"text": "hi"}}],
            }
        )
        is None
    )


@pytest.mark.asyncio
async def test_fetch_history_with_mock_transport():
    a = make_adapter()
    calls = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["path"] = request.url.path
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "retcode": 0,
                "data": {
                    "messages": [
                        {
                            "post_type": "message",
                            "message_type": "group",
                            "self_id": 100,
                            "group_id": 123,
                            "message_id": 1,
                            "user_id": 200,
                            "time": 1700000000,
                            "sender": {"nickname": "小明", "role": "member"},
                            "message": [{"type": "text", "data": {"text": "历史消息"}}],
                        }
                    ]
                },
            },
        )

    a.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x")
    history = await a.fetch_history("123", 100)
    assert calls["path"] == "/get_group_msg_history"
    assert history and history[0].content == "历史消息"
    await a.client.aclose()


@pytest.mark.asyncio
async def test_send_group_active_and_reply():
    a = make_adapter()
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "ok", "retcode": 0, "data": {"message_id": 9}})

    a.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x")
    result = await a.send_group("123", "喵", reply_to="456")
    assert result.ok and result.active is False
    assert payloads[-1]["message"][0]["type"] == "reply"
    result = await a.send_group("123", "喵", active=True)
    assert result.ok and result.active is True
    assert payloads[-1]["message"][0]["type"] == "text"
    await a.client.aclose()
