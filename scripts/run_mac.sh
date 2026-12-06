#!/usr/bin/env bash
# Foreground launcher used by launchd. Set SEREIN_CAFFEINATE=1 to prevent sleep.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then
  echo "缺少 .venv，请先运行 bash scripts/install_macos.sh" >&2
  exit 1
fi
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "已创建 .env，请填写 QQ 凭据后重启。" >&2
fi
if [[ "${SEREIN_CAFFEINATE:-1}" == "1" ]] && command -v caffeinate >/dev/null 2>&1; then
  exec caffeinate -dimsu .venv/bin/python -m serein_ai run
fi
exec .venv/bin/python -m serein_ai run
