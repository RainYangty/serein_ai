"""Generic HTTP chat API (no QQ required).

This is the integration surface for a custom frontend or your own model
service.  It reuses the exact same engine as the QQ adapters: permission-gated
100-message history, admin commands, mention-history judge and topic replies.
Random interjections are intentionally not ported to this mode.
"""

import asyncio
import hmac
import json
import time
import uuid
from typing import Any

from .adapters.api import ApiAdapter
from .config import Settings
from .history import HistoryStore
from .models import ChatMessage
from .persona import strip_thinking
from .utils import get_logger, local_now, strip_mentions

log = get_logger("api")


def create_api_app(engine, store: HistoryStore, adapter: ApiAdapter, settings: Settings):
    from fastapi import Depends, FastAPI, Header, HTTPException, Request
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse, StreamingResponse
    from pydantic import BaseModel, Field

    app = FastAPI(
        title="Serein AI API",
        version="0.1.0",
        description="QQ-free group chat API backed by llama.cpp / OpenAI-compatible models",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def require_auth(authorization: str | None = Header(default=None)) -> None:
        if not settings.api_token:
            return
        expected = f"Bearer {settings.api_token}"
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="invalid API token")

    class MessageIn(BaseModel):
        group_id: str = Field(min_length=1, max_length=128)
        user_id: str = Field(default="api-user", max_length=128)
        nickname: str = Field(default="", max_length=80)
        content: str = Field(min_length=1, max_length=4000)
        is_at: bool = False
        role: str = Field(default="member", max_length=20)
        message_id: str | None = Field(default=None, max_length=128)
        timestamp: float | None = None

    class AuthorizeIn(BaseModel):
        actor_id: str = Field(default="api-admin", max_length=128)
        role: str = Field(default="owner", max_length=20)
        enabled: bool = True

    class ModelChatIn(BaseModel):
        messages: list[dict[str, str]]
        max_tokens: int = Field(default=200, ge=1, le=4096)
        temperature: float = Field(default=0.7, ge=0.0, le=2.0)
        top_p: float = Field(default=0.9, gt=0.0, le=1.0)
        thinking: bool = False
        timeout: float = Field(default=90.0, ge=1.0, le=600.0)

    def _openai_model_list() -> dict[str, Any]:
        now = int(time.time())
        ids = ["serein-qwen", "qwen"]
        return {
            "object": "list",
            "data": [
                {
                    "id": model_id,
                    "object": "model",
                    "created": now,
                    "owned_by": "serein",
                }
                for model_id in ids
            ],
        }

    @app.get("/v1/models", dependencies=[Depends(require_auth)])
    async def openai_models() -> dict[str, Any]:
        return _openai_model_list()

    @app.get("/api/v1/models", dependencies=[Depends(require_auth)])
    async def openai_models_alias() -> dict[str, Any]:
        return _openai_model_list()

    async def _openai_completion(request: Request):
        """Minimal OpenAI Chat Completions compatibility layer.

        This lets tools that only speak the OpenAI protocol use the local
        llama.cpp / custom model through this bot process.  Streaming is
        supported in the SSE envelope, but the text itself is produced in one
        shot.
        """
        if engine.maintenance_info.get("active"):
            raise HTTPException(status_code=503, detail="maintenance window")
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid JSON body") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="JSON object expected")
        raw_messages = body.get("messages")
        if not isinstance(raw_messages, list) or not raw_messages:
            raise HTTPException(status_code=422, detail="messages must be a non-empty list")
        messages: list[dict[str, str]] = []
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            content = item.get("content")
            if isinstance(content, list):
                content = "".join(
                    str(part.get("text", "")) for part in content if isinstance(part, dict)
                )
            if content is None:
                content = ""
            messages.append({"role": role, "content": str(content)})
        if not messages:
            raise HTTPException(status_code=422, detail="no usable messages")
        now_text = local_now(settings.timezone).strftime("%Y-%m-%d %H:%M %Z")
        time_hint = (
            f"当前时间：{now_text}（{settings.timezone}）。"
            "如果用户询问当前日期、时间或星期，必须以这个值为准，不要猜测；"
            "如果上下文里另有时间，以这个实时时间为准。"
        )
        if messages[0].get("role") == "system":
            messages[0]["content"] = f"{time_hint}\n\n{messages[0].get('content', '')}"
        else:
            messages.insert(0, {"role": "system", "content": time_hint})
        try:
            max_tokens = int(
                body.get("max_tokens")
                or body.get("max_completion_tokens")
                or settings.llm_max_tokens
            )
        except (TypeError, ValueError):
            max_tokens = settings.llm_max_tokens
        max_tokens = max(1, min(4096, max_tokens))
        try:
            temperature = float(body.get("temperature", settings.llm_temperature))
        except (TypeError, ValueError):
            temperature = settings.llm_temperature
        try:
            top_p = float(body.get("top_p", settings.llm_top_p))
        except (TypeError, ValueError):
            top_p = settings.llm_top_p
        model = str(body.get("model") or "serein-qwen")
        from .llm import GenerationOptions, LLMError

        prompt_chars = sum(len(str(m.get("content") or "")) for m in messages)
        log.info(
            "OpenAI 兼容请求 | model=%s messages=%d prompt_chars=%d max_tokens=%d stream=%s",
            model,
            len(messages),
            prompt_chars,
            max_tokens,
            bool(body.get("stream")),
        )
        try:
            result = await engine.llm.chat(
                messages,
                GenerationOptions(
                    max_tokens=max_tokens,
                    temperature=max(0.0, min(2.0, temperature)),
                    top_p=max(0.01, min(1.0, top_p)),
                    top_k=settings.llm_top_k,
                    thinking=settings.llm_thinking,
                    timeout=settings.llm_timeout_seconds,
                ),
            )
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        text = strip_thinking(result.text)
        now = int(time.time())
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        usage = {
            "prompt_tokens": int(result.prompt_tokens or 0),
            "completion_tokens": int(result.completion_tokens or 0),
            "total_tokens": int(result.prompt_tokens or 0) + int(result.completion_tokens or 0),
        }
        if body.get("stream"):

            async def event_stream():
                first = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": now,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": text},
                            "finish_reason": None,
                        }
                    ],
                }
                last = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": now,
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"
                yield f"data: {json.dumps(last, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(event_stream(), media_type="text/event-stream")
        return JSONResponse(
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": now,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
            }
        )

    @app.post("/v1/chat/completions", dependencies=[Depends(require_auth)])
    async def openai_chat(request: Request):
        return await _openai_completion(request)

    @app.post("/api/v1/chat/completions", dependencies=[Depends(require_auth)])
    async def openai_chat_alias(request: Request):
        return await _openai_completion(request)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        status = engine.status()
        return {
            "ok": True,
            "mode": "api",
            "adapter": adapter.stats(),
            "backend": engine.llm.stats().get("backend"),
            "maintenance": status.get("maintenance", {}),
        }

    @app.post("/api/v1/messages", dependencies=[Depends(require_auth)])
    async def post_message(body: MessageIn) -> dict[str, Any]:
        if engine.maintenance_info.get("active"):
            raise HTTPException(
                status_code=503,
                detail={"error": "maintenance", "window": engine.maintenance_info.get("window")},
            )
        content = strip_mentions(body.content).replace(f"@{settings.app_name}", "").strip()
        is_at = body.is_at or f"@{settings.app_name}" in body.content
        is_at_all = "@all" in body.content or "@全体成员" in body.content
        if not content:
            raise HTTPException(status_code=422, detail="content is empty after stripping mentions")
        message = ChatMessage(
            platform="api",
            group_id=body.group_id,
            message_id=body.message_id or f"api-{uuid.uuid4().hex}",
            user_id=body.user_id,
            nickname=body.nickname or body.user_id,
            content=content,
            timestamp=body.timestamp or time.time(),
            is_at=is_at,
            is_at_all=is_at_all,
            role=body.role,
            event_type="api_message",
        )
        before = engine.stats.get("history_reuse", 0)
        result = await adapter.submit(message, timeout=settings.api_reply_timeout_seconds)
        used_history = engine.stats.get("history_reuse", 0) > before
        session = await store.latest_session(body.group_id, "api")
        return {
            "ok": True,
            "group_id": body.group_id,
            "reply": result.text,
            "trigger": result.trigger,
            "used_history": used_history,
            "timed_out": result.timed_out,
            "message_id": message.message_id,
            "session_id": session.session_id if session else None,
        }

    @app.post("/api/v1/groups/{group_id}/authorize", dependencies=[Depends(require_auth)])
    async def authorize(group_id: str, body: AuthorizeIn) -> dict[str, Any]:
        if body.role.lower() not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="role must be owner or admin")
        await store.ensure_group(group_id, "api")
        group = await store.set_permission(group_id, body.enabled, body.actor_id, "api")
        if body.enabled:
            await store.mark_full_mode(group_id, "api")
            group = await store.get_group(group_id)
        return {
            "ok": True,
            "group_id": group_id,
            "history_enabled": bool(group and group.history_enabled),
            "message_count": group.message_count if group else 0,
        }

    @app.get("/api/v1/groups/{group_id}", dependencies=[Depends(require_auth)])
    async def group_status(group_id: str) -> dict[str, Any]:
        group = await store.get_group(group_id)
        if group is None:
            raise HTTPException(status_code=404, detail="group not found")
        return {
            "group_id": group.group_id,
            "history_enabled": group.history_enabled,
            "message_count": group.message_count,
            "full_mode_seen": group.full_mode_seen,
            "topic_enabled": group.topic_enabled,
            "random_enabled": False,
            "last_bot_at": group.last_bot_at,
            "last_message_at": group.last_message_at,
        }

    @app.get("/api/v1/groups/{group_id}/messages", dependencies=[Depends(require_auth)])
    async def group_messages(group_id: str, limit: int = 100) -> dict[str, Any]:
        group = await store.get_group(group_id)
        if group is None:
            raise HTTPException(status_code=404, detail="group not found")
        rows = await store.recent_messages(group_id, max(1, min(limit, settings.history_limit)))
        return {
            "group_id": group_id,
            "messages": [
                {
                    "message_id": m.message_id,
                    "user_id": m.user_id,
                    "nickname": m.nickname,
                    "content": m.content,
                    "timestamp": m.timestamp,
                    "is_bot": m.is_bot,
                    "role": m.role,
                }
                for m in rows
            ],
        }

    @app.get("/api/v1/groups/{group_id}/sessions", dependencies=[Depends(require_auth)])
    async def group_sessions(group_id: str, limit: int = 20) -> dict[str, Any]:
        rows = await store.list_sessions(group_id, limit)
        return {
            "group_id": group_id,
            "sessions": [
                {
                    "session_id": item.session_id,
                    "platform": item.platform,
                    "started_at": item.started_at,
                    "last_active_at": item.last_active_at,
                    "message_count": item.message_count,
                    "user_count": item.user_count,
                    "title": item.title,
                    "summary": item.summary,
                }
                for item in rows
            ],
        }

    @app.get("/api/v1/sessions/{session_id}", dependencies=[Depends(require_auth)])
    async def session_detail(session_id: str, limit: int = 200) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        messages = await store.session_messages(session_id, limit)
        return {
            "session": {
                "session_id": session.session_id,
                "platform": session.platform,
                "group_id": session.group_id,
                "started_at": session.started_at,
                "last_active_at": session.last_active_at,
                "message_count": session.message_count,
                "user_count": session.user_count,
                "title": session.title,
                "summary": session.summary,
            },
            "messages": [
                {
                    "message_id": m.message_id,
                    "user_id": m.user_id,
                    "nickname": m.nickname,
                    "content": m.content,
                    "timestamp": m.timestamp,
                    "is_bot": m.is_bot,
                }
                for m in messages
            ],
        }

    @app.get("/api/v1/sessions", dependencies=[Depends(require_auth)])
    async def all_sessions(limit: int = 20) -> dict[str, Any]:
        rows = await store.list_sessions(None, limit)
        return {
            "sessions": [
                {
                    "session_id": item.session_id,
                    "group_id": item.group_id,
                    "platform": item.platform,
                    "title": item.title,
                    "last_active_at": item.last_active_at,
                    "message_count": item.message_count,
                }
                for item in rows
            ]
        }

    @app.delete("/api/v1/groups/{group_id}/history", dependencies=[Depends(require_auth)])
    async def purge(group_id: str, actor_id: str = "api-admin") -> dict[str, Any]:
        count = await store.purge_group(group_id, actor_id)
        return {"ok": True, "deleted": count}

    @app.get("/api/v1/groups", dependencies=[Depends(require_auth)])
    async def groups() -> dict[str, Any]:
        items = await store.list_groups()
        return {
            "groups": [
                {
                    "group_id": g.group_id,
                    "history_enabled": g.history_enabled,
                    "message_count": g.message_count,
                }
                for g in items
            ]
        }

    @app.post("/api/v1/model/chat", dependencies=[Depends(require_auth)])
    async def model_chat(body: ModelChatIn) -> dict[str, Any]:
        if engine.maintenance_info.get("active"):
            raise HTTPException(status_code=503, detail="maintenance window")
        from .llm import GenerationOptions

        result = await engine.llm.chat(
            body.messages,
            GenerationOptions(
                max_tokens=body.max_tokens,
                temperature=body.temperature,
                top_p=body.top_p,
                # Thinking is always disabled for group-chat replies.
                thinking=False,
                timeout=body.timeout,
            ),
        )
        return {
            "ok": True,
            "text": strip_thinking(result.text),
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "latency_ms": round(result.latency_ms, 1),
        }

    return app


class ApiServer:
    def __init__(
        self,
        engine,
        store: HistoryStore,
        adapter: ApiAdapter,
        settings: Settings,
    ) -> None:
        self.engine = engine
        self.store = store
        self.adapter = adapter
        self.settings = settings
        self._server: Any = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        try:
            import uvicorn
        except Exception as exc:
            raise RuntimeError("API 模式需要 fastapi/uvicorn: pip install -e '.[server]'") from exc
        app = create_api_app(self.engine, self.store, self.adapter, self.settings)
        config = uvicorn.Config(
            app,
            host=self.settings.api_host,
            port=self.settings.api_port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve(), name="chat-api")
        log.info(
            "聊天 API: http://%s:%d/api/v1/messages (docs: /docs)",
            self.settings.api_host,
            self.settings.api_port,
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
