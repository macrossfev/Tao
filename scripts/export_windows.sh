#!/usr/bin/env bash
# export_windows.sh — 组装 Windows 文件夹版安装包（README 三十四节，线 B）。
#   bash scripts/export_windows.sh             导出产品镜像并组包 → dist/Tao-windows-legacy-<VERSION>/
#   bash scripts/export_windows.sh --dry-run   只把将执行的 docker 命令打印到屏幕，不建目录、不写任何文件
#   bash scripts/export_windows.sh --no-image  只组包文本文件，不导出镜像与 SHA256SUMS（服务器上自测组包用）
# 前置：产品镜像须已存在——没有就先跑 bash scripts/build_product.sh；
#       前置件安装包（Docker Desktop 与 WSL）须已取回——没有就先跑 bash scripts/fetch_prereq.sh。
# Windows 侧从未实测（本机没有 Windows）；装完请按 使用说明.txt 末尾的试装记录表回问题。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
# docker-pilot 通道照 run_product.sh——但只在 pilot socket 存在的本机生效，
# Windows/Docker Desktop 等无 /run/docker-pilot.sock 的环境保持默认 docker 通道。
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi

VERSION="$(cat "$APP_DIR/VERSION")"
# VERSION 要拼进 rm -rf 的目标路径，先验形状（X.Y.Z，三段纯数字点隔开）再动手。
if ! [[ "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "[windows] FAIL: VERSION 不是「三段数字用点隔开」的形状（读到：${VERSION}），拒绝组包。请先把仓库 VERSION 文件改成 X.Y.Z 再跑本脚本。" >&2
  exit 2
fi
IMAGE="${PRODUCT_IMAGE_PRODUCT_LEGACY}:${VERSION}"
PKG_NAME="${PRODUCT_DIST_DIR_LEGACY_DOCKER}-${VERSION}"
PKG_ROOT="${APP_DIR}/dist/${PKG_NAME}"
WIN_SRC="${APP_DIR}/windows"
TAR_REL="image/${PRODUCT_IMAGE_PRODUCT_LEGACY}-${VERSION}.tar.gz"
TAR_ABS="${PKG_ROOT}/${TAR_REL}"

DRY_RUN=0
NO_IMAGE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run)  DRY_RUN=1 ;;
    --no-image) NO_IMAGE=1 ;;
    *) echo "[windows] 未知参数：$arg（支持 --dry-run / --no-image）" >&2; exit 2 ;;
  esac
done

die() { echo "[windows] FAIL: $*" >&2; exit 1; }

echo "[windows] 1/6 检查源文件"
for f in install.bat start.bat stop.bat uninstall.bat studio.ps1 使用说明.txt; do
  [ -f "${WIN_SRC}/${f}" ] || die "缺源文件 windows/${f}"
done
placeholder_count="$(grep -o '__VERSION__' "${WIN_SRC}/studio.ps1" | wc -l)"
if [ "${placeholder_count}" -ne 1 ]; then
  die "windows/studio.ps1 里 __VERSION__ 应恰好出现 1 次，实际 ${placeholder_count} 次"
fi

if [ "${DRY_RUN}" = "1" ]; then
  echo "[windows] --dry-run：将执行的 docker 命令如下（未执行、未建目录、未写任何文件）"
  echo "docker save ${IMAGE} | gzip -1 > ${TAR_ABS}"
  exit 0
fi

echo "[windows] 2/6 检查前置件安装包（Docker Desktop 与 WSL）"
# 用 python 读 windows/prereq/manifest.json：取 filename／size／sha256，
# 逐个核文件在不在、字节数对不对、sha256 对不对；有一个不对就不组包。
PREREQ_LIST="$(python3 - "${WIN_SRC}/prereq/manifest.json" <<'PYEOF'
import hashlib
import json
import os
import sys

manifest_path = sys.argv[1]
prereq_dir = os.path.dirname(manifest_path)


def bail(msg):
    sys.stderr.write(msg + "\n")
    sys.exit(1)


if not os.path.isfile(manifest_path):
    bail("windows/prereq/manifest.json 不在：前置件安装包未就绪，先跑 bash scripts/fetch_prereq.sh")
try:
    with open(manifest_path, encoding="utf-8") as f:
        items = json.load(f)
except Exception as e:
    bail("windows/prereq/manifest.json 读不了：%s（先跑 bash scripts/fetch_prereq.sh）" % e)
if not isinstance(items, list) or not items:
    bail("windows/prereq/manifest.json 不是非空的清单数组（先跑 bash scripts/fetch_prereq.sh）")

bad = False
for item in items:
    if not isinstance(item, dict):
        bail("windows/prereq/manifest.json 里有一项不是对象")
    name = item.get("filename")
    if not name:
        bail("windows/prereq/manifest.json 里有一项没有 filename")
    path = os.path.join(prereq_dir, name)
    if not os.path.isfile(path):
        sys.stderr.write("前置件安装包缺失：windows/prereq/%s（先跑 bash scripts/fetch_prereq.sh）\n" % name)
        bad = True
        continue
    size = os.path.getsize(path)
    want_size = item.get("size")
    if want_size is not None and size != want_size:
        sys.stderr.write("前置件字节数不符：windows/prereq/%s（清单 %s，实际 %s）\n" % (name, want_size, size))
        bad = True
        continue
    want_sha = (item.get("sha256") or "").lower()
    if not want_sha:
        sys.stderr.write("windows/prereq/manifest.json 里 %s 没有 sha256\n" % name)
        bad = True
        continue
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    actual = h.hexdigest()
    if actual != want_sha:
        sys.stderr.write("前置件 sha256 不符：windows/prereq/%s（清单 %s，实际 %s）\n" % (name, want_sha, actual))
        bad = True
        continue
    print("%s\t%s" % (name, actual))
if bad:
    sys.exit(1)
PYEOF
)" || die "前置件安装包未就绪或校验不过：请先跑 bash scripts/fetch_prereq.sh（详情见上面几行）"

PREREQ_NAMES=()
PREREQ_REL=()
# 按文件名排序（Docker Desktop 在前、WSL 在后），SHA256SUMS 的行序才稳定。
while IFS=$'\t' read -r p_name p_sha; do
  [ -n "${p_name}" ] || continue
  PREREQ_NAMES+=("${p_name}")
  PREREQ_REL+=("prereq/${p_name}")
done <<< "$(printf '%s\n' "${PREREQ_LIST}" | LC_ALL=C sort)"
if [ "${#PREREQ_NAMES[@]}" -eq 0 ]; then
  die "前置件清单是空的：请先跑 bash scripts/fetch_prereq.sh"
fi

if [ "${NO_IMAGE}" = "0" ]; then
  echo "[windows] 3/6 检查产品镜像 ${IMAGE}"
  if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
    echo "先跑 bash scripts/build_product.sh" >&2
    exit 2
  fi
else
  echo "[windows] 3/6 跳过镜像检查（--no-image）"
fi

echo "[windows] 4/6 准备输出目录"
rm -rf "${PKG_ROOT}"
mkdir -p "${PKG_ROOT}/image"

echo "[windows] 5/6 组装包内文本文件"
cp "${WIN_SRC}/install.bat" "${WIN_SRC}/start.bat" "${WIN_SRC}/stop.bat" \
   "${WIN_SRC}/uninstall.bat" "${PKG_ROOT}/"
cp "${WIN_SRC}/使用说明.txt" "${PKG_ROOT}/"
sed -e 's/__VERSION__/'"${VERSION}"'/g' \
       -e "s/__PRODUCT_IMAGE__/${PRODUCT_IMAGE_PRODUCT_LEGACY}/g" \
       -e "s/__VOLUME_PREFIX__/${PRODUCT_VOLUME_PREFIX}/g" \
       -e "s/__SLUG__/${PRODUCT_SLUG}/g" \
       "${WIN_SRC}/studio.ps1" > "${PKG_ROOT}/studio.ps1"
if grep -q '__VERSION__\|__PRODUCT_IMAGE__\|__VOLUME_PREFIX__\|__SLUG__' "${PKG_ROOT}/studio.ps1"; then
  die "替换后 studio.ps1 里仍留有占位符（不该发生，检查源文件占位符写法）"
fi
if [ "${NO_IMAGE}" = "0" ]; then
  mkdir -p "${PKG_ROOT}/prereq"
  for p_name in "${PREREQ_NAMES[@]}"; do
    cp "${WIN_SRC}/prereq/${p_name}" "${PKG_ROOT}/prereq/${p_name}"
  done
  echo "       前置件安装包 ${#PREREQ_NAMES[@]} 个已拷进 prereq/。"
else
  echo "       --no-image：不拷 prereq/。"
fi

if [ "${NO_IMAGE}" = "1" ]; then
  echo "[windows] 6/6 跳过镜像导出与 SHA256SUMS（--no-image）"
else
  echo "[windows] 6/6 导出镜像（docker save | gzip -1，几分钟）"
  if ! docker save "${IMAGE}" | gzip -1 > "${TAR_ABS}"; then
    rm -f "${TAR_ABS}"
    die "导出镜像失败：已删掉半截的镜像包 ${TAR_ABS}，处理完原因再重跑本脚本"
  fi
  # SHA256SUMS 三行：镜像包一行、前置件安装包各一行（相对路径 prereq/<文件名>）。
  (cd "${PKG_ROOT}" && {
    sha256sum "${TAR_REL}"
    for p_rel in "${PREREQ_REL[@]}"; do
      sha256sum "$p_rel"
    done
  } > SHA256SUMS)
fi

echo "[windows] 完成：${PKG_ROOT}"
if [ "${NO_IMAGE}" = "0" ]; then
  tar_bytes="$(wc -c < "${TAR_ABS}")"
  echo "[windows] 镜像包：${TAR_REL}（${tar_bytes} 字节）"
  cat "${PKG_ROOT}/SHA256SUMS"
fi
echo "[windows] Windows 侧未验，按使用说明末尾的试装记录表回问题。"
