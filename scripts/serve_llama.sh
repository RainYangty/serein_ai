#!/usr/bin/env bash
# Foreground llama-server launcher (external-server mode).
# Serein AI normally auto-starts llama-server itself; use this when you want
# systemd/launchd to own the model process, then set LLAMA_AUTOSTART=false.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then
  echo "缺少 .venv，请先运行 bash scripts/install_macos.sh" >&2
  exit 1
fi
exec .venv/bin/python -m serein_ai llama-server "$@"
