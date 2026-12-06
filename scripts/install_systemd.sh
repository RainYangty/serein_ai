#!/usr/bin/env bash
# Install a systemd unit for Linux. Runs llama-server as a child by default;
# set LLAMA_AUTOSTART=false if systemd owns the model server separately.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT=/etc/systemd/system/serein.service
if [[ $EUID -ne 0 ]]; then
  echo "请用 sudo 运行: sudo bash scripts/install_systemd.sh" >&2
  exit 1
fi
sed -e "s#__PROJECT__#$ROOT#g" -e "s#__USER__#${SUDO_USER:-$USER}#g" \
  "$ROOT/deploy/systemd/serein.service" > "$UNIT"
systemctl daemon-reload
systemctl enable --now serein
echo "已安装: $UNIT"
echo "日志: journalctl -u serein -f"
