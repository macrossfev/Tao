#!/usr/bin/env bash
# run_product.sh — 产品模式启动／停止（README 二十八 2 小节第 3、4 条）。
#   bash scripts/run_product.sh up            起产品容器（4 个数据目标，零宿主代码挂载）
#   bash scripts/run_product.sh down [--purge]  停并删容器；--purge 连数据卷一起删
#             （STUDIO_SHARE 是目录时 /share 只解除挂载、不删目录，也不删 share 卷）
#   DRY_RUN=1 时只把将执行的 docker 命令逐条打印到 stdout、退出 0、不执行。
#
# 可覆盖项：
#   STUDIO_NAME           容器名      默认 tao-product
#   STUDIO_NETWORK        host|port   默认 port（Docker Desktop 形态；服务器验证用 host）
#   STUDIO_PORT           端口        默认 8410——宿主侧端口，容器内固定 8410（entrypoint 写死）
#   STUDIO_BIND_HOST      发布地址    默认 127.0.0.1——端口只发布到本机回环（README 三十四.2）；
#                                     显式置空（STUDIO_BIND_HOST=）回旧行为，发布到所有网卡
#   STUDIO_VOLUME_PREFIX  卷前缀      默认 tao
#   STUDIO_SHARE          目录        有值则 /share 挂该目录，否则用命名卷 <前缀>-share
#   STUDIO_ENV_FILE       env 文件    有值则 --env-file（凭据；不 cat 不打印内容）
#   STUDIO_AUTH_REQUIRED   登录门禁    默认 0＝不设登录口令（本地版，端口只发布到本机回环；ZT 2026-12-06 定）；置 1 要配合 STUDIO_ENV_FILE 里的 STUDIO_ADMIN_PASSWORD；把端口发布到所有网卡（STUDIO_BIND_HOST 置空）时请置 1
#   STUDIO_IMAGE          镜像        默认 tao-product:<VERSION>
#
# 红线：固定 --cap-drop ALL --security-opt no-new-privileges:true，永不 --privileged。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
# docker-pilot 通道照 up.sh——但只在 pilot socket 存在的本机生效，
# Windows/Docker Desktop 等无 /run/docker-pilot.sock 的环境保持默认 docker 通道。
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi
VERSION="$(cat "$APP_DIR/VERSION")"

STUDIO_NAME="${STUDIO_NAME:-$PRODUCT_IMAGE_PRODUCT_LEGACY}"
STUDIO_NETWORK="${STUDIO_NETWORK:-port}"
STUDIO_PORT="${STUDIO_PORT:-8410}"
STUDIO_VOLUME_PREFIX="${STUDIO_VOLUME_PREFIX:-$PRODUCT_VOLUME_PREFIX}"
STUDIO_IMAGE="${STUDIO_IMAGE:-$PRODUCT_IMAGE_PRODUCT_LEGACY:${VERSION}}"
STUDIO_SHARE="${STUDIO_SHARE:-}"
STUDIO_ENV_FILE="${STUDIO_ENV_FILE:-}"
STUDIO_AUTH_REQUIRED="${STUDIO_AUTH_REQUIRED:-0}"
DRY_RUN="${DRY_RUN:-0}"

VOL_SHARE="${STUDIO_VOLUME_PREFIX}-share"
VOL_RUNTIME="${STUDIO_VOLUME_PREFIX}-runtime"
VOL_DATA="${STUDIO_VOLUME_PREFIX}-data"
VOL_WORKSPACE="${STUDIO_VOLUME_PREFIX}-workspace"

usage() { grep -E '^#   (bash|DRY_RUN)' "$0" | sed 's/^# *//' >&2; exit 2; }
run()          { if [ "$DRY_RUN" = "1" ]; then echo "$*"; else "$@"; fi; }
run_ignoring() { if [ "$DRY_RUN" = "1" ]; then echo "$*"; else "$@" >/dev/null 2>&1 || true; fi; }

cmd_up() {
  run_ignoring docker rm -f "$STUDIO_NAME"

  args=(docker run -d --name "$STUDIO_NAME")
  if [ "$STUDIO_NETWORK" = "host" ]; then
    args+=(--network host)
  else
    # 端口只发布到本机回环（README 三十四.2）；STUDIO_BIND_HOST 显式置空回旧行为（所有网卡）
    bind="${STUDIO_BIND_HOST-127.0.0.1}"
    if [ -n "$bind" ]; then
      args+=(-p "$bind:${STUDIO_PORT}:8410")
    else
      args+=(-p "${STUDIO_PORT}:8410")
    fi
  fi
  args+=(--cap-drop ALL --security-opt no-new-privileges:true -e TZ=Asia/Shanghai -e "STUDIO_AUTH_REQUIRED=${STUDIO_AUTH_REQUIRED}")
  if [ -n "$STUDIO_ENV_FILE" ]; then
    args+=(--env-file "$STUDIO_ENV_FILE")
  fi
  if [ -n "$STUDIO_SHARE" ]; then
    args+=(-v "$STUDIO_SHARE:/share")
  else
    args+=(-v "$VOL_SHARE:/share")
  fi
  args+=(-v "$VOL_RUNTIME:/app/runtime" -v "$VOL_DATA:/app/data" -v "$VOL_WORKSPACE:/app/workspace")
  args+=("$STUDIO_IMAGE")
  run "${args[@]}"

  [ "$DRY_RUN" = "1" ] && exit 0

  echo "[product] 轮询 http://127.0.0.1:${STUDIO_PORT}/api/health（最长 120 秒）"
  for i in $(seq 1 120); do
    code="$(curl -s -o /tmp/run-product-health.json -w '%{http_code}' --noproxy '*' \
      "http://127.0.0.1:${STUDIO_PORT}/api/health" || true)"
    if [ "$code" = "200" ] || [ "$code" = "401" ]; then
      echo "[product] OK: 产品容器已就绪 http://127.0.0.1:${STUDIO_PORT}（/api/health -> $code）"
      cat /tmp/run-product-health.json; echo
      exit 0
    fi
    sleep 1
  done
  echo "[product] FAIL: 120 秒内 /api/health 未就绪，最近日志："
  docker logs --tail 40 "$STUDIO_NAME" || true
  exit 1
}

cmd_down() {
  purge=0
  if [ "${1:-}" = "--purge" ]; then purge=1; fi

  run_ignoring docker rm -f "$STUDIO_NAME"
  if [ "$purge" = "1" ]; then
    # /share 用目录挂载时没有 share 卷，也不删那个目录（只解除挂载）
    vols=("$VOL_RUNTIME" "$VOL_DATA" "$VOL_WORKSPACE")
    [ -z "$STUDIO_SHARE" ] && vols+=("$VOL_SHARE")
    for v in "${vols[@]}"; do
      run_ignoring docker volume rm "$v"
    done
  fi
  [ "$DRY_RUN" = "1" ] && exit 0
  if [ "$purge" = "1" ]; then
    echo "[product] 已停 $STUDIO_NAME（含数据卷）"
  else
    echo "[product] 已停 $STUDIO_NAME"
  fi
}

case "${1:-}" in
  up)   cmd_up ;;
  down) shift || true; cmd_down "$@" ;;
  *)    usage ;;
esac
