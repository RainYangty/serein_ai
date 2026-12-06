"""Optional OneBot v11 adapter (NapCat / LLOneBot / go-cqhttp).

Why keep this when the official adapter exists?
* ``get_group_msg_history`` can backfill the last 100 messages immediately
  after authorization, while the official API only provides messages from the
  moment the bot starts receiving them.
* It is useful for Linux/Windows deployments and for local testing.

It uses an unofficial QQ protocol implementation.  Use it only with an account
you are allowed to automate, and read the platform rules first.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..models import ChatMessage, MediaAttachment, SendResult
from ..utils import clean_text, get_logger
from .base import AdapterError, BotAdapter

log = get_logger("adapter.onebot")

try:  # websockets >= 13
    from websockets.asyncio.client import connect as ws_connect
except Exception:  # pragma: no cover
    from websockets.client import connect as ws_connect  # type: ignore


class OneBotAdapter(BotAdapter):
    name = "onebot"
    supports_history_fetch = True
    supports_active_messages = True

    def __init__(self, settings: Settings, on_message) -> None:
        super().__init__(on_message)
        self.settings = settings
        self.client: httpx.AsyncClient | None = None
        self.self_id = ""
        self.connected = False
        self._task: asyncio.Task | None = None
        self._closed = False
        self.last_error = ""
        self.sent = 0

    async def start(self) -> None:
        headers = {}
        if self.settings.onebot_access_token:
            headers["Authorization"] = f"Bearer {self.settings.onebot_access_token}"
        self.client = httpx.AsyncClient(
            base_url=self.settings.onebot_api_base.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(20.0, connect=5.0),
        )
        self._closed = False
        self._task = asyncio.create_task(self._run_forever(), name="onebot-ws")
        log.info(
            "OneBot 适配器启动中 (api=%s, ws=%s)",
            self.settings.onebot_api_base,
            self.settings.onebot_ws_url,
        )

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self.client is not None:
            await self.client.aclose()
            self.client = None
        self.connected = False

    async def _run_forever(self) -> None:
        backoff = 2.0
        headers = {}
        if self.settings.onebot_access_token:
            headers["Authorization"] = f"Bearer {self.settings.onebot_access_token}"
        while not self._closed:
            try:
                async with ws_connect(
                    self.settings.onebot_ws_url,
                    additional_headers=headers,
                    max_size=8 * 1024 * 1024,
                    ping_interval=30,
                    ping_timeout=20,
                ) as ws:
                    self.connected = True
                    backoff = 2.0
                    log.info("OneBot WebSocket 已连接")
                    async for raw in ws:
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", "ignore")
                        try:
                            event = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self._handle_event(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                log.warning("OneBot WS 断开: %s；%.1fs 后重连", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 1.8)

    async def _handle_event(self, event: dict[str, Any]) -> None:
        if event.get("post_type") == "meta_event":
            if event.get("meta_event_type") == "lifecycle":
                self.self_id = str(event.get("self_id") or self.self_id)
                log.info("OneBot 账号 %s 已连接", self.self_id)
            return
        if event.get("post_type") != "message" or event.get("message_type") != "group":
            return
        message = self._normalize(event)
        if message is None:
            return
        try:
            await self.on_message(message)
        except Exception:
            log.exception("处理 OneBot 消息失败")

    def _normalize(self, event: dict[str, Any]) -> ChatMessage | None:
        group_id = str(event.get("group_id") or "")
        message_id = str(event.get("message_id") or "")
        user_id = str(event.get("user_id") or "")
        self_id = str(event.get("self_id") or self.self_id or "")
        if not group_id or not message_id or not user_id:
            return None
        if user_id == self_id:
            return None
        segments = event.get("message")
        content_parts: list[str] = []
        media: list[MediaAttachment] = []
        at_me = False
        at_all = False
        reply_to = None
        if isinstance(segments, list):
            for seg in segments:
                seg_type = seg.get("type")
                data = seg.get("data") or {}
                if seg_type == "text":
                    content_parts.append(str(data.get("text", "")))
                elif seg_type == "at":
                    qq = str(data.get("qq", ""))
                    if qq == self_id:
                        at_me = True
                    elif qq == "all":
                        at_all = True
                        content_parts.append("@全体成员")
                    else:
                        content_parts.append(f"@{data.get('name') or qq}")
                elif seg_type == "reply":
                    reply_to = str(data.get("id") or "")
                elif seg_type == "image":
                    content_parts.append("[图片]")
                    url = str(data.get("url") or data.get("file") or "")
                    if url:
                        media.append(
                            MediaAttachment(
                                url=url,
                                content_type=str(data.get("content_type") or "image"),
                                filename=str(data.get("file") or ""),
                            )
                        )
                elif seg_type == "face":
                    content_parts.append("[表情]")
                elif seg_type == "record":
                    content_parts.append("[语音]")
                elif seg_type == "video":
                    content_parts.append("[视频]")
                elif seg_type == "file":
                    content_parts.append("[文件]")
        else:
            raw = str(event.get("raw_message") or event.get("message") or "")
            content_parts.append(raw)
            at_me = f"[CQ:at,qq={self_id}]" in raw
        content = clean_text("".join(content_parts))
        if not content:
            return None
        sender = event.get("sender") or {}
        return ChatMessage(
            platform="onebot",
            group_id=group_id,
            message_id=message_id,
            user_id=user_id,
            nickname=str(sender.get("card") or sender.get("nickname") or user_id)[:40],
            content=content,
            timestamp=float(event.get("time") or time.time()),
            is_bot=False,
            is_at=at_me,
            is_at_all=at_all,
            role=str(sender.get("role") or "member"),
            event_type="message",
            reply_to=reply_to,
            media=media,
            raw=event,
        )

    async def send_group(
        self,
        group_id: str,
        text: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        text = clean_text(text)
        if not text:
            return SendResult(False, error="empty text")
        segments: list[dict[str, Any]] = []
        if reply_to and not active:
            segments.append({"type": "reply", "data": {"id": str(reply_to)}})
        segments.append({"type": "text", "data": {"text": text}})
        try:
            data = await self._api(
                "send_group_msg", {"group_id": _int_or_str(group_id), "message": segments}
            )
            self.sent += 1
            return SendResult(
                True,
                active=active,
                message_id=str((data or {}).get("message_id") or ""),
            )
        except Exception as exc:
            self.last_error = str(exc)
            return SendResult(False, active=active, error=str(exc))

    async def send_image(
        self,
        group_id: str,
        path: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            return SendResult(False, active=active, error=str(exc))
        segments: list[dict[str, Any]] = []
        if reply_to and not active:
            segments.append({"type": "reply", "data": {"id": str(reply_to)}})
        segments.append(
            {
                "type": "image",
                "data": {"file": "base64://" + base64.b64encode(raw).decode("ascii")},
            }
        )
        try:
            data = await self._api(
                "send_group_msg", {"group_id": _int_or_str(group_id), "message": segments}
            )
            self.sent += 1
            return SendResult(
                True,
                active=active,
                message_id=str((data or {}).get("message_id") or ""),
            )
        except Exception as exc:
            self.last_error = str(exc)
            return SendResult(False, active=active, error=str(exc))

    async def mute_member(self, group_id: str, user_id: str, seconds: int) -> SendResult:
        try:
            await self._api(
                "set_group_ban",
                {
                    "group_id": _int_or_str(group_id),
                    "user_id": _int_or_str(user_id),
                    "duration": max(0, int(seconds)),
                },
            )
            return SendResult(True)
        except Exception as exc:
            self.last_error = str(exc)
            return SendResult(False, error=str(exc))

    async def fetch_history(self, group_id: str, count: int = 100) -> list[ChatMessage]:
        try:
            data = await self._api(
                "get_group_msg_history",
                {"group_id": _int_or_str(group_id), "count": max(1, min(count, 100))},
            )
        except Exception as exc:
            log.warning("OneBot 获取历史失败: %s", exc)
            return []
        messages = (data or {}).get("messages") or []
        result: list[ChatMessage] = []
        for item in messages:
            msg = self._normalize(item)
            if msg is not None:
                result.append(msg)
        result.sort(key=lambda m: m.timestamp)
        return result[-count:]

    async def _api(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.client is None:
            raise AdapterError("onebot adapter not started")
        response = await self.client.post(f"/{action}", json=payload)
        if response.status_code >= 400:
            raise AdapterError(
                f"OneBot {action} HTTP {response.status_code}: {response.text[:200]}"
            )
        data = response.json()
        if data.get("status") not in {None, "ok"} or data.get("retcode", 0) != 0:
            raise AdapterError(f"OneBot {action} 失败: {data}")
        return data.get("data") or {}

    def stats(self) -> dict[str, object]:
        return {
            "adapter": self.name,
            "connected": self.connected,
            "self_id": self.self_id,
            "sent": self.sent,
            "last_error": self.last_error,
        }


def _int_or_str(value: str) -> int | str:
    try:
        return int(value)
    except (TypeError, ValueError):
        return value
