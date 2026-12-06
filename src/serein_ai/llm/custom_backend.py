"""Generic HTTP model backend.

Use this when your model service is not exactly OpenAI-compatible.  The
request is a JSON object with ``model``, ``messages``, ``max_tokens``,
``temperature``, ``top_p`` and ``stream=false``; ``CUSTOM_LLM_EXTRA_BODY`` is
merged in.  The reply is extracted from ``CUSTOM_LLM_RESPONSE_PATH``.

Example:

    LLM_BACKEND=custom
    CUSTOM_LLM_URL=http://127.0.0.1:8000/v1/chat
    CUSTOM_LLM_AUTH_HEADER=Authorization
    CUSTOM_LLM_AUTH_PREFIX=Bearer
    CUSTOM_LLM_API_KEY=...
    CUSTOM_LLM_RESPONSE_PATH=choices.0.message.content
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from ..utils import get_logger
from .base import GenerationOptions, GenerationResult, LLMBackend, LLMError

log = get_logger("llm.custom")


def _path_get(data: Any, path: str) -> Any:
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        else:
            return None
    return current


class CustomHTTPBackend(LLMBackend):
    name = "custom"

    def __init__(
        self,
        url: str,
        model: str,
        api_key: str = "",
        auth_header: str = "Authorization",
        auth_prefix: str = "Bearer",
        response_path: str = "choices.0.message.content",
        extra_body: str = "{}",
        timeout: float = 90.0,
    ) -> None:
        self.url = url
        self.model = model
        self.api_key = api_key
        self.auth_header = auth_header
        self.auth_prefix = auth_prefix
        self.response_path = response_path
        self.timeout = timeout
        try:
            extra = json.loads(extra_body or "{}")
        except json.JSONDecodeError as exc:
            raise LLMError(f"CUSTOM_LLM_EXTRA_BODY 不是合法 JSON: {exc}") from exc
        if not isinstance(extra, dict):
            raise LLMError("CUSTOM_LLM_EXTRA_BODY 必须是 JSON 对象")
        self.extra_body = extra
        self._client: httpx.AsyncClient | None = None
        self.last_latency_ms = 0.0

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key and self.auth_header:
            prefix = f"{self.auth_prefix} " if self.auth_prefix else ""
            headers[self.auth_header] = f"{prefix}{self.api_key}"
        return headers

    async def start(self) -> None:
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=10.0))
        log.info("自定义模型 API: POST %s (model=%s)", self.url, self.model)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def generate(
        self, messages: list[dict[str, str]], options: GenerationOptions
    ) -> GenerationResult:
        if self._client is None:
            raise LLMError("custom backend not started")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": options.max_tokens,
            "temperature": options.temperature,
            "top_p": options.top_p,
            "stream": False,
        }
        payload.update(self.extra_body)
        started = time.perf_counter()
        try:
            response = await self._client.post(
                self.url,
                json=payload,
                headers=self._headers(),
                timeout=httpx.Timeout(options.timeout, connect=10.0),
            )
        except httpx.HTTPError as exc:
            raise LLMError(f"自定义模型 API 请求失败: {exc}") from exc
        if response.status_code >= 400:
            raise LLMError(f"自定义模型 API HTTP {response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
        except Exception:
            text = response.text.strip()
            if text:
                self.last_latency_ms = (time.perf_counter() - started) * 1000
                return GenerationResult(text=text, latency_ms=self.last_latency_ms)
            raise LLMError("自定义模型 API 返回空内容") from None
        value = _path_get(data, self.response_path) if self.response_path else None
        if value is None:
            # Helpful fallbacks for common response shapes.
            for fallback in (
                "choices.0.message.content",
                "choices.0.text",
                "response",
                "output",
                "text",
                "data",
            ):
                value = _path_get(data, fallback)
                if value is not None:
                    break
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        text = "" if value is None else str(value)
        if not text.strip():
            raise LLMError(f"无法从响应中提取文本 (path={self.response_path}): {str(data)[:300]}")
        self.last_latency_ms = (time.perf_counter() - started) * 1000
        usage = data.get("usage", {}) if isinstance(data, dict) else {}
        return GenerationResult(
            text=text,
            prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage.get("completion_tokens", 0) or 0),
            latency_ms=self.last_latency_ms,
        )

    def stats(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "url": self.url,
            "model": self.model,
            "response_path": self.response_path,
            "last_latency_ms": round(self.last_latency_ms, 1),
        }
