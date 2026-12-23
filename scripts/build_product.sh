#!/usr/bin/env bash
# build_product.sh — 构建自包含产品镜像（README 二十八 2 小节；docker-pilot 通道写法照 up.sh）：
#   依赖闸 → 暂存 8 项资产到 .product/context（scripts/product_assets.py）→
#   docker build 出 tao-product-legacy:<VERSION>（基底＝tao:<VERSION>）→ 成品再过一次依赖闸。
# DEPS-2a（2026-12-16，J 定「测和装要统一」）：基底＝开发镜像，只从 scripts/build_dev_image.sh 建（它先过
#   依赖闸、从依赖底包出发）；基底不在本机时本脚本直接用它建，不再提示去跑 up.sh（那一跑会删开发容器、
#   重写凭据文件）。本脚本只往基底上叠打包资产、不动依赖——所以建前（基底）、建后（成品）各过一次
#   scripts/deps_gate.py。
# DEPS-3a（2026-12-16）：基底比源码旧被拦时不再让使用者手敲——自己先普通重建一次（源码真改了内容，这一步
#   就换上新代码）；仍被拦（源码只动过文件时间、全缓存命中的镜像 created 沿用旧缓存链的时刻）再强制重建
#   一次；还被拦才停（退出码 2）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
export PATH="/data/desks/_runtime/bin:$PATH"
export DOCKER_HOST=unix:///run/docker-pilot.sock

VERSION="$(cat "$APP_DIR/VERSION")"
BASE_IMAGE="${PRODUCT_IMAGE_DEV}:${VERSION}"
PRODUCT_IMAGE="${PRODUCT_IMAGE_PRODUCT_LEGACY}:${VERSION}"
CONTEXT="$APP_DIR/.product/context"

echo "[product] 1/3 依赖闸：基底镜像 $BASE_IMAGE"
if ! docker image inspect "$BASE_IMAGE" >/dev/null 2>&1; then
  echo "[product] 基底镜像 $BASE_IMAGE 不在本机，用 scripts/build_dev_image.sh 建"
  bash "$APP_DIR/scripts/build_dev_image.sh" "$BASE_IMAGE"
fi
python3 "$APP_DIR/scripts/deps_gate.py" check "$BASE_IMAGE" \
  || { echo "[product] FAIL: 基底镜像没过依赖闸（退出码 $?）"; exit 1; }

# K5：基底镜像比源码旧就拦下——产品镜像会带着旧代码（第 25 班首次产品回归
# 404 就是基底早于修正、修正只活在挂载里）。
# 被拦不让使用者手敲（DEPS-3a）：自己先普通重建一次、仍被拦再强制重建一次，还被拦才停。
stale_check() {
  python3 "$APP_DIR/scripts/product_assets.py" stale-check \
    --base-created "$(date -d "$(docker image inspect -f '{{.Created}}' "$BASE_IMAGE")" +%s)"
}
echo "[product] 1b/3 检查基底镜像是否比源码旧"
if ! stale_check; then
  echo "[product] 基底比源码旧：先重建一次（scripts/build_dev_image.sh ${BASE_IMAGE}）$(date '+%F %T')"
  bash "$APP_DIR/scripts/build_dev_image.sh" "$BASE_IMAGE"
  if ! stale_check; then
    echo "[product] 仍被拦（源码只动过文件时间）：强制重建一次（scripts/build_dev_image.sh ${BASE_IMAGE} --no-cache）$(date '+%F %T')"
    bash "$APP_DIR/scripts/build_dev_image.sh" "$BASE_IMAGE" --no-cache
    stale_check || { echo "[product] FAIL: 强制重建后基底仍比源码旧——停下排查（源码里是不是有文件的修改时间在未来）" >&2; exit 2; }
  fi
fi

echo "[product] 2/3 暂存 8 项资产到 $CONTEXT"
python3 "$APP_DIR/scripts/product_assets.py" stage --context "$CONTEXT"

echo "[product] 3/3 构建 $PRODUCT_IMAGE（上下文 $CONTEXT）"
docker build --network host \
  --build-arg "BASE=${BASE_IMAGE}" \
  -f "$CONTEXT/Dockerfile.product" \
  -t "$PRODUCT_IMAGE" \
  "$CONTEXT"

echo "[product] 3b/3 依赖闸：成品 $PRODUCT_IMAGE"
python3 "$APP_DIR/scripts/deps_gate.py" check "$PRODUCT_IMAGE" \
  || { echo "[product] FAIL: 成品镜像没过依赖闸（退出码 $?）"; exit 1; }

echo "[product] 完成：$PRODUCT_IMAGE"
docker images "$PRODUCT_IMAGE"
