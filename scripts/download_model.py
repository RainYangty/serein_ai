#!/usr/bin/env python3
"""Download the configured Qwen GGUF (or another llama.cpp model)."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from serein_ai.config import Settings  # noqa: E402
from serein_ai.model_budget import GIB, ModelBudgetError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--preset",
        default="",
        help="qwen3.8-27b-iq3s / qwen3.8-27b-iq3xxs / qwen3.8-27b-q2kxl / qwen3-14b-q5km / qwen3-14b-q4km / qwen3-14b-q6k / qwen3-8b-q8 / qwen3-4b-q4km / custom",
    )
    parser.add_argument("--repo", default="", help="Hugging Face repo id (custom)")
    parser.add_argument("--file", default="", help="GGUF filename inside the repo")
    parser.add_argument("--dest", default="", help="local GGUF path")
    args = parser.parse_args()

    overrides: dict[str, object] = {}
    if args.preset:
        overrides["model_preset"] = args.preset
    if args.repo:
        overrides["model_preset"] = "custom"
        overrides["llm_model"] = args.repo
    if args.file:
        overrides["llm_model_file"] = args.file
    if args.dest:
        overrides["llm_model_path"] = args.dest
    settings = Settings(**overrides)

    if not settings.model_repo:
        print("缺少 repo；用 --repo 指定，或选择一个内置 --preset。")
        return 1

    print(f"preset : {settings.model_preset} ({settings.model_preset_info.label})")
    print(f"repo   : {settings.model_repo}")
    print(f"file   : {settings.model_filename}")
    print(f"dest   : {settings.resolved_model_path}")
    print(
        f"预算   : 上限 {settings.model_memory_limit_gb:.1f}GiB，预计约 {settings.model_preset_info.size_gb:.1f}GiB 权重"
    )

    from serein_ai.llm.llama_server import download_model

    try:
        path = asyncio.run(download_model(settings))
    except Exception as exc:
        print(f"下载失败: {exc}", file=sys.stderr)
        return 1
    size = path.stat().st_size
    print(f"完成: {path} ({size / GIB:.2f}GiB)")
    try:
        estimate = settings.model_budget(model_bytes=size)
    except ModelBudgetError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    print(
        f"预算: 权重 {estimate['model_bytes'] / GIB:.2f}GiB + "
        f"KV {estimate['kv_bytes'] / GIB:.2f}GiB + "
        f"开销 {estimate['overhead_bytes'] / GIB:.2f}GiB = "
        f"{estimate['total_bytes'] / GIB:.2f}GiB / "
        f"{estimate['limit_bytes'] / GIB:.1f}GiB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
