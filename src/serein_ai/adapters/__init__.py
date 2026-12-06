"""QQ / OneBot adapter factory."""

from __future__ import annotations

from ..config import Settings
from .api import ApiAdapter
from .base import AdapterError, BotAdapter, EventNotice, MessageHandler
from .mock import MockAdapter
from .official import OfficialAdapter
from .onebot import OneBotAdapter


def create_adapter(
    settings: Settings,
    on_message: MessageHandler,
    on_event: EventNotice | None = None,
) -> BotAdapter:
    if settings.qq_adapter == "official":
        return OfficialAdapter(settings, on_message, on_event)
    if settings.qq_adapter == "onebot":
        return OneBotAdapter(settings, on_message)
    if settings.qq_adapter == "api":
        return ApiAdapter(on_message)
    return MockAdapter(on_message)


__all__ = [
    "AdapterError",
    "ApiAdapter",
    "BotAdapter",
    "EventNotice",
    "MessageHandler",
    "MockAdapter",
    "OfficialAdapter",
    "OneBotAdapter",
    "create_adapter",
]
