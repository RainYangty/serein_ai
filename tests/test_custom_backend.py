from __future__ import annotations

import json

import httpx
import pytest

from serein_ai.llm.base import GenerationOptions
from serein_ai.llm.custom_backend import CustomHTTPBackend


@pytest.mark.asyncio
async def test_custom_backend_request_and_response_path():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"data": {"answer": "喵，你好呀。"}},
        )

    backend = CustomHTTPBackend(
        url="http://model.local/chat",
        model="my-cat-model",
        api_key="secret",
        response_path="data.answer",
        extra_body='{"user_id": "u1"}',
    )
    backend._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await backend.generate(
        [{"role": "user", "content": "你好"}],
        GenerationOptions(max_tokens=32, temperature=0.5),
    )
    assert result.text == "喵，你好呀。"
    assert captured["auth"] == "Bearer secret"
    assert captured["body"]["model"] == "my-cat-model"
    assert captured["body"]["user_id"] == "u1"
    assert captured["body"]["messages"][0]["content"] == "你好"
    await backend.close()


@pytest.mark.asyncio
async def test_custom_backend_plain_text():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="纯文本回复")

    backend = CustomHTTPBackend(url="http://model.local/chat", model="m")
    backend._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await backend.generate([{"role": "user", "content": "hi"}], GenerationOptions())
    assert result.text == "纯文本回复"
    await backend.close()
