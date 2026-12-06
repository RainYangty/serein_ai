"""Local console adapter for demos and integration tests."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ..models import ChatMessage, SendResult
from .base import BotAdapter


class MockAdapter(BotAdapter):
    name = "mock"
    supports_history_fetch = True
    supports_active_messages = True

    def __init__(self, on_message, echo: bool = True) -> None:
        super().__init__(on_message)
        self.echo = echo
        self.sent: list[dict[str, Any]] = []
        self.mutes: list[dict[str, Any]] = []
        self.images: list[dict[str, Any]] = []
        self._inbox: asyncio.Queue[ChatMessage] = asyncio.Queue()

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def send_group(
        self,
        group_id: str,
        text: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        record = {
            "group_id": group_id,
            "text": text,
            "reply_to": reply_to,
            "active": active,
            "ts": time.time(),
        }
        self.sent.append(record)
        if self.echo:
            tag = "主动" if active else "回复"
            print(f"\n🐾 小朵[{tag}] {text}\n")
        return SendResult(True, active=active, message_id=f"mock-bot-{len(self.sent)}")

    async def send_markdown(
        self,
        group_id: str,
        content: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        record = {
            "group_id": group_id,
            "text": content,
            "reply_to": reply_to,
            "active": active,
            "ts": time.time(),
            "markdown": True,
        }
        self.sent.append(record)
        return SendResult(True, active=active, message_id=f"mock-md-{len(self.sent)}")

    async def send_image(
        self,
        group_id: str,
        path: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        self.images.append(
            {"group_id": group_id, "path": path, "reply_to": reply_to, "active": active}
        )
        return SendResult(True, active=active, message_id=f"mock-img-{len(self.images)}")

    async def mute_member(self, group_id: str, user_id: str, seconds: int) -> SendResult:
        self.mutes.append({"group_id": group_id, "user_id": user_id, "seconds": seconds})
        return SendResult(True)

    async def fetch_history(self, group_id: str, count: int = 100) -> list[ChatMessage]:
        return []

    async def inject(self, message: ChatMessage) -> None:
        await self.on_message(message)
