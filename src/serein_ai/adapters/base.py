"""Adapter interface shared by QQ Official, OneBot and the local simulator."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from ..models import ChatMessage, SendResult

MessageHandler = Callable[[ChatMessage], Awaitable[None]]
EventNotice = Callable[[str, str, dict], Awaitable[None]]


class AdapterError(RuntimeError):
    pass


class BotAdapter(ABC):
    name = "base"
    supports_history_fetch = False
    supports_active_messages = False

    def __init__(self, on_message: MessageHandler) -> None:
        self.on_message = on_message

    @abstractmethod
    async def start(self) -> None:
        """Connect to the platform and start dispatching messages."""

    @abstractmethod
    async def close(self) -> None:
        """Disconnect and release resources."""

    @abstractmethod
    async def send_group(
        self,
        group_id: str,
        text: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        """Send a text message to a group.

        ``reply_to`` uses a platform message id for a passive reply.  ``active``
        requests a proactive message (random interjection); adapters that do not
        support it should return a failed SendResult with a clear error.
        """

    async def send_markdown(
        self,
        group_id: str,
        content: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        """Send markdown (used for real @ mentions in QQ groups)."""
        return await self.send_group(group_id, content, reply_to=reply_to, active=active)

    async def send_image(
        self,
        group_id: str,
        path: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        """Send a local image/sticker.  Optional capability."""
        return SendResult(False, active=active, error="adapter does not support images")

    async def fetch_history(self, group_id: str, count: int = 100) -> list[ChatMessage]:
        return []

    async def mute_member(self, group_id: str, user_id: str, seconds: int) -> SendResult:
        """Mute a member for ``seconds`` (0 unmutes).  Optional capability."""
        return SendResult(False, error="adapter does not support mute")

    async def set_active_enabled(self, group_id: str, enabled: bool) -> None:
        return None

    def reply_finished(self) -> None:
        """Notification that an async reply task has finished (API mode)."""
        return None

    def stats(self) -> dict[str, object]:
        return {"adapter": self.name}
