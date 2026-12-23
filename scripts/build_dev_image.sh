#!/usr/bin/env bash
# build_dev_image.sh — 开发镜像的唯一构建入口（DEPS-2a 班，2026-12-16；J 定「测和装要统一」）。
# 开发实例（scripts/up.sh）、队长测试台、出包线要开发镜像，都从这里建，不各自 docker build。
# 用法：
#     bash scripts/build_dev_image.sh                       # 标签＝<image_dev>:<VERSION>（product.json＋VERSION）
#     bash scripts/build_dev_image.sh <仓库:标签>            # 指定标签（测试台传测试 tag）
#     bash scripts/build_dev_image.sh <仓库:标签> --no-cache
# 做三件事：
#   1) 读底包镜像名（deps/BASE，一行）并过依赖闸：scripts/deps_gate.py check <底包>——依赖配方被改过、
#      或底包里的清单与冻结清单对不上，就停在这一步（退出 1），不往下建。
#   2) docker build：FROM 底包再拷源码（仓库根 Dockerfile，DEPS_BASE 由本脚本传）。构建期不联网
#      （--network none）、不带代理——源码层只有 COPY／chmod／ln，用不着网；依赖不许在这一步重装。
#   3) 建成后对成品再过一次闸：成品里的依赖清单与冻结清单逐行相同才算建成。
# --no-cache：各步全部重做（仍然 FROM 底包，底包层不动）。用在「基底镜像比源码旧」而源码其实没改内容
#   （只动过文件时间）的时候——全走缓存的镜像 created 沿用旧缓存链的时刻，那道检查只看 created。
#   scripts/build_product.sh、scripts/build_product_tao.sh 遇到这一步被拦会自己加 --no-cache 重建一次（DEPS-3a），
#   一般不用手敲。
# 退出码：0 建成；1 依赖闸不过（建前或建后）；其余非 0＝用法或环境错（deps/BASE 缺、底包镜像不在本机、
#   标签形状不对＝2；docker build 自己失败＝它的退出码）。
# 不做：不动 8410 容器、不 commit、不 push、不删任何镜像。底包名字取 product.json 的 image_deps（经 deps_gate.py）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（scripts/product_info.py 读 product.json）
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi

fail() { echo "[dev-image] FAIL: $*" >&2; exit 2; }

TAG=""; NOCACHE=""
for a in "$@"; do
  case "$a" in
    --no-cache) NOCACHE=1;;
    -*) fail "不认识的参数：$a（只认 <仓库:标签> 与 --no-cache）";;
    *) [ -z "$TAG" ] || fail "标签只能给一个（读到：$TAG 与 $a）"; TAG="$a";;
  esac
done
[ -n "$TAG" ] || TAG="${PRODUCT_IMAGE_DEV}:$(cat "$APP_DIR/VERSION")"
# 「仓库:标签」的形状（仓库名小写、可带斜杠；标签不带斜杠）——不给标签等于每次覆盖 latest，不要
[[ "$TAG" =~ ^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] \
  || fail "标签要写成「仓库:标签」（如 <image_dev>:<VERSION>），读到：$TAG"

BASE="$(python3 "$APP_DIR/scripts/deps_gate.py" current)" || fail "读不到底包镜像名（原因见上一行）"
docker image inspect "$BASE" >/dev/null 2>&1 \
  || fail "底包镜像 $BASE 不在本机——按 Dockerfile.deps 头注释先把它建回来，本脚本不替你拉取"

echo "[dev-image] 1/3 依赖闸：底包 $BASE $(date '+%F %T')"
python3 "$APP_DIR/scripts/deps_gate.py" check "$BASE" \
  || { echo "[dev-image] 停：底包没过依赖闸（退出码 $?）——依赖配方改了就另立班升依赖，不在这里绕" >&2; exit 1; }

echo "[dev-image] 2/3 构建 $TAG（FROM $BASE＋源码；构建期不联网、不带代理）$(date '+%F %T')"
NC=(); [ -n "$NOCACHE" ] && NC=(--no-cache)
docker build --network none "${NC[@]}" \
  --build-arg "DEPS_BASE=${BASE}" \
  -f "$APP_DIR/Dockerfile" -t "$TAG" "$APP_DIR"

echo "[dev-image] 3/3 依赖闸：成品 $TAG $(date '+%F %T')"
python3 "$APP_DIR/scripts/deps_gate.py" check "$TAG" \
  || { echo "[dev-image] FAIL: 成品没过依赖闸（退出码 $?）——源码层动了依赖，停下排查" >&2; exit 1; }

echo "[dev-image] 完成：$TAG $(date '+%F %T')"
docker image inspect "$TAG" --format '{{.Id}} {{.Created}} {{.Size}}'
