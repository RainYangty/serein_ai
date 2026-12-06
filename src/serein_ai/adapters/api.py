"""In-process adapter for the generic HTTP chat API.

There is no QQ connection in this mode.  The HTTP layer calls ``submit()`` with
one normalized group message and receives the bot's reply (if any) through a
``ContextVar``-scoped queue.  This preserves the exact same engine, history,
permission, mention and topic logic as the QQ adapters.
"""

from __future__ import annotations

import asyncio
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from ..models import ChatMessage, SendResult
from ..utils import get_logger
from .base import BotAdapter

log = get_logger("adapter.api")


@dataclass(slots=True)
class ApiCallContext:
    queue: asyncio.Queue[tuple[str, SendResult]] = field(default_factory=asyncio.Queue)
    trigger: str = "none"
    timed_out: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(slots=True)
class ApiReply:
    text: str | None = None
    trigger: str = "none"
    reply_to: str | None = None
    timed_out: bool = False


class ApiAdapter(BotAdapter):
    name = "api"
    supports_history_fetch = False
    supports_active_messages = False

    def __init__(self, on_message) -> None:
        super().__init__(on_message)
        self._context: ContextVar[ApiCallContext | None] = ContextVar(
            "serein_api_context", default=None
        )
        self.calls = 0
        self.replies = 0
        self.last_error = ""

    async def start(self) -> None:
        log.info("通用 API 适配器已启动（不连接 QQ）")

    async def close(self) -> None:
        return None

    async def submit(self, message: ChatMessage, timeout: float = 90.0) -> ApiReply:
        """Run one message through the engine and wait for its reply."""
        ctx = ApiCallContext()
        content = (message.content or "").lstrip()
        ctx.trigger = (
            "admin"
            if content.startswith(("/", "／"))
            else ("mention" if message.is_at else "topic")
        )
        token = self._context.set(ctx)
        self.calls += 1
        try:
            mode = await self.on_message(message)
            if mode == "none":
                return ApiReply(trigger="none")
            if mode == "inline":
                try:
                    text, result = ctx.queue.get_nowait()
                except asyncio.QueueEmpty:
                    return ApiReply(trigger=ctx.trigger)
            else:
                queue_task = asyncio.create_task(ctx.queue.get())
                done_task = asyncio.create_task(ctx.done.wait())
                try:
                    finished, _ = await asyncio.wait(
                        {queue_task, done_task},
                        timeout=max(1.0, timeout),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if queue_task in finished:
                        text, result = queue_task.result()
                    elif not finished:
                        ctx.timed_out = True
                        log.warning("API 回复超时（%.0fs）group=%s", timeout, message.group_id)
                        return ApiReply(trigger=ctx.trigger, timed_out=True)
                    else:
                        # The engine task finished without sending a reply
                        # (e.g. topic gate said "stay quiet").
                        return ApiReply(trigger=ctx.trigger)
                finally:
                    for task in (queue_task, done_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(queue_task, done_task, return_exceptions=True)
            self.replies += 1
            return ApiReply(
                text=text if result.ok else None,
                trigger=ctx.trigger,
                reply_to=message.message_id,
                timed_out=ctx.timed_out,
            )
        finally:
            self._context.reset(token)

    async def send_group(
        self,
        group_id: str,
        text: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        if active:
            return SendResult(False, active=True, error="API 模式不支持主动消息")
        ctx = self._context.get()
        if ctx is None:
            # Should only happen if a background task sends outside a request.
            log.warning("API 模式收到无请求上下文的发送: group=%s", group_id)
            return SendResult(True, message_id=f"api-{int(time.time() * 1000)}")
        if not ctx.trigger or ctx.trigger == "none":
            # The HTTP layer knows whether the inbound message was an @ or a
            # topic candidate; this is a fallback used by command replies.
            ctx.trigger = "admin" if text.startswith("/") else "reply"
        result = SendResult(True, message_id=f"api-{int(time.time() * 1000)}")
        await ctx.queue.put((text, result))
        ctx.done.set()
        return result

    def reply_finished(self) -> None:
        ctx = self._context.get()
        if ctx is not None:
            ctx.done.set()

    def stats(self) -> dict[str, object]:
        return {
            "adapter": self.name,
            "connected": True,
            "calls": self.calls,
            "replies": self.replies,
            "last_error": self.last_error,
        }
