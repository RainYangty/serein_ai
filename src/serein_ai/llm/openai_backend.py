"""OpenAI-compatible HTTP backend.

Works with llama.cpp's ``llama-server``, LM Studio, Ollama's OpenAI bridge,
vLLM, or a remote endpoint.  Use this instead of the ``llama`` backend when the
server is NOT llama-server (the ``llama`` backend adds health probes, managed
process lifecycle and the 13 GiB budget preflight).
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from .base import GenerationOptions, GenerationResult, LLMBackend, LLMError


class OpenAIBackend(LLMBackend):
    name = "openai"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "local",
        timeout: float = 90.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self.last_latency_ms = 0.0

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout, connect=10.0),
            headers={"Authorization": f"Bearer {self.api_key}"},
            trust_env=False,
        )
        try:
            response = await self._client.get("/models")
            response.raise_for_status()
        except Exception as exc:
            raise LLMError(
                f"无法连接 OpenAI-compatible 服务 {self.base_url}: {exc}. "
                "请确认 llama-server / LM Studio / vLLM 已启动。"
            ) from exc

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def generate(
        self, messages: list[dict[str, str]], options: GenerationOptions
    ) -> GenerationResult:
        if self._client is None:
            raise LLMError("backend not started")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": options.max_tokens,
            "temperature": options.temperature,
            "top_p": options.top_p,
            "stream": False,
        }
        # Always disable thinking; never forward reasoning to a group chat.
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        started = time.perf_counter()
        try:
            response = await self._client.post(
                "/chat/completions",
                json=payload,
                timeout=httpx.Timeout(options.timeout, connect=10.0),
            )
            if (
                response.status_code == 400
                and "chat_template_kwargs" in payload
                and "chat_template_kwargs" in response.text.lower()
            ):
                raise LLMError(
                    "模型服务不支持关闭 thinking 的 chat_template_kwargs；"
                    "请升级服务端，或在服务端关闭 reasoning 后重试。"
                )
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM 请求失败: {exc}") from exc
        if response.status_code >= 400:
            raise LLMError(f"LLM HTTP {response.status_code}: {response.text[:300]}")
        data = response.json()
        try:
            choice = data["choices"][0]
            message = choice.get("message") or {}
            # Do not forward reasoning_content to a group chat.
            text = message.get("content") or ""
            usage = data.get("usage") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"无法解析 LLM 响应: {str(data)[:300]}") from exc
        self.last_latency_ms = (time.perf_counter() - started) * 1000
        return GenerationResult(
            text=text,
            prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage.get("completion_tokens", 0) or 0),
            latency_ms=self.last_latency_ms,
        )

    def stats(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "last_latency_ms": round(self.last_latency_ms, 1),
        }
