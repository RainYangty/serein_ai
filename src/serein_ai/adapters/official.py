"""QQ 官方机器人适配器（WebSocket + OpenAPI v2）。

实现的是 2026 年官方协议：
* ``GROUP_AT_MESSAGE_CREATE``：有人 @ 机器人；
* ``GROUP_MESSAGE_CREATE``：群主开启“获取群内全部消息”后的全量消息；
* ``GROUP_ADD_ROBOT`` / ``GROUP_DEL_ROBOT`` / ``GROUP_MSG_REJECT`` / ``GROUP_MSG_RECEIVE``；
* 主动消息（无 ``msg_id``）与被动回复（带 ``msg_id`` + 递增 ``msg_seq``）。

全量模式需要在手机 QQ 的机器人设置里由群主打开，应用层的 ``/serein 授权``
是第二道开关：没有授权时本程序不会落盘任何群消息。
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..models import ChatMessage, MediaAttachment, SendResult
from ..utils import clean_text, get_logger, strip_mentions
from .base import AdapterError, BotAdapter, EventNotice

log = get_logger("adapter.official")

try:  # websockets >= 13
    from websockets.asyncio.client import connect as ws_connect
except Exception:  # pragma: no cover
    from websockets.client import connect as ws_connect  # type: ignore


class OfficialAPIError(AdapterError):
    def __init__(self, status: int, code: int | str, message: str) -> None:
        super().__init__(f"QQ API {status}/{code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class AccessToken:
    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self, force: bool = False) -> str:
        async with self._lock:
            if not force and self._token and time.time() < self._expires_at - 120:
                return self._token
            data = await self._fetch()
            self._token = str(data["access_token"])
            expires_in = int(data.get("expires_in", 7200) or 7200)
            self._expires_at = time.time() + expires_in
            log.info("QQ access_token 已刷新，有效期 %ss", expires_in)
            return self._token

    async def _fetch(self) -> dict[str, Any]:
        payload = {
            "appId": self.settings.qq_app_id,
            "clientSecret": self.settings.qq_app_secret,
        }
        urls = [self.settings.token_url]
        fallback = "https://bots.qq.com/app/getAppAccessToken"
        if fallback not in urls:
            urls.append(fallback)
        last_error: Exception | None = None
        for url in urls:
            try:
                response = await self.client.post(url, json=payload, timeout=20)
                if response.status_code >= 400:
                    raise OfficialAPIError(response.status_code, "token", response.text[:200])
                data = response.json()
                if "access_token" not in data:
                    raise OfficialAPIError(response.status_code, data.get("code", 0), str(data))
                return data
            except Exception as exc:
                last_error = exc
                log.warning("获取 access_token 失败 (%s): %s", url, exc)
        raise AdapterError(f"无法获取 QQ access_token: {last_error}")

    def invalidate(self) -> None:
        self._token = None
        self._expires_at = 0.0


class OfficialAdapter(BotAdapter):
    name = "qq_official"
    supports_active_messages = True

    def __init__(
        self,
        settings: Settings,
        on_message,
        on_event: EventNotice | None = None,
    ) -> None:
        super().__init__(on_message)
        self.settings = settings
        self.on_event = on_event
        self.client: httpx.AsyncClient | None = None
        self.token: AccessToken | None = None
        self.bot_id = ""
        self.session_id = ""
        self.last_seq = 0
        self.connected = False
        self.last_event_at = 0.0
        self.reconnects = 0
        self.sent = 0
        self.last_error = ""
        self._closed = False
        self._task: asyncio.Task | None = None
        self._ready_event = asyncio.Event()
        self._seqs: OrderedDict[tuple[str, str], int] = OrderedDict()
        self._active_disabled: set[str] = set()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if not self.settings.qq_app_id or not self.settings.qq_app_secret:
            raise AdapterError("缺少 QQ_APP_ID / QQ_APP_SECRET，无法连接官方机器人")
        self.client = httpx.AsyncClient(
            base_url=self.settings.effective_api_base,
            timeout=httpx.Timeout(25.0, connect=10.0),
        )
        self.token = AccessToken(self.settings, self.client)
        self._closed = False
        self._ready_event.clear()
        self._task = asyncio.create_task(self._run_forever(), name="qq-official-ws")
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=30)
        except asyncio.TimeoutError:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            await self.client.aclose()
            self.client = None
            raise AdapterError(
                "QQ 官方连接 30 秒内未就绪；请检查 AppID/AppSecret、机器人状态和网络。"
            ) from None
        log.info("QQ 官方适配器已就绪 (api=%s)", self.settings.effective_api_base)

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self.token is not None:
            self.token.invalidate()
        if self.client is not None:
            await self.client.aclose()
            self.client = None
        self.connected = False

    async def _run_forever(self) -> None:
        backoff = 2.0
        while not self._closed:
            try:
                await self._connect_once()
                backoff = 2.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                self.reconnects += 1
                log.warning("QQ WebSocket 断开: %s；%.1fs 后重连", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 1.8)

    async def _connect_once(self) -> None:
        assert self.token is not None
        token = await self.token.get()
        gateway = await self._get_gateway(token)
        log.info("连接 QQ Gateway: %s", gateway)
        headers = {"Authorization": f"QQBot {token}"}
        async with ws_connect(
            gateway,
            additional_headers=headers,
            max_size=8 * 1024 * 1024,
            ping_interval=None,
            close_timeout=5,
            # Do not inherit macOS/system SOCKS proxy settings for the QQ
            # Gateway WebSocket; otherwise websockets requires python-socks.
            proxy=None,
        ) as ws:
            hello_raw = await asyncio.wait_for(ws.recv(), timeout=20)
            hello = json.loads(hello_raw)
            if hello.get("op") != 10:
                raise AdapterError(f"Gateway 未返回 Hello: {str(hello)[:200]}")
            interval = max(10.0, float(hello.get("d", {}).get("heartbeat_interval", 45000)) / 1000)
            if self.session_id and self.last_seq:
                await ws.send(
                    json.dumps(
                        {
                            "op": 6,
                            "d": {
                                "token": f"QQBot {token}",
                                "session_id": self.session_id,
                                "seq": self.last_seq,
                            },
                        }
                    )
                )
                log.info("尝试恢复 QQ session (seq=%s)", self.last_seq)
            else:
                await ws.send(
                    json.dumps(
                        {
                            "op": 2,
                            "d": {
                                "token": f"QQBot {token}",
                                "intents": self.settings.qq_intents,
                                "shard": [0, 1],
                                "properties": {
                                    "$os": "macos",
                                    "$browser": "serein-ai",
                                    "$device": "serein-ai",
                                },
                            },
                        }
                    )
                )
            heartbeat = asyncio.create_task(self._heartbeat(ws, interval), name="qq-heartbeat")
            self.connected = True
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", "ignore")
                    payload = json.loads(raw)
                    op = payload.get("op")
                    if op == 0:
                        seq = payload.get("s")
                        if isinstance(seq, int) and seq > self.last_seq:
                            self.last_seq = seq
                        await self._dispatch(payload)
                    elif op == 11:
                        continue
                    elif op == 7:
                        log.info("QQ 网关要求重连")
                        break
                    elif op == 9:
                        log.warning("QQ session 失效，重新 identify")
                        self.session_id = ""
                        self.last_seq = 0
                        break
                    elif op == 10:
                        continue
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
                self.connected = False

    async def _heartbeat(self, ws, interval: float) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(interval)
                await ws.send(json.dumps({"op": 1, "d": self.last_seq or None}))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("心跳结束: %s", exc)

    async def _get_gateway(self, token: str) -> str:
        assert self.client is not None
        response = await self.client.get(
            "/gateway", headers={"Authorization": f"QQBot {token}"}, timeout=20
        )
        if response.status_code >= 400:
            raise OfficialAPIError(response.status_code, "gateway", response.text[:200])
        data = response.json()
        url = data.get("url")
        if not url:
            raise AdapterError(f"Gateway 响应缺少 url: {data}")
        return str(url)

    # ------------------------------------------------------------------ dispatch
    async def _dispatch(self, payload: dict[str, Any]) -> None:
        event = str(payload.get("t") or "")
        data = payload.get("d") or {}
        self.last_event_at = time.time()
        if event == "READY":
            self.bot_id = str((data.get("user") or {}).get("id") or "")
            self.session_id = str(data.get("session_id") or "")
            self._ready_event.set()
            log.info(
                "QQ 机器人已就绪: %s (%s)", (data.get("user") or {}).get("username"), self.bot_id
            )
            return
        if event == "RESUMED":
            self._ready_event.set()
            log.info("QQ session 恢复成功")
            return
        if event in {"GROUP_ADD_ROBOT", "GROUP_DEL_ROBOT", "GROUP_MSG_REJECT", "GROUP_MSG_RECEIVE"}:
            group_id = str(data.get("group_openid") or data.get("group_id") or "")
            if group_id:
                if event == "GROUP_MSG_REJECT":
                    self._active_disabled.add(group_id)
                elif event == "GROUP_MSG_RECEIVE":
                    self._active_disabled.discard(group_id)
                if self.on_event is not None:
                    await self.on_event(event.lower(), group_id, data)
            return
        if event not in {"GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"}:
            return
        message = self._normalize(data, event)
        if message is None:
            return
        try:
            await self.on_message(message)
        except Exception:
            log.exception("处理 QQ 消息失败")

    def _normalize(self, data: dict[str, Any], event: str) -> ChatMessage | None:
        author = data.get("author") or {}
        group_id = str(data.get("group_openid") or "")
        message_id = str(data.get("id") or "")
        if not group_id or not message_id:
            return None
        content = self._extract_content(data)
        quoted_content = ""
        scene_ext = (data.get("message_scene") or {}).get("ext") or []
        is_quote = int(data.get("message_type") or 0) == 103 or any(
            str(item).startswith("ref_msg_idx=") for item in scene_ext
        )
        if is_quote:
            for element in data.get("msg_elements") or []:
                value = str(element.get("content") or "").strip()
                if value:
                    quoted_content = value[:2000]
                    break
            if quoted_content and content.strip() == quoted_content:
                content = ""
        mentions = data.get("mentions") or []
        at_me = event == "GROUP_AT_MESSAGE_CREATE"
        at_all = "<@all>" in content or any(
            str(mention.get("scope") or "") == "all" for mention in mentions
        )
        if not at_me:
            for mention in mentions:
                if mention.get("is_you"):
                    at_me = True
                    break
            if not at_me and self.bot_id:
                at_me = f"<@{self.bot_id}>" in content
        media: list[MediaAttachment] = []
        for attachment in data.get("attachments") or []:
            ctype = str(attachment.get("content_type") or "").lower()
            url = str(attachment.get("url") or attachment.get("file_url") or "")
            if not url:
                continue
            if ctype and ctype != "image" and not ctype.startswith("image/"):
                continue
            media.append(
                MediaAttachment(
                    url=url,
                    content_type=ctype or "image",
                    filename=str(attachment.get("filename") or ""),
                    kind="sticker" if "sticker" in ctype else "image",
                )
            )
        content = strip_mentions(content)
        if not content:
            content = self._attachment_placeholder(data)
        if not content and not media:
            return None
        ts = self._parse_time(data.get("timestamp"))
        role = str(author.get("member_role") or "member")
        nickname = str(author.get("member_nickname") or author.get("username") or "群友")
        user_id = str(author.get("member_openid") or author.get("id") or "")
        return ChatMessage(
            platform="qq_official",
            group_id=group_id,
            message_id=message_id,
            user_id=user_id,
            nickname=nickname[:40],
            content=content,
            timestamp=ts,
            quoted_content=quoted_content or None,
            is_bot=bool(author.get("bot")),
            is_at=bool(at_me),
            is_at_all=at_all,
            role=role,
            event_type=event,
            media=media,
            raw=data,
        )

    @staticmethod
    def _extract_content(data: dict[str, Any]) -> str:
        content = data.get("content")
        if isinstance(content, str) and content.strip():
            return content
        parts: list[str] = []
        for element in data.get("msg_elements") or []:
            value = element.get("content")
            if isinstance(value, str) and value.strip():
                parts.append(value)
        if parts:
            return "\n".join(parts)
        return ""

    @staticmethod
    def _attachment_placeholder(data: dict[str, Any]) -> str:
        attachments = data.get("attachments") or []
        if not attachments:
            return ""
        first = attachments[0]
        kind = str(first.get("content_type") or "")
        if kind == "image" or kind.startswith("image/"):
            return "[图片]"
        if kind == "voice":
            return "[语音]"
        if kind.startswith("video/"):
            return "[视频]"
        return f"[文件 {first.get('filename', '')}]".strip()

    @staticmethod
    def _parse_time(value: Any) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str) and value:
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
            except Exception:
                pass
        return time.time()

    # ------------------------------------------------------------------- sending
    async def send_markdown(
        self,
        group_id: str,
        content: str,
        reply_to: str | None = None,
        active: bool = False,
    ) -> SendResult:
        if active and group_id in self._active_disabled:
            return SendResult(False, active=True, error="群管理员关闭了主动消息")
        payload: dict[str, Any] = {
            "msg_type": 2,
            "markdown": {"content": content},
        }
        passive = bool(reply_to) and not active
        if passive:
            payload["msg_id"] = reply_to
            payload["msg_seq"] = self._next_seq(group_id, str(reply_to))
        try:
            data = await self._request("POST", f"/v2/groups/{group_id}/messages", json=payload)
            self.sent += 1
            return SendResult(True, active=not passive, message_id=str(data.get("id") or ""))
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
        if active and group_id in self._active_disabled:
            return SendResult(False, active=True, error="群管理员关闭了主动消息")
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            return SendResult(False, active=active, error=str(exc))
        if len(raw) > 5 * 1024 * 1024:
            return SendResult(False, active=active, error="图片超过 5MB 上传上限")
        try:
            upload = await self._request(
                "POST",
                f"/v2/groups/{group_id}/files",
                json={
                    "file_type": 1,
                    "file_name": Path(path).name,
                    "file_data": base64.b64encode(raw).decode("ascii"),
                    "srv_send_msg": False,
                },
            )
            file_info = str(upload.get("file_info") or "")
            if not file_info:
                return SendResult(False, active=active, error="上传未返回 file_info")
            payload: dict[str, Any] = {"msg_type": 7, "media": {"file_info": file_info}}
            passive = bool(reply_to) and not active
            if passive:
                payload["msg_id"] = reply_to
                payload["msg_seq"] = self._next_seq(group_id, str(reply_to))
            data = await self._request("POST", f"/v2/groups/{group_id}/messages", json=payload)
            self.sent += 1
            return SendResult(True, active=not passive, message_id=str(data.get("id") or ""))
        except Exception as exc:
            self.last_error = str(exc)
            return SendResult(False, active=active, error=str(exc))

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
        if active and group_id in self._active_disabled:
            return SendResult(False, active=True, error="群管理员关闭了主动消息")
        payload: dict[str, Any] = {"content": text, "msg_type": 0}
        passive = bool(reply_to) and not active
        if passive:
            payload["msg_id"] = reply_to
            payload["msg_seq"] = self._next_seq(group_id, str(reply_to))
        try:
            data = await self._request("POST", f"/v2/groups/{group_id}/messages", json=payload)
            self.sent += 1
            return SendResult(True, active=not passive, message_id=str(data.get("id") or ""))
        except OfficialAPIError as exc:
            self.last_error = str(exc)
            # Passive replies expire after 60 minutes.  Falling back to an
            # active message keeps the bot useful, when the group allowed it.
            if passive and group_id not in self._active_disabled:
                log.warning("被动回复失败，尝试主动消息: %s", exc)
                retry: dict[str, Any] = {"content": text, "msg_type": 0}
                try:
                    data = await self._request(
                        "POST", f"/v2/groups/{group_id}/messages", json=retry
                    )
                    self.sent += 1
                    return SendResult(True, active=True, message_id=str(data.get("id") or ""))
                except Exception as exc2:
                    self.last_error = str(exc2)
                    return SendResult(False, error=str(exc2))
            return SendResult(False, error=str(exc))
        except Exception as exc:
            self.last_error = str(exc)
            return SendResult(False, error=str(exc))

    def _next_seq(self, group_id: str, message_id: str) -> int:
        key = (group_id, message_id)
        seq = self._seqs.get(key, 0) + 1
        self._seqs[key] = seq
        self._seqs.move_to_end(key)
        while len(self._seqs) > 512:
            self._seqs.popitem(last=False)
        return seq

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if self.client is None or self.token is None:
            raise AdapterError("official adapter not started")
        for attempt in (0, 1):
            token = await self.token.get(force=attempt == 1)
            headers = {
                "Authorization": f"QQBot {token}",
                "X-Union-Appid": self.settings.qq_app_id,
                "Content-Type": "application/json",
            }
            response = await self.client.request(method, path, headers=headers, **kwargs)
            if response.status_code == 401 and attempt == 0:
                self.token.invalidate()
                continue
            try:
                data = response.json() if response.content else {}
            except Exception:
                data = {"raw": response.text[:500]}
            if response.status_code >= 400:
                raise OfficialAPIError(
                    response.status_code,
                    data.get("code", response.status_code),
                    str(data.get("message") or data.get("msg") or data),
                )
            return data if isinstance(data, dict) else {"data": data}
        raise AdapterError("unreachable")

    async def mute_member(self, group_id: str, user_id: str, seconds: int) -> SendResult:
        expire = (
            (datetime.now(timezone.utc) + timedelta(seconds=max(0, seconds)))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        payload = {
            "members": [
                {
                    "op": "add" if seconds > 0 else "del",
                    "member_openid": user_id,
                    "mute_expire_at": expire if seconds > 0 else "",
                }
            ]
        }
        try:
            await self._request(
                "POST", f"/v2/groups/{group_id}/restrict_chat_setting", json=payload
            )
            return SendResult(True)
        except OfficialAPIError as exc:
            self.last_error = str(exc)
            return SendResult(False, error=str(exc))
        except Exception as exc:
            self.last_error = str(exc)
            return SendResult(False, error=str(exc))

    async def set_active_enabled(self, group_id: str, enabled: bool) -> None:
        if enabled:
            self._active_disabled.discard(group_id)
        else:
            self._active_disabled.add(group_id)

    def stats(self) -> dict[str, object]:
        return {
            "adapter": self.name,
            "connected": self.connected,
            "bot_id": self.bot_id,
            "reconnects": self.reconnects,
            "sent": self.sent,
            "last_error": self.last_error,
            "last_event_age": round(time.time() - self.last_event_at, 1)
            if self.last_event_at
            else None,
        }
