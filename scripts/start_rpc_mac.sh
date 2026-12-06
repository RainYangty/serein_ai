#!/usr/bin/env bash
# Start this Mac as a llama.cpp RPC worker (Metal) for cross-machine inference.
# The coordinator (laptop) must use the same llama.cpp build/protocol version.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

BIN="${LLAMA_RPC_BIN:-}"
if [[ -z "$BIN" ]]; then
  for candidate in \
    "$(command -v ggml-rpc-server 2>/dev/null || true)" \
    "$(command -v rpc-server 2>/dev/null || true)" \
    "$ROOT/vendor/llama-rpc/ggml-rpc-server" \
    "$ROOT/vendor/llama.cpp/build/bin/ggml-rpc-server" \
    "$ROOT/vendor/llama.cpp/build/bin/rpc-server"; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then BIN="$candidate"; break; fi
  done
fi
if [[ -z "$BIN" ]]; then
  cat >&2 <<'MSG'
找不到 ggml-rpc-server / rpc-server。
安装或构建 llama.cpp（需要 RPC + Metal）：
  git clone https://github.com/ggml-org/llama.cpp
  cmake -S llama.cpp -B llama.cpp/build -DCMAKE_BUILD_TYPE=Release \
        -DGGML_METAL=ON -DGGML_RPC=ON
  cmake --build llama.cpp/build -j
然后设置 LLAMA_RPC_BIN=/path/to/ggml-rpc-server。
MSG
  exit 1
fi

HOST="${RPC_HOST:-0.0.0.0}"
PORT="${RPC_PORT:-50052}"
DEVICE="${RPC_DEVICE:-MTL0}"
echo "RPC worker: $BIN  ${HOST}:${PORT}  device=${DEVICE}"
echo "确保防火墙只允许局域网访问，RPC 没有鉴权。"
exec "$BIN" -H "$HOST" -p "$PORT" -d "$DEVICE" "$@"
