"""Command line entry point: ``python -m serein_ai``."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from .config import Settings, describe_environment
from .llm.llama_server import find_server_binary
from .model_budget import ModelBudgetError, find_model_file, model_size_bytes
from .utils import configure_logging, fmt_bytes, get_logger

log = get_logger("main")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="serein",
        description="Serein AI - QQ 群聊天搭子（纯接入层，默认接 llama.cpp + Qwen3-14B）",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=["run", "demo", "doctor", "download-model", "llama-server", "speed"],
        help=(
            "run=启动机器人, demo=离线演示, doctor=环境自检, "
            "download-model=下载 GGUF, llama-server=前台运行 llama-server, speed=测速"
        ),
    )
    parser.add_argument("--config", help="额外的 .env 文件路径（可选）")
    parser.add_argument(
        "--model",
        help="本地 GGUF 文件/目录，或 Hugging Face repo id（配合 --model-file）",
    )
    parser.add_argument("--model-file", help="Hugging Face repo 中的 GGUF 文件名")
    parser.add_argument("--context", type=int, help="覆盖 LLM_CONTEXT_TOKENS")
    parser.add_argument(
        "--preset",
        help="模型预设: qwen3.8-27b-iq3s / qwen3.8-27b-iq3xxs / qwen3.8-27b-q2kxl / qwen3-14b-q5km / qwen3-14b-q4km / qwen3-14b-q6k / qwen3-8b-q8 / qwen3-4b-q4km / custom",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "llama", "openai", "custom", "mock"],
        help="覆盖 LLM_BACKEND",
    )
    parser.add_argument(
        "--adapter", choices=["official", "onebot", "api", "mock"], help="覆盖 QQ_ADAPTER"
    )
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        help="不托管 llama-server，仅连接 LLM_BASE_URL 上已有的服务",
    )
    return parser


def make_settings(args: argparse.Namespace) -> Settings:
    overrides: dict[str, object] = {}
    if args.preset:
        overrides["model_preset"] = args.preset
    if args.model:
        path = Path(args.model).expanduser()
        if path.exists():
            overrides["llm_model_path"] = str(path.resolve())
        else:
            overrides["model_preset"] = "custom"
            overrides["llm_model"] = args.model
    if args.model_file:
        overrides["model_preset"] = "custom"
        overrides["llm_model_file"] = args.model_file
    if args.context:
        overrides["llm_context_tokens"] = args.context
    if args.backend:
        overrides["llm_backend"] = args.backend
    if args.adapter:
        overrides["qq_adapter"] = args.adapter
    if args.no_autostart:
        overrides["llama_autostart"] = False
    if args.config:
        overrides["_env_file"] = args.config
    return Settings(**overrides)


async def _run(args: argparse.Namespace) -> None:
    settings = make_settings(args)
    configure_logging(settings.log_level)
    from .app import run_app

    await run_app(settings)


async def _server_ready(settings: Settings) -> bool:
    from .llm.llama_server import LlamaServerManager

    return await LlamaServerManager(settings).ready()


def doctor(settings: Settings) -> int:
    print("Serein AI 环境自检（纯接入层 / llama.cpp）")
    print("=" * 60)
    for key, value in describe_environment().items():
        if key == "memory_bytes":
            value = f"{value} ({fmt_bytes(float(value))})"
        if key == "free_disk_bytes":
            value = fmt_bytes(float(value))
        print(f"{key:18} {value}")
    print(f"{'adapter':18} {settings.qq_adapter}")
    print(
        f"{'mode':18} "
        + (f"pure chat (history={settings.pure_chat_history})" if settings.pure_chat else "full")
    )
    print(f"{'backend':18} {settings.choose_backend()}")
    print(f"{'preset':18} {settings.model_preset}  ({settings.model_preset_info.label})")
    print(f"{'repo':18} {settings.model_repo or '-'}")
    print(f"{'model path':18} {settings.resolved_model_path}")
    print(f"{'context':18} {settings.llm_context_tokens}")
    print(f"{'retrieval':18} {'on' if settings.retrieval_enabled else 'off (direct)'}")
    print(
        f"{'thinking':18} {'off' if not settings.llm_thinking else 'on'}"
        f" / server reasoning={settings.llama_reasoning}"
        f" budget={settings.llama_reasoning_budget}"
    )
    print(f"{'memory cap':18} {settings.model_memory_limit_gb:.1f}GiB")
    print(f"{'llama server':18} {settings.llama_server_root}")
    print(f"{'autostart':18} {settings.llama_autostart}")
    print(f"{'database':18} {settings.database_file}")
    print(f"{'persona':18} {settings.resolved_persona_path}")
    print(
        f"{'maintenance':18} "
        + (
            f"{settings.maintenance_windows} (提前 {settings.maintenance_lead_minutes} 分钟)"
            if settings.maintenance_enabled
            else "disabled"
        )
    )
    print("-" * 60)
    ok = True

    if settings.qq_adapter == "official" and not (settings.qq_app_id and settings.qq_app_secret):
        print("✗ 缺少 QQ_APP_ID / QQ_APP_SECRET")
        ok = False

    backend = settings.choose_backend()
    if settings.model_preset == "custom" and not (settings.model_repo and settings.model_filename):
        print("✗ MODEL_PRESET=custom 但缺少 LLM_MODEL / LLM_MODEL_FILE")
        ok = False
    model_path = find_model_file(settings.resolved_model_path)
    model_bytes = model_size_bytes(settings.resolved_model_path)
    if backend == "llama":
        binary = find_server_binary(settings.llama_server_bin)
        if binary:
            print(f"{'llama-server':18} {binary}")
        elif settings.llama_autostart:
            print(
                "✗ 找不到 llama-server；macOS 可 `brew install llama.cpp`，或设置 LLAMA_SERVER_BIN"
            )
            ok = False
        else:
            print(f"{'llama-server':18} 外部托管（不在本机检查）")
        try:
            running = asyncio.run(_server_ready(settings))
        except Exception:
            running = False
        print(f"{'server status':18} {'running' if running else 'not running'}")
        if not running and settings.llama_autostart:
            print("  （启动 run 时会自动拉起 llama-server）")

        if model_path is None:
            if settings.llama_auto_download and settings.model_repo:
                print(f"{'model file':18} 未下载；首次启动会从 {settings.model_repo} 下载")
            else:
                print(f"✗ 找不到 GGUF: {settings.resolved_model_path}")
                print("  先运行: make model")
                ok = False
        else:
            print(f"{'model file':18} {model_path} ({fmt_bytes(model_bytes)})")

        if (
            settings.maintenance_enabled
            and settings.maintenance_unload_model
            and not settings.llama_autostart
        ):
            print(
                "! 外部 llama-server 模式下，维护窗口只断开 HTTP 客户端，不会卸载模型；"
                "请用 systemd timer/launchd 停止服务，或设 LLAMA_AUTOSTART=true"
            )
        try:
            estimate = settings.model_budget(model_bytes=model_bytes or None)
            print(
                f"{'预算':18} model={fmt_bytes(estimate['model_bytes'])} "
                f"kv={fmt_bytes(estimate['kv_bytes'])} "
                f"overhead={fmt_bytes(estimate['overhead_bytes'])} "
                f"total={fmt_bytes(estimate['total_bytes'])} "
                f"limit={fmt_bytes(estimate['limit_bytes'])}"
            )
            print(f"{'headroom':18} {fmt_bytes(estimate['headroom_bytes'])}")
        except ModelBudgetError as exc:
            print(f"✗ {exc}")
            ok = False
        if model_path is None and settings.llama_auto_download:
            try:
                import huggingface_hub  # noqa: F401
            except Exception:
                print("✗ 缺少 huggingface_hub，无法自动下载；先 `pip install -e .`")
                ok = False
    elif backend == "mock":
        print("! 当前是 Mock 后端，仅用于离线演示/测试")
    else:
        print(f"{'model endpoint':18} {settings.llm_base_url}")

    print("=" * 60)
    print("✓ 自检通过" if ok else "✗ 存在问题，请按提示修复")
    return 0 if ok else 1


async def _download(settings: Settings) -> int:
    from .llm.llama_server import download_model

    path = await download_model(settings)
    size = path.stat().st_size
    print(f"完成: {path} ({fmt_bytes(size)})")
    try:
        estimate = settings.model_budget(model_bytes=size)
        print(f"预算: {fmt_bytes(estimate['total_bytes'])} / {fmt_bytes(estimate['limit_bytes'])}")
    except ModelBudgetError as exc:
        print(f"✗ {exc}")
        return 1
    return 0


async def _speed(settings: Settings) -> int:
    from .llm import GenerationOptions, create_backend

    backend = create_backend(settings)
    print(
        f"测速: preset={settings.model_preset} model={settings.llm_identifier} "
        f"ctx={settings.llm_context_tokens}"
    )
    await backend.start()
    try:
        prompt = "用三句话介绍一下猫咖，句子短一点。" * 3
        result = await backend.generate(
            [
                {"role": "system", "content": "你是群聊里的猫娘，回答简短。"},
                {"role": "user", "content": prompt},
            ],
            GenerationOptions(
                max_tokens=64,
                temperature=0.7,
                top_p=settings.llm_top_p,
                top_k=settings.llm_top_k,
                thinking=False,
                timeout=settings.llm_timeout_seconds,
            ),
        )
    finally:
        await backend.close()
    prompt_tps = result.meta.get("prompt_per_second") or 0
    gen_tps = result.meta.get("predicted_per_second") or 0
    print(f"prompt : {result.prompt_tokens} tok, {prompt_tps:.1f} tok/s")
    print(f"output : {result.completion_tokens} tok, {gen_tps:.1f} tok/s")
    print(f"latency: {result.latency_ms / 1000:.2f}s")
    print("text   :", result.text[:200].replace("\n", " "))
    return 0


async def _serve_llama(settings: Settings) -> int:
    from .llm.llama_server import build_server_command, ensure_model_file

    settings.ensure_dirs()
    model_path = await ensure_model_file(settings)
    size = model_size_bytes(model_path)
    try:
        estimate = settings.model_budget(model_bytes=size)
    except ModelBudgetError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    binary = find_server_binary(settings.llama_server_bin)
    if not binary:
        print(
            "✗ 找不到 llama-server；macOS 可 `brew install llama.cpp`，或设置 LLAMA_SERVER_BIN",
            file=sys.stderr,
        )
        return 1
    cmd = build_server_command(settings, model_path, binary=binary)
    print(
        f"启动 llama-server: {model_path.name} ({fmt_bytes(size)}), "
        f"ctx={settings.llm_context_tokens}, "
        f"KV={settings.llama_cache_type_k}/{settings.llama_cache_type_v}, "
        f"预算={fmt_bytes(estimate['total_bytes'])}/{fmt_bytes(estimate['limit_bytes'])}"
    )
    print("命令:", " ".join(cmd))
    try:
        os.execv(binary, cmd)
    except OSError as exc:
        print(f"✗ 无法启动 llama-server: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = make_settings(args)
    if args.command == "demo":
        from .demo import run_demo

        asyncio.run(run_demo(interactive=True))
        return 0
    if args.command == "doctor":
        return doctor(settings)
    if args.command == "download-model":
        try:
            return asyncio.run(_download(settings))
        except Exception as exc:
            print(f"✗ 下载失败: {exc}", file=sys.stderr)
            return 1
    if args.command == "llama-server":
        try:
            return asyncio.run(_serve_llama(settings))
        except Exception as exc:
            print(f"✗ 无法启动 llama-server: {exc}", file=sys.stderr)
            return 1
    if args.command == "speed":
        try:
            return asyncio.run(_speed(settings))
        except Exception as exc:
            print(f"✗ 测速失败: {exc}", file=sys.stderr)
            return 1
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        from .llm.base import LLMError

        configure_logging(settings.log_level)
        if isinstance(exc, LLMError):
            log.error("启动失败: %s", exc)
        else:
            log.exception("启动失败: %s", exc)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
