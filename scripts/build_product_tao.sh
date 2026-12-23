#!/usr/bin/env bash
# build_product_tao.sh — 纯净 Tao 产品镜像的构建线（DEPS-2b 班，2026-12-16；J 定「测和装要统一」）。
# 此前这一线只有 Dockerfile.product.tao 头注释里一条手敲命令；现在收成脚本，与开发镜像、测试台走同一条依赖线：
#   1) 建开发镜像：scripts/build_dev_image.sh（先过依赖闸、从冻结的依赖底包出发拷源码、建完再过闸）；
#   2) 查基底不比源码旧：scripts/product_assets.py stale-check（基底带着旧代码就拦下，与 build_product.sh 同一道）；
#      被拦时自动强制重建一次再查（全缓存命中的镜像 created 沿用旧缓存链的时刻，会比刚落稿的源码
#      文件时间早——DEPS-2b 班实测），不让使用者手敲（DEPS-3a，2026-12-16）；
#   3) 暂存 Tao 纯净版的 5 项资产到 .product/context：scripts/product_assets.py stage --tao
#      （「原始状态包」，2026-12-17：不带班子的五样——共享技能库、子代理、cc-continuity、人格目录、ntd-avatars）；
#   4) docker build 出纯净产品镜像（仓库根 Dockerfile.product.tao，基底＝刚建的开发镜像；
#      构建期不联网——只拷资产、不装东西）；
#   5) 成品过依赖闸：scripts/deps_gate.py check。
# 用法：bash scripts/build_product_tao.sh [开发镜像标签] [产品镜像标签]
#   两个标签都可省；省了＝<image_dev>:<VERSION> 与 <image_product>:<VERSION>（正式出包就用缺省）。
#   测试或演练时传临时标签，不碰正式标签。
# 之后出包：bash scripts/export_windows_wsl_tao.sh（它开头也过一道依赖闸）。
# 退出码：0 建成；1 成品没过依赖闸；2 用法或环境错（标签形状不对、强制重建后基底仍比源码旧、暂存失败）；其余＝内层脚本自己的退出码。
# 不做：不动开发容器、不 commit、不 push、不删任何镜像、不出包。名字一律取 product.json（scripts/product_env.sh）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（scripts/product_info.py 读 product.json）
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi

fail() { echo "[product-tao] FAIL: $*" >&2; exit 2; }

[ "$#" -le 2 ] || fail "最多给两个标签（开发镜像、产品镜像），读到 $# 个参数"
VERSION="$(cat "$APP_DIR/VERSION")"
DEV_TAG="${1:-${PRODUCT_IMAGE_DEV}:${VERSION}}"
PROD_TAG="${2:-${PRODUCT_IMAGE_PRODUCT}:${VERSION}}"
for t in "$DEV_TAG" "$PROD_TAG"; do
  [[ "$t" =~ ^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] \
    || fail "标签要写成「仓库:标签」（如 <image_product>:<VERSION>），读到：$t"
done
CONTEXT="$APP_DIR/.product/context"

echo "[product-tao] 1/5 建开发镜像 $DEV_TAG（scripts/build_dev_image.sh）$(date '+%F %T')"
bash "$APP_DIR/scripts/build_dev_image.sh" "$DEV_TAG"

# 被拦不让使用者手敲（DEPS-3a）：上一步刚从当前源码建完，基底被拦多半是全缓存命中——镜像 created
# 沿用旧缓存链的时刻，比刚落稿的源码文件时间早（DEPS-2b 班实测）。自动强制重建一次再查。
stale_check() {
  python3 "$APP_DIR/scripts/product_assets.py" stale-check \
    --base-created "$(date -d "$(docker image inspect -f '{{.Created}}' "$DEV_TAG")" +%s)"
}
echo "[product-tao] 2/5 检查基底镜像是否比源码旧"
if ! stale_check; then
  echo "[product-tao] 基底被拦：强制重建一次再查（scripts/build_dev_image.sh ${DEV_TAG} --no-cache）$(date '+%F %T')"
  bash "$APP_DIR/scripts/build_dev_image.sh" "$DEV_TAG" --no-cache
  stale_check || { echo "[product-tao] FAIL: 强制重建后基底仍比源码旧——停下排查（源码里是不是有文件的修改时间在未来）" >&2; exit 2; }
fi

echo "[product-tao] 3/5 暂存资产到 $CONTEXT $(date '+%F %T')"
python3 "$APP_DIR/scripts/product_assets.py" stage --context "$CONTEXT" --tao

echo "[product-tao] 4/5 构建 $PROD_TAG（Dockerfile.product.tao；基底 $DEV_TAG；构建期不联网）$(date '+%F %T')"
docker build --network none \
  --build-arg "BASE=${DEV_TAG}" \
  -f "$APP_DIR/Dockerfile.product.tao" \
  -t "$PROD_TAG" \
  "$CONTEXT"

echo "[product-tao] 5/5 依赖闸：成品 $PROD_TAG $(date '+%F %T')"
python3 "$APP_DIR/scripts/deps_gate.py" check "$PROD_TAG" \
  || { echo "[product-tao] FAIL: 成品没过依赖闸（退出码 $?）——停下排查" >&2; exit 1; }

echo "[product-tao] 完成：$PROD_TAG $(date '+%F %T')"
docker image inspect "$PROD_TAG" --format '{{.Id}} {{.Created}} {{.Size}}'
