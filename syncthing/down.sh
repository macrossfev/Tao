#!/usr/bin/env bash
# syncthing-studio 停止脚本：移除容器，配置全部保留，重新 up.sh 即恢复
set -euo pipefail
export PATH="/data/desks/_runtime/bin:$PATH"
export DOCKER_HOST=unix:///run/docker-pilot.sock

if docker rm -f syncthing-studio >/dev/null 2>&1; then
  echo "[down] 容器 syncthing-studio 已移除"
else
  echo "[down] 容器 syncthing-studio 本就不在运行"
fi
echo "[down] 配置保留在 /root/share/NTD/tao/syncthing/config/（设备 ID、文件夹、API Key 均不丢失）；GUI 口令仍在 /run/syncthing-studio.env；重新运行 up.sh 即恢复"
