"""LLM integrations and a small serialized service wrapper.

Every backend is an *access layer* over an HTTP model service.  The default is
``llama.cpp``: :class:`LlamaCppBackend` talks to ``llama-server`` and can start
it as a child process.  ``openai`` targets any OpenAI-compatible server,
``custom`` targets an arbitrary JSON API, and ``mock`` is for tests/demo.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

from ..config import Settings
from ..utils import get_logger
from .base import BusyError, GenerationOptions, GenerationResult, LLMBackend, LLMError
from .custom_backend import CustomHTTPBackend
from .llama_cpp import LlamaCppBackend
from .mock import MockBackend
from .openai_backend import OpenAIBackend

log = get_logger("llm")


def create_backend(settings: Settings) -> LLMBackend:
    name = settings.choose_backend()
    if name == "llama":
        return LlamaCppBackend(settings)
    if name == "openai":
        return OpenAIBackend(
            base_url=settings.llm_base_url,
            model=settings.llm_openai_model,
            api_key=settings.llm_api_key,
            timeout=settings.llm_timeout_seconds,
        )
    if name == "custom":
        return CustomHTTPBackend(
            url=settings.custom_llm_url,
            model=settings.custom_llm_model,
            api_key=settings.custom_llm_api_key,
            auth_header=settings.custom_llm_auth_header,
            auth_prefix=settings.custom_llm_auth_prefix,
            response_path=settings.custom_llm_response_path,
            extra_body=settings.custom_llm_extra_body,
            timeout=settings.llm_timeout_seconds,
        )
    log.warning("使用 Mock LLM 后端；生产环境请配置 LLM_BACKEND=llama 并启动 llama-server")
    return MockBackend()


class LLMService:
    """One-model-at-a-time scheduler with optional low-priority shedding."""

    def __init__(self, backend: LLMBackend, concurrency: int = 1) -> None:
        self.backend = backend
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._lock = asyncio.Lock()
        self._latencies: deque[float] = deque(maxlen=50)
        self.started_at: float | None = None

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def start(self) -> None:
        await self.backend.start()
        self.started_at = time.time()
        log.info("速度日志已开启：每次生成后会输出 `速度 | ... | 输出 ... tok/s`")

    async def close(self) -> None:
        await self.backend.close()

    async def chat(
        self,
        messages: list[dict[str, str]],
        options: GenerationOptions | None = None,
        low_priority: bool = False,
    ) -> GenerationResult:
        options = options or GenerationOptions()
        # Hard guarantee: the bot never asks for reasoning output.
        options.thinking = False
        if low_priority and self.busy:
            raise BusyError("model busy; low-priority request skipped")
        async with self._semaphore:
            if low_priority and self.busy:
                raise BusyError("model busy; low-priority request skipped")
            async with self._lock:
                started = time.perf_counter()
                try:
                    result = await self.backend.generate(messages, options)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if isinstance(exc, LLMError):
                        raise
                    raise LLMError(str(exc)) from exc
                latency_ms = (time.perf_counter() - started) * 1000
                self._latencies.append(latency_ms)
                prompt_tps = result.meta.get("prompt_per_second") or 0
                prompt_ms = result.meta.get("prompt_ms") or 0
                gen_tps = result.meta.get("predicted_per_second") or 0
                prompt_label = f"prompt {result.prompt_tokens} tok"
                if prompt_ms >= 500 and prompt_tps:
                    prompt_label += f" (@{prompt_tps:.0f} tok/s)"
                log.info(
                    "速度 | %s | 输出 %d tok (@%.1f tok/s) | 总 %.2fs",
                    prompt_label,
                    result.completion_tokens,
                    gen_tps,
                    latency_ms / 1000,
                )
                return result

    def stats(self) -> dict[str, Any]:
        data = self.backend.stats()
        data.update(
            {
                "busy": self.busy,
                "avg_latency_ms": round(sum(self._latencies) / len(self._latencies), 1)
                if self._latencies
                else None,
                "requests": len(self._latencies),
                "uptime_seconds": round(time.time() - self.started_at, 1) if self.started_at else 0,
            }
        )
        return data


__all__ = [
    "BusyError",
    "GenerationOptions",
    "GenerationResult",
    "LLMBackend",
    "LLMError",
    "LLMService",
    "create_backend",
]
