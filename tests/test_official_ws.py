from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from serein_ai.adapters.official import OfficialAdapter
from serein_ai.config import Settings
from serein_ai.models import ChatMessage


class FakeToken:
    async def get(self, force: bool = False) -> str:
        return "fake-token"

    def invalidate(self) -> None:
        pass


@pytest.mark.asyncio
async def test_official_websocket_dispatch_and_send():
    from websockets.asyncio.server import serve

    received: list[ChatMessage] = []
    sent_payloads = []

    async def handler(ws):
        await ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": 30000}}))
        identify = json.loads(await ws.recv())
        assert identify["op"] == 2
        await ws.send(
            json.dumps(
                {
                    "op": 0,
                    "s": 1,
                    "t": "READY",
                    "d": {
                        "session_id": "sess",
                        "user": {"id": "bot-1", "username": "小朵", "bot": True},
                    },
                }
            )
        )
        await ws.send(
            json.dumps(
                {
                    "op": 0,
                    "s": 2,
                    "t": "GROUP_AT_MESSAGE_CREATE",
                    "d": {
                        "id": "m1",
                        "author": {
                            "member_openid": "u1",
                            "username": "小明",
                            "member_role": "admin",
                        },
                        "content": " 你好 ",
                        "group_openid": "g1",
                        "timestamp": "2026-07-21T08:00:00+08:00",
                    },
                }
            )
        )
        async for _ in ws:
            pass

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ws_url = f"ws://127.0.0.1:{port}"

    settings = Settings(qq_adapter="official", qq_app_id="a", qq_app_secret="b")

    async def on_message(message):
        received.append(message)

    adapter = OfficialAdapter(settings, on_message)

    async def gateway(token):
        return ws_url

    async def request(method, path, **kwargs):
        sent_payloads.append((method, path, kwargs))
        return {"id": "sent-1"}

    adapter._get_gateway = gateway  # type: ignore[method-assign]
    adapter._request = request  # type: ignore[method-assign]
    adapter.client = httpx.AsyncClient()
    adapter.token = FakeToken()  # type: ignore[assignment]
    adapter._closed = False
    adapter._ready_event.clear()
    adapter._task = asyncio.create_task(adapter._run_forever())
    try:
        await asyncio.wait_for(adapter._ready_event.wait(), timeout=5)
        for _ in range(100):
            if received:
                break
            await asyncio.sleep(0.02)
        assert received
        assert received[0].content == "你好"
        assert received[0].is_at is True
        assert received[0].role == "admin"

        result = await adapter.send_group("g1", "喵", reply_to="m1")
        assert result.ok
        assert sent_payloads[-1][2]["json"]["msg_id"] == "m1"
        assert sent_payloads[-1][2]["json"]["msg_seq"] == 1
    finally:
        await adapter.close()
        server.close()
        await server.wait_closed()
