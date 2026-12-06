"""Supervision of an external ``llama-server`` process.

Serein AI does not implement inference.  When ``LLAMA_AUTOSTART=true`` this
module launches the upstream llama.cpp server, waits for its health endpoint,
and exposes it over the OpenAI-compatible ``/v1`` API.  When the server is
already running (or lives on another host) it is used as-is.

The 13 GiB model budget is enforced here *before* the process starts: the GGUF
file, the KV cache for the configured context and a conservative overhead
allowance must fit.  See :mod:`serein_ai.model_budget`.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..model_budget import ModelBudgetError, find_model_file, is_gguf, model_size_bytes
from ..utils import fmt_bytes, get_logger
from .base import LLMError

log = get_logger("llm.llama_server")


def build_server_command(
    settings: Settings,
    model_path: Path,
    *,
    binary: str | None = None,
) -> list[str]:
    """Build the upstream ``llama-server`` command line."""
    cmd = [
        binary or settings.llama_server_bin,
        "-m",
        str(model_path),
        "--host",
        settings.llama_server_host,
        "--port",
        str(settings.llama_server_port),
        "-c",
        str(settings.llm_context_tokens),
        "-ngl",
        str(settings.llama_gpu_layers),
        "-b",
        str(settings.llama_batch_size),
        "-ub",
        str(settings.llama_ubatch_size),
        "--parallel",
        str(settings.llama_parallel),
        "--cache-type-k",
        settings.llama_cache_type_k,
        "--cache-type-v",
        settings.llama_cache_type_v,
        # Qwen (and most modern chat models) ship a Jinja chat template.
        "--jinja",
    ]
    if settings.llama_flash_attn in {"on", "off"}:
        # Newer llama-server versions expect a value.  "auto" omits the flag
        # entirely, which is also compatible with older builds.
        cmd.extend(["-fa", settings.llama_flash_attn])
    if settings.llama_reasoning != "none":
        # Disable Qwen3-style thinking at the server level, in addition to the
        # per-request enable_thinking=false below.
        cmd.extend(["--reasoning", settings.llama_reasoning])
    if settings.llama_reasoning_budget >= 0:
        # 0 = end thinking immediately.  This covers chat templates that ignore
        # --reasoning or default to thinking-on.
        cmd.extend(["--reasoning-budget", str(settings.llama_reasoning_budget)])
    if not settings.llama_reasoning_preserve:
        # Do not carry reasoning traces across turns.
        cmd.append("--no-reasoning-preserve")
    if settings.llama_extra_args.strip():
        cmd.extend(shlex.split(settings.llama_extra_args))
    return cmd


def find_server_binary(name: str) -> str | None:
    """Resolve ``llama-server`` from PATH or an explicit path."""
    path = Path(name).expanduser()
    if len(path.parts) > 1:
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    return shutil.which(name)


def _tail(path: Path, limit: int = 4000) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            data = handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace").strip()


async def download_model(settings: Settings) -> Path:
    """Download the configured GGUF into ``LLM_MODEL_PATH``."""
    target = settings.resolved_model_path
    if find_model_file(target) is not None:
        return target
    if target.suffix.lower() != ".gguf":
        # LLM_MODEL_PATH may point at a directory (e.g. ./models).
        target = target / settings.model_filename
    if not settings.model_repo or not settings.model_filename:
        raise LLMError(
            "缺少模型：请设置 LLM_MODEL / LLM_MODEL_FILE（MODEL_PRESET=custom），"
            "或把 MODEL_PRESET 设为内置预设。"
        )
    try:
        from huggingface_hub import hf_hub_download
    except Exception as exc:  # pragma: no cover - depends on the environment
        raise LLMError(
            "缺少 huggingface_hub，无法自动下载 GGUF。请先 `pip install -e .` "
            "或手动下载模型后设置 LLM_MODEL_PATH。"
        ) from exc

    target.parent.mkdir(parents=True, exist_ok=True)
    log.info(
        "下载模型 %s / %s -> %s（约 %.1fGiB，可中断后重跑）",
        settings.model_repo,
        settings.model_filename,
        target.parent,
        settings.model_preset_info.size_gb,
    )
    downloaded = await asyncio.to_thread(
        hf_hub_download,
        repo_id=settings.model_repo,
        filename=settings.model_filename,
        local_dir=str(target.parent),
    )
    downloaded_path = Path(downloaded)
    if downloaded_path.resolve() != target.resolve():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(downloaded_path, target)
        except OSError:
            shutil.copyfile(downloaded_path, target)
        downloaded_path = target
    if not is_gguf(downloaded_path):
        raise LLMError(f"下载的文件不是有效的 GGUF: {downloaded_path}")
    log.info("模型已就绪: %s (%s)", downloaded_path, fmt_bytes(downloaded_path.stat().st_size))
    return downloaded_path


async def ensure_model_file(settings: Settings) -> Path:
    target = settings.resolved_model_path
    found = find_model_file(target)
    if found is not None:
        if not is_gguf(found):
            raise LLMError(f"{found} 不是 GGUF 文件（文件头不是 GGUF）")
        return found
    if target.exists() and target.is_file():
        raise LLMError(f"{target} 不是有效的 GGUF 文件")
    if settings.llama_auto_download:
        return await download_model(settings)
    raise LLMError(
        f"找不到 GGUF: {target}。请运行 `make model`，"
        "或设置 LLAMA_AUTO_DOWNLOAD=true 让程序首次启动时下载。"
    )


class LlamaServerManager:
    """Start/stop and describe the upstream llama.cpp server."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.process: asyncio.subprocess.Process | None = None
        self.managed = False
        self.model_path: Path | None = None
        self.estimate: dict[str, int] | None = None
        self.last_error = ""
        self.started_at = 0.0
        self._log_handle = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    def _http(self, timeout: float = 3.0) -> httpx.AsyncClient:
        headers: dict[str, str] = {}
        if self.settings.llm_api_key:
            headers["Authorization"] = f"Bearer {self.settings.llm_api_key}"
        return httpx.AsyncClient(
            base_url=self.settings.llama_server_root,
            timeout=httpx.Timeout(timeout, connect=2.0),
            headers=headers,
            trust_env=False,
        )

    async def ready(self) -> bool:
        try:
            async with self._http() as client:
                response = await client.get("/health")
                if response.status_code == 200:
                    return True
                if response.status_code == 404:
                    models = await client.get("/v1/models")
                    return models.status_code == 200
        except httpx.HTTPError:
            pass
        return False

    async def props(self) -> dict[str, Any]:
        try:
            async with self._http() as client:
                response = await client.get("/props")
                if response.status_code == 200:
                    data = response.json()
                    return data if isinstance(data, dict) else {}
        except (httpx.HTTPError, ValueError):
            pass
        return {}

    async def ensure_started(self) -> None:
        if await self.ready():
            if self.process is None:
                log.info("使用已在运行的外部 llama-server: %s", self.settings.llama_server_root)
            return
        if not self.settings.llama_autostart:
            raise LLMError(
                f"无法连接 llama-server {self.settings.llama_server_root}。"
                "请先启动它（make llama），或设置 LLAMA_AUTOSTART=true 让程序托管。"
            )
        if not self.settings.llama_server_is_local:
            raise LLMError(
                f"LLM_BASE_URL 指向远程主机 {self.settings.llama_server_host}，"
                "本程序不会在本地启动 llama-server。请在该主机上启动服务，"
                "或设置 LLAMA_AUTOSTART=false。"
            )
        await self._start()

    async def _start(self) -> None:
        self.model_path = await ensure_model_file(self.settings)
        size = model_size_bytes(self.model_path)
        try:
            self.estimate = self.settings.model_budget(model_bytes=size)
        except ModelBudgetError as exc:
            raise LLMError(str(exc)) from exc

        binary = find_server_binary(self.settings.llama_server_bin)
        if binary is None:
            raise LLMError(
                f"找不到 llama-server（{self.settings.llama_server_bin}）。"
                "macOS: `brew install llama.cpp`；其他平台请从 "
                "https://github.com/ggml-org/llama.cpp/releases 安装，"
                "或设置 LLAMA_SERVER_BIN 为可执行文件路径。"
            )

        log_path = self.settings.llama_server_log
        log_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = build_server_command(self.settings, self.model_path, binary=binary)
        log.info(
            "启动 llama-server: 模型=%s (%s), 上下文=%d, KV=%s/%s, 预算=%s/%s",
            self.model_path.name,
            fmt_bytes(size),
            self.settings.llm_context_tokens,
            self.settings.llama_cache_type_k,
            self.settings.llama_cache_type_v,
            fmt_bytes(self.estimate["total_bytes"]),
            fmt_bytes(self.estimate["limit_bytes"]),
        )
        log.info("llama-server 日志: %s", log_path)
        log.debug("命令: %s", " ".join(shlex.quote(part) for part in cmd))

        self._log_handle = log_path.open("ab")
        try:
            kwargs: dict[str, Any] = {}
            if os.name == "posix":
                kwargs["start_new_session"] = True
            self.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=self._log_handle,
                stderr=asyncio.subprocess.STDOUT,
                **kwargs,
            )
        finally:
            # The child owns the descriptor; the parent does not need it open.
            self._log_handle.close()
            self._log_handle = None
        self.managed = True
        self.started_at = time.time()
        await self._wait_ready(log_path)

    async def _wait_ready(self, log_path: Path) -> None:
        deadline = time.monotonic() + max(10.0, self.settings.llama_start_timeout_seconds)
        last_note = 0.0
        while time.monotonic() < deadline:
            if self.process is not None and self.process.returncode is not None:
                code = self.process.returncode
                self.process = None
                self.managed = False
                raise LLMError(
                    f"llama-server 启动失败（退出码 {code}）。日志 {log_path} 末尾:\n"
                    f"{_tail(log_path)}"
                )
            if await self.ready():
                log.info(
                    "llama-server 已就绪 (%s, pid=%s)",
                    self.settings.llama_server_root,
                    self.process.pid if self.process else "?",
                )
                return
            now = time.monotonic()
            if now - last_note > 10:
                last_note = now
                log.info("等待 llama-server 加载模型…（日志: %s）", log_path)
            await asyncio.sleep(0.5)
        await self.stop()
        raise LLMError(
            f"等待 llama-server 超时（{self.settings.llama_start_timeout_seconds:.0f}s）。"
            f"日志 {log_path} 末尾:\n{_tail(log_path)}"
        )

    async def stop(self) -> None:
        process = self.process
        self.process = None
        self.managed = False
        if process is None or process.returncode is not None:
            return
        log.info("停止托管的 llama-server (pid=%s)", process.pid)
        try:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                log.warning("llama-server 未在 15s 内退出，强制结束")
                process.kill()
                await process.wait()
        except ProcessLookupError:
            pass
        # Wait until the HTTP endpoint is gone, not just until the process
        # object is reaped.  This is the guarantee maintenance windows rely on.
        for _ in range(20):
            if not await self.ready():
                return
            await asyncio.sleep(0.25)
        log.warning(
            "停止 llama-server 后 %s 仍可访问；可能有另一个推理服务占用了该端口",
            self.settings.llama_server_root,
        )

    def stats(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "managed": self.managed,
            "running": self.running,
            "pid": self.process.pid if self.process else None,
            "base_url": self.settings.llama_server_root,
            "binary": self.settings.llama_server_bin,
            "model_path": str(self.model_path)
            if self.model_path
            else str(self.settings.resolved_model_path),
            "context_tokens": self.settings.llm_context_tokens,
            "cache_type_k": self.settings.llama_cache_type_k,
            "cache_type_v": self.settings.llama_cache_type_v,
            "last_error": self.last_error,
            "log_file": str(self.settings.llama_server_log),
        }
        if self.estimate is not None:
            data["estimate"] = {key: int(value) for key, value in self.estimate.items()}
        return data


__all__ = [
    "LlamaServerManager",
    "build_server_command",
    "download_model",
    "ensure_model_file",
    "find_server_binary",
]
