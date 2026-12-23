#!/usr/bin/env bash
# build_deps_image.sh — 构建依赖底包镜像并冻结清单（DEPS 班，2026-12-16；J 定「测和装要统一」）。
# 只在「要升依赖」的班里跑。平时不跑：底包冻结在 <image_deps>:<冻结号>，三处构建（开发实例
# scripts/up.sh、测试台、出包线）都直接用它、都先过 scripts/deps_gate.py。
#   bash scripts/build_deps_image.sh <冻结号>       # 冻结号＝八位日期；同一天第二次起加 -2、-3
# 做三件事：
#   1) docker build Dockerfile.deps → 底包镜像。构建期要联网装包：走 host 网络、带本机出网代理
#      （地址见 PROXY）。代理参数必须带：带不带它命中的是两条不同的旧缓存链，装出来的版本不同。
#   2) 冻结清单到 deps/<冻结号>/（scripts/deps_gate.py record；目录已存在就拒绝）。
#   3) 已有上一版冻结时，打印新旧两份清单的差异（scripts/deps_gate.py diff）——抄进回执。
# 不做：不改 deps/BASE（切到新底包是下一步，过完全量十八把之后才切）、不动 8410 容器、
#      不 commit、不 push、不删任何旧镜像。底包名字取 product.json 的 image_deps（命名单一真源）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（scripts/product_info.py 读 product.json）
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi

FID="${1:-}"
if ! [[ "${FID}" =~ ^[0-9]{8}(-[0-9]+)?$ ]]; then
  echo "[deps] FAIL: 用法 bash scripts/build_deps_image.sh <冻结号>（八位日期，如 20261216；同一天第二次起 20261216-2），读到：${FID}" >&2
  exit 2
fi
if [ -e "$APP_DIR/deps/${FID}" ]; then
  echo "[deps] FAIL: $APP_DIR/deps/${FID} 已存在——一个冻结号只对应一套依赖，换一个新冻结号" >&2
  exit 2
fi
IMAGE="${PRODUCT_IMAGE_DEPS}:${FID}"
PROXY="${TAO_BUILD_PROXY:-http://127.0.0.1:1080}"   # 本机出网代理；换机器时用环境变量 TAO_BUILD_PROXY 覆盖

echo "[deps] 1/3 构建 $IMAGE（Dockerfile.deps；构建期带代理 $PROXY）$(date '+%F %T')"
docker build --network host \
  --build-arg "http_proxy=${PROXY}" --build-arg "https_proxy=${PROXY}" \
  -f "$APP_DIR/Dockerfile.deps" -t "$IMAGE" "$APP_DIR"

echo "[deps] 2/3 冻结清单到 $APP_DIR/deps/${FID}/"
python3 "$APP_DIR/scripts/deps_gate.py" record "$IMAGE" "$FID"

echo "[deps] 3/3 与上一版冻结清单比"
if [ -s "$APP_DIR/deps/BASE" ]; then
  python3 "$APP_DIR/scripts/deps_gate.py" diff "$FID"
else
  echo "[deps] 首次冻结：deps/BASE 还没有，没有上一版可比"
fi

echo "[deps] 完成：$IMAGE $(date '+%F %T')"
docker image inspect "$IMAGE" --format '{{.Id}} {{.Created}} {{.Size}}'
echo "[deps] 下一步（过完全量十八把之后才做）：把 deps/BASE 改成 $IMAGE"
