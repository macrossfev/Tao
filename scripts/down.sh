#!/usr/bin/env bash
# 宿主侧一键停止并清理沙箱容器
# 护门（RENAME-2b，2026-12-15，RENAME-2a 事故的直接教训）：不带 --yes 不删任何东西——
# 只打印用法并退出；本脚本不解析其他参数，任何别的参数都不放行。
set -euo pipefail
if [ "${1:-}" != "--yes" ]; then
  echo "用法：bash scripts/down.sh --yes    # 删除产品开发容器（不带 --yes 不执行任何删除）"
  exit 2
fi
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
export PATH="/data/desks/_runtime/bin:$PATH"
export DOCKER_HOST=unix:///run/docker-pilot.sock
docker rm -f "$PRODUCT_SLUG"
echo "[down] $PRODUCT_SLUG 已移除"
