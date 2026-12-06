"""llama.cpp backend.

This is the default inference integration: Serein AI sends OpenAI-compatible
chat completions to ``llama-server`` and never loads weights itself.  The
server may be started by us (``LLAMA_AUTOSTART=true``) or run independently.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from ..config import Settings
from ..utils import get_logger
from .base import GenerationOptions, GenerationResult, LLMBackend, LLMError
from .llama_server import LlamaServerManager

log = get_logger("llm.llama_cpp")


class LlamaCppBackend(LLMBackend):
    name = "llama.cpp"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.server = LlamaServerManager(settings)
        self.base_url = settings.llm_base_url.rstrip("/")
        self.model = settings.llm_openai_model or settings.llm_identifier
        self.timeout = settings.llm_timeout_seconds
        self.props: dict[str, Any] = {}
        self.last_latency_ms = 0.0
        self.last_tokens = 0
        self.last_reasoning_chars = 0
        self.last_prompt_tokens = 0
        self.last_completion_tokens = 0
        self.last_prompt_tps = 0.0
        self.last_generation_tps = 0.0
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        await self.server.ensure_started()
        headers: dict[str, str] = {}
        if self.settings.llm_api_key:
            headers["Authorization"] = f"Bearer {self.settings.llm_api_key}"
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout, connect=10.0),
            headers=headers,
            trust_env=False,
        )
        try:
            self.props = await self.server.props()
            n_ctx = self._props_context()
            if n_ctx and n_ctx < self.settings.llm_context_tokens:
                log.warning(
                    "llama-server 报告的上下文是 %d，低于配置的 %d；"
                    "请检查 llama-server 的 -c 参数。",
                    n_ctx,
                    self.settings.llm_context_tokens,
                )
            log.info(
                "llama.cpp 后端就绪: %s (model=%s, n_ctx=%s)",
                self.base_url,
                self.props.get("model_path") or self.model,
                n_ctx or self.settings.llm_context_tokens,
            )
        except Exception:
            await self.close()
            raise

    def _props_context(self) -> int:
        for key in ("n_ctx", "default_generation_settings"):
            value = self.props.get(key)
            if key == "n_ctx" and isinstance(value, int):
                return value
            if key == "default_generation_settings" and isinstance(value, dict):
                nested = value.get("n_ctx")
                if isinstance(nested, int):
                    return nested
        return 0

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await self.server.stop()

    async def _post(self, payload: dict[str, Any], timeout: httpx.Timeout) -> httpx.Response:
        if self._client is None:
            raise LLMError("llama.cpp backend not started")
        try:
            response = await self._client.post("/chat/completions", json=payload, timeout=timeout)
            if (
                response.status_code == 400
                and "chat_template_kwargs" in payload
                and "chat_template_kwargs" in response.text.lower()
            ):
                # Do not retry with thinking potentially enabled.  A server that
                # rejects this field is too old to guarantee a non-thinking
                # reply; fail closed instead of leaking reasoning to the group.
                raise LLMError(
                    "llama-server 不支持关闭 thinking 的 chat_template_kwargs。"
                    "请升级 llama.cpp（需要 --jinja 与 enable_thinking 支持），"
                    "或设置 LLAMA_REASONING=off 由服务端关闭思考后重试。"
                )
            return response
        except httpx.HTTPError as exc:
            raise LLMError(
                f"无法连接 llama-server {self.base_url}: {exc}. "
                "请确认 llama-server 仍在运行（日志见 data/llama-server.log）。"
            ) from exc

    async def generate(
        self, messages: list[dict[str, str]], options: GenerationOptions
    ) -> GenerationResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": options.max_tokens,
            "temperature": options.temperature,
            "top_p": options.top_p,
            "stream": False,
            # llama.cpp extension: reuse the KV prefix between group messages.
            "cache_prompt": True,
        }
        if options.top_k > 0:
            payload["top_k"] = options.top_k
        # Always disable thinking, even if a caller passes thinking=True.
        payload["chat_template_kwargs"] = {"enable_thinking": False}

        started = time.perf_counter()
        response = await self._post(
            payload,
            httpx.Timeout(options.timeout, connect=10.0),
        )
        if response.status_code >= 400:
            detail = response.text[:500]
            if "context" in detail.lower() and (
                "exceed" in detail.lower() or "overflow" in detail.lower()
            ):
                raise LLMError(
                    f"prompt 超出 llama-server 上下文（{self.settings.llm_context_tokens} tokens）："
                    f"{detail}. 请降低 HISTORY_LIMIT 或提高 LLM_CONTEXT_TOKENS。"
                )
            raise LLMError(f"llama-server HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice.get("message") or {}
            # Never surface reasoning_content as a group reply.  Thinking is
            # disabled by LLAMA_REASONING=off and enable_thinking=false; if a
            # server still returns only reasoning, the engine falls back.
            reasoning = message.get("reasoning_content") or ""
            self.last_reasoning_chars = len(str(reasoning))
            text = message.get("content") or ""
            usage = data.get("usage") or {}
            timings = data.get("timings") or {}
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError(f"无法解析 llama-server 响应: {response.text[:300]}") from exc

        prompt_tokens = int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0)
        completion_tokens = int(usage.get("completion_tokens") or timings.get("predicted_n") or 0)
        self.last_latency_ms = (time.perf_counter() - started) * 1000
        self.last_tokens = completion_tokens
        self.last_prompt_tokens = prompt_tokens
        self.last_completion_tokens = completion_tokens
        details = (data.get("usage") or {}).get("prompt_tokens_details") or {}
        meta: dict[str, Any] = {
            "finish_reason": choice.get("finish_reason"),
            "cached_tokens": int(details.get("cached_tokens") or 0),
        }
        if timings:
            meta["prompt_ms"] = round(float(timings.get("prompt_ms") or 0), 1)
            meta["predicted_ms"] = round(float(timings.get("predicted_ms") or 0), 1)
            meta["prompt_per_second"] = round(float(timings.get("prompt_per_second") or 0), 1)
            meta["predicted_per_second"] = round(float(timings.get("predicted_per_second") or 0), 1)
            self.last_prompt_tps = float(meta["prompt_per_second"])
            self.last_generation_tps = float(meta["predicted_per_second"])
        return GenerationResult(
            text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=self.last_latency_ms,
            meta=meta,
        )

    def stats(self) -> dict[str, Any]:
        ctx = self._props_context()
        server_stats = self.server.stats()
        return {
            "backend": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "model_path": self.props.get("model_path") or server_stats.get("model_path"),
            "context_tokens": ctx or self.settings.llm_context_tokens,
            "last_latency_ms": round(self.last_latency_ms, 1),
            "last_tokens": self.last_tokens,
            "last_prompt_tokens": self.last_prompt_tokens,
            "last_completion_tokens": self.last_completion_tokens,
            "last_prompt_tps": round(self.last_prompt_tps, 1),
            "last_generation_tps": round(self.last_generation_tps, 1),
            "kv_cache": {
                "k": self.settings.llama_cache_type_k,
                "v": self.settings.llama_cache_type_v,
            },
            "thinking": False,
            "reasoning": self.settings.llama_reasoning,
            "reasoning_budget": self.settings.llama_reasoning_budget,
            "reasoning_preserve": self.settings.llama_reasoning_preserve,
            "last_reasoning_chars": self.last_reasoning_chars,
            "server": server_stats,
        }


__all__ = ["LlamaCppBackend"]
