#!/usr/bin/env bash
# export_windows_wsl.sh — 组装 Windows 纯 WSL2 版安装包（README 四十.34.3）。
#   bash scripts/export_windows_wsl.sh
#     交叉编译 windows-wsl/ 三个无黑框 exe ＋ 导出产品镜像 rootfs（docker create + export | gzip -1）
#     ＋ 拷随包 WSL msi ＋ 组包 → dist/Tao-windows-wsl-legacy-<VERSION>/
# 前置：
#   1. 产品镜像 tao-product-legacy:<VERSION> 已含 wsl_start.sh 与 env 兜底的 entrypoint.sh
#      ——没有就先 bash scripts/up.sh && bash scripts/build_product.sh；
#   2. windows/prereq/wsl.3.0.5.0.x64.msi 已取回；
#   3. 本机有 go 1.26+（交叉编译零外部依赖）。
# 本包不含 Docker Desktop——WSL2 版零依赖 Docker（README 四十.34.1）；现有 Docker 版
# scripts/export_windows.sh 与 windows/studio.ps1 不受影响、原样保留。
# Windows 侧从未实测（本机没有 Windows）；装完请按使用说明回问题。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
# docker-pilot 通道照 export_windows.sh——只在 pilot socket 存在的本机生效
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi

VERSION="$(cat "$APP_DIR/VERSION")"
if ! [[ "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "[wsl-pkg] FAIL: VERSION 不是「三段数字用点隔开」的形状（读到：${VERSION}），拒绝组包。" >&2
  exit 2
fi
IMAGE="${PRODUCT_IMAGE_PRODUCT_LEGACY}:${VERSION}"
PKG_NAME="${PRODUCT_DIST_DIR_LEGACY_WSL}-${VERSION}"
PKG_ROOT="${APP_DIR}/dist/${PKG_NAME}"
WSL_SRC="${APP_DIR}/windows-wsl"
MSI_SRC="${APP_DIR}/windows/prereq/wsl.3.0.5.0.x64.msi"
MSI_NAME="wsl.3.0.5.0.x64.msi"
ROOTFS_REL="rootfs/${PRODUCT_ROOTFS_PREFIX_LEGACY}-${VERSION}.tar.gz"
BUILD_DIR="$(mktemp -d /tmp/wsl-pkg-build.XXXXXX)"
trap 'rm -rf "${BUILD_DIR}"' EXIT

die() { echo "[wsl-pkg] FAIL: $*" >&2; exit 1; }

command -v go >/dev/null 2>&1 || die "本机没有 go（交叉编译需要 go 1.26+）"
[ -f "${WSL_SRC}/go.mod" ] || die "缺 ${WSL_SRC}/go.mod"
[ -f "${WSL_SRC}/使用说明.txt" ] || die "缺 ${WSL_SRC}/使用说明.txt"
[ -f "${MSI_SRC}" ] || die "缺 ${MSI_SRC}（WSL 离线安装包；先按 fetch_prereq 口径取回）"

echo "[wsl-pkg] 1/5 交叉编译四个无黑框 exe（GOOS=windows GOARCH=amd64，-H windowsgui；W-WSL-3 拆分安装/启动）"
for mode in install main stop uninstall; do
  case "${mode}" in
    install)   out="${PRODUCT_EXE_PREFIX}-安装.exe" ;;
    main)      out="${PRODUCT_EXE_PREFIX}.exe" ;;
    stop)      out="${PRODUCT_EXE_PREFIX}-停止.exe" ;;
    uninstall) out="${PRODUCT_EXE_PREFIX}-卸载.exe" ;;
  esac
  ( cd "${WSL_SRC}" && GOOS=windows GOARCH=amd64 CGO_ENABLED=0 \
    go build -trimpath \
    -ldflags "-s -w -H windowsgui -X main.buildMode=${mode}" \
    -o "${BUILD_DIR}/${out}" . ) \
    || die "交叉编译 ${out} 失败"
done

echo "[wsl-pkg] 2/5 检查产品镜像 ${IMAGE}"
if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
  echo "先跑 bash scripts/up.sh && bash scripts/build_product.sh（确保 wsl_start.sh 与 env 兜底已进镜像）" >&2
  exit 2
fi

echo "[wsl-pkg] 3/5 准备包目录 ${PKG_ROOT}"
rm -rf "${PKG_ROOT}"
mkdir -p "${PKG_ROOT}/rootfs" "${PKG_ROOT}/prereq"

echo "[wsl-pkg] 4/5 导出 rootfs（docker create + export | gzip -1，几分钟）"
CNAME="wsl-pkg-probe"
docker rm -f "${CNAME}" >/dev/null 2>&1 || true
docker create --name "${CNAME}" "${IMAGE}" >/dev/null
if ! docker export "${CNAME}" | gzip -1 > "${PKG_ROOT}/${ROOTFS_REL}"; then
  rm -f "${PKG_ROOT}/${ROOTFS_REL}"
  docker rm -f "${CNAME}" >/dev/null 2>&1 || true
  die "导出 rootfs 失败：已删掉半截的 ${ROOTFS_REL}，处理完原因再重跑本脚本"
fi
docker rm -f "${CNAME}" >/dev/null

echo "[wsl-pkg] 5/5 组装包内文件与 SHA256SUMS"
cp "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}-安装.exe" "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}.exe" "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}-停止.exe" "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}-卸载.exe" "${PKG_ROOT}/"
cp "${MSI_SRC}" "${PKG_ROOT}/prereq/${MSI_NAME}"
sed "s/__VERSION__/${VERSION}/g" "${WSL_SRC}/使用说明.txt" > "${PKG_ROOT}/使用说明.txt"
if grep -q '__VERSION__' "${PKG_ROOT}/使用说明.txt"; then
  die "替换后使用说明里仍有 __VERSION__（不该发生，检查源文件占位符写法）"
fi
# 本包零依赖 Docker：包内不允许出现 Docker Desktop 安装包（README 四十.34.1）
if [ -e "${PKG_ROOT}/prereq/Docker Desktop Installer.exe" ]; then
  die "包内混入 Docker Desktop 安装包（prereq/ 只应有 ${MSI_NAME}）"
fi
( cd "${PKG_ROOT}" && {
    sha256sum "${PRODUCT_EXE_PREFIX}-安装.exe" "${PRODUCT_EXE_PREFIX}.exe" "${PRODUCT_EXE_PREFIX}-停止.exe" "${PRODUCT_EXE_PREFIX}-卸载.exe"
    sha256sum "${ROOTFS_REL}" "prereq/${MSI_NAME}"
  } > SHA256SUMS )

echo "[wsl-pkg] 完成：${PKG_ROOT}"
ls -l "${PKG_ROOT}"
echo "rootfs 包：${ROOTFS_REL}（$(wc -c < "${PKG_ROOT}/${ROOTFS_REL}") 字节）"
cat "${PKG_ROOT}/SHA256SUMS"
echo "[wsl-pkg] Windows 侧未验，按使用说明回问题。"
