#!/usr/bin/env bash
# One-shot installer for an Apple Silicon Mac (Mac mini included).
# Serein AI is an access layer: llama.cpp runs the model, not this process.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "找不到 python3，请先安装 Python 3.10+（推荐 Homebrew: brew install python@3.12）" >&2
  exit 1
fi
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("需要 Python 3.10 或更高版本")
print(f"使用 Python {sys.version.split()[0]}")
PY

VENV_PY="$ROOT/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "创建/修复虚拟环境: $ROOT/.venv"
  rm -rf "$ROOT/.venv"
  "$PYTHON_BIN" -m venv "$ROOT/.venv"
fi

PIP_CACHE_DIR="$ROOT/.pip-cache" "$VENV_PY" -m pip install -U pip setuptools wheel
PIP_CACHE_DIR="$ROOT/.pip-cache" "$VENV_PY" -m pip install -e '.[server]'

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "已创建 .env；请填入 QQ_APP_ID / QQ_APP_SECRET。"
fi

if ! command -v llama-server >/dev/null 2>&1; then
  echo
  echo "⚠ 未找到 llama-server。安装方式任选其一："
  echo "    brew install llama.cpp"
  echo "    curl -LsSf https://llama.app/install.sh | sh   # 安装 llama 命令行"
  echo "  或从 https://github.com/ggml-org/llama.cpp/releases 下载后设置 LLAMA_SERVER_BIN。"
fi

if [[ "${SKIP_MODEL:-0}" != "1" ]]; then
  echo
  echo "下载默认模型 Qwen3-8B Q8_0（约 8.1GiB，可中断后重跑）…"
  HF_HOME="$ROOT/.hf-cache" HF_HUB_DISABLE_XET=1 \
    "$VENV_PY" -m serein_ai download-model || {
      echo "模型下载失败，可稍后手动运行: make model" >&2
    }
fi

echo
"$VENV_PY" -m serein_ai doctor || true
echo
echo "安装完成。"
echo "  1. 编辑 .env 填入 QQ 凭据"
echo "  2. make run   # 自动拉起 llama-server + 连接 QQ/API"
echo "  离线体验：make demo"
echo "  开机自启：bash scripts/install_launchd.sh"
