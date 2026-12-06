"""Small data objects shared by adapters, storage and the chat engine."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Trigger(str, Enum):
    MENTION = "mention"
    TOPIC = "topic"
    RANDOM = "random"
    ADMIN = "admin"
    NONE = "none"


@dataclass(slots=True)
class MediaAttachment:
    url: str
    content_type: str = ""
    filename: str = ""
    kind: str = "image"


@dataclass(slots=True)
class ChatMessage:
    """A normalized group message from any adapter."""

    platform: str
    group_id: str
    message_id: str
    user_id: str
    nickname: str
    content: str
    timestamp: float = field(default_factory=time.time)
    is_bot: bool = False
    is_at: bool = False
    is_at_all: bool = False
    role: str = "member"
    event_type: str = "message"
    reply_to: str | None = None
    quoted_content: str | None = None
    media: list[MediaAttachment] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_command(self) -> bool:
        text = self.content.lstrip()
        return text.startswith("/") or text.startswith("／")

    @property
    def age_seconds(self) -> float:
        return max(0.0, time.time() - self.timestamp)

    def prompt_line(self, max_chars: int = 160) -> str:
        content = " ".join(self.content.split())
        if len(content) > max_chars:
            content = content[: max_chars - 1] + "…"
        who = f"{self.nickname}(bot)" if self.is_bot else self.nickname
        return f"[{who}] {content}"


@dataclass(slots=True)
class StoredMessage:
    id: int
    group_id: str
    message_id: str
    user_id: str
    nickname: str
    content: str
    timestamp: float
    is_bot: bool = False
    role: str = "member"
    quoted_at: float | None = None
    session_id: str | None = None

    def as_chat_message(self, platform: str) -> ChatMessage:
        return ChatMessage(
            platform=platform,
            group_id=self.group_id,
            message_id=self.message_id,
            user_id=self.user_id,
            nickname=self.nickname,
            content=self.content,
            timestamp=self.timestamp,
            is_bot=self.is_bot,
            role=self.role,
        )


@dataclass(slots=True)
class StoredMedia:
    id: int
    group_id: str
    platform: str
    message_id: str
    user_id: str
    nickname: str
    kind: str
    content_type: str
    filename: str
    path: str
    timestamp: float
    expires_at: float
    quoted_at: float | None = None


@dataclass(slots=True)
class GroupState:
    group_id: str
    platform: str
    history_enabled: bool = False
    topic_enabled: bool = True
    random_enabled: bool = True
    active_enabled: bool = True
    granted_by: str | None = None
    granted_at: float | None = None
    full_mode_seen: bool = False
    last_bot_at: float | None = None
    last_message_at: float | None = None
    next_random_at: float | None = None
    message_count: int = 0


@dataclass(slots=True)
class SessionState:
    session_id: str
    platform: str
    group_id: str
    started_at: float
    last_active_at: float
    message_count: int = 0
    user_count: int = 0
    title: str = ""
    summary: str = ""


@dataclass(slots=True)
class RetrievalHit:
    message: StoredMessage
    score: float


@dataclass(slots=True)
class HistoryDecision:
    use_history: bool
    confidence: float
    reason: str = ""
    message: StoredMessage | None = None


@dataclass(slots=True)
class BotReply:
    text: str
    trigger: Trigger
    reply_to: str | None = None
    used_history: bool = False
    source_message_id: str | None = None
    latency_ms: float = 0.0


@dataclass(slots=True)
class SendResult:
    ok: bool
    active: bool = False
    error: str = ""
    message_id: str | None = None
