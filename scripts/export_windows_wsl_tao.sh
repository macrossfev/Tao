#!/usr/bin/env bash
# export_windows_wsl_tao.sh — 纯净 Tao 版 Windows WSL2 安装包（T-RUST-4 班，2026-12-13 J 令
# 「原版本不删，新打包一个做对比」）。拷自 export_windows_wsl.sh，只改三处：
#   镜像＝tao-product:<V>；包目录＝dist/Tao-windows-wsl-<V>/；
#   镜像缺失提示指向 Tao 构建线（DEPS-2b 起＝scripts/build_product_tao.sh）。
# 原版脚本 scripts/export_windows_wsl.sh 与 dist/Tao-windows-wsl-legacy-<V>/ 不受影响、原样保留。
#   bash scripts/export_windows_wsl_tao.sh
#     交叉编译 windows-wsl/ 四个无黑框 exe ＋ 导出产品镜像 rootfs（docker create + export | gzip -1）
#     ＋ 拷随包 WSL msi ＋ 组包 → dist/Tao-windows-wsl-<VERSION>/
# 前置：
#   1. 纯净 Tao 镜像已构建：bash scripts/build_product_tao.sh（DEPS-2b 起的构建入口；本脚本导出前会过一道依赖闸）；
#      演练要导出临时标签的镜像：STUDIO_PRODUCT_IMAGE=<仓库:标签> bash scripts/export_windows_wsl_tao.sh（缺省＝<image_product>:<VERSION>）；
#   2. windows/prereq/wsl.3.0.5.0.x64.msi 已取回；
#   3. 本机有 go 1.26+（交叉编译零外部依赖）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
# docker-pilot 通道照原版——只在 pilot socket 存在的本机生效
export PATH="/data/desks/_runtime/bin:$PATH"
if [ -z "${DOCKER_HOST:-}" ] && [ -S /run/docker-pilot.sock ]; then
  export DOCKER_HOST=unix:///run/docker-pilot.sock
fi

VERSION="$(cat "$APP_DIR/VERSION")"
if ! [[ "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "[wsl-pkg-tao] FAIL: VERSION 不是「三段数字用点隔开」的形状（读到：${VERSION}），拒绝组包。" >&2
  exit 2
fi
IMAGE="${STUDIO_PRODUCT_IMAGE:-${PRODUCT_IMAGE_PRODUCT}:${VERSION}}"   # 演练可用 STUDIO_PRODUCT_IMAGE 指临时标签
PKG_NAME="${PRODUCT_DIST_DIR}-${VERSION}"
PKG_ROOT="${APP_DIR}/dist/${PKG_NAME}"
WSL_SRC="${APP_DIR}/windows-wsl"
MSI_SRC="${APP_DIR}/windows/prereq/wsl.3.0.5.0.x64.msi"
MSI_NAME="wsl.3.0.5.0.x64.msi"
ROOTFS_REL="rootfs/${PRODUCT_ROOTFS_PREFIX}-${VERSION}.tar.gz"
BUILD_DIR="$(mktemp -d /tmp/wsl-pkg-tao-build.XXXXXX)"
trap 'rm -rf "${BUILD_DIR}"' EXIT

die() { echo "[wsl-pkg-tao] FAIL: $*" >&2; exit 1; }

command -v go >/dev/null 2>&1 || die "本机没有 go（交叉编译需要 go 1.26+）"
[ -f "${WSL_SRC}/go.mod" ] || die "缺 ${WSL_SRC}/go.mod"
[ -f "${WSL_SRC}/使用说明.txt" ] || die "缺 ${WSL_SRC}/使用说明.txt"
[ -f "${MSI_SRC}" ] || die "缺 ${MSI_SRC}（WSL 离线安装包；先按 fetch_prereq 口径取回）"

echo "[wsl-pkg-tao] 1/5 交叉编译四个无黑框 exe（GOOS=windows GOARCH=amd64，-H windowsgui；与原版同源）"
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

echo "[wsl-pkg-tao] 2/5 依赖闸：纯净 Tao 镜像 ${IMAGE}"
if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
  echo "先构建纯净 Tao 镜像：bash scripts/build_product_tao.sh" >&2
  exit 2
fi
# DEPS-2b：要装进包的镜像先过依赖闸——依赖配方没改、清单与冻结的逐行相同才导出
python3 "$APP_DIR/scripts/deps_gate.py" check "${IMAGE}" || { echo "[wsl-pkg-tao] FAIL: 产品镜像没过依赖闸（退出码 $?），不导出" >&2; exit 1; }

echo "[wsl-pkg-tao] 3/5 准备包目录 ${PKG_ROOT}"
rm -rf "${PKG_ROOT}"
mkdir -p "${PKG_ROOT}/rootfs" "${PKG_ROOT}/prereq"

echo "[wsl-pkg-tao] 4/5 导出 rootfs（docker create + export | gzip -1，几分钟）"
CNAME="wsl-pkg-tao-probe"
docker rm -f "${CNAME}" >/dev/null 2>&1 || true
docker create --name "${CNAME}" "${IMAGE}" >/dev/null
if ! docker export "${CNAME}" | gzip -1 > "${PKG_ROOT}/${ROOTFS_REL}"; then
  rm -f "${PKG_ROOT}/${ROOTFS_REL}"
  docker rm -f "${CNAME}" >/dev/null 2>&1 || true
  die "导出 rootfs 失败：已删掉半截的 ${ROOTFS_REL}，处理完原因再重跑本脚本"
fi
docker rm -f "${CNAME}" >/dev/null

echo "[wsl-pkg-tao] 5/5 组装包内文件与 SHA256SUMS"
cp "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}-安装.exe" "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}.exe" "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}-停止.exe" "${BUILD_DIR}/${PRODUCT_EXE_PREFIX}-卸载.exe" "${PKG_ROOT}/"
cp "${MSI_SRC}" "${PKG_ROOT}/prereq/${MSI_NAME}"
# T-RUST-6（2026-12-13）：随包附带「映射工作文件夹到桌面.bat」（桌面真目录映射随时双击重建）
BAT_SRC="${WSL_SRC}/映射工作文件夹到桌面.bat"
[ -f "${BAT_SRC}" ] || die "缺 ${BAT_SRC}（桌面工作文件夹映射入口）"
sed -e "s/__SLUG__/${PRODUCT_SLUG}/g" -e "s/__FOLDER_LINK_NAME__/${PRODUCT_FOLDER_LINK_NAME}/g" "${BAT_SRC}" > "${PKG_ROOT}/映射工作文件夹到桌面.bat"
if grep -q -E '__SLUG__|__FOLDER_LINK_NAME__' "${PKG_ROOT}/映射工作文件夹到桌面.bat"; then
  die "替换后映射工作文件夹到桌面.bat 里仍有 __SLUG__／__FOLDER_LINK_NAME__（不该发生，检查源文件占位符写法）"
fi
sed "s/__VERSION__/${VERSION}/g" "${WSL_SRC}/使用说明.txt" > "${PKG_ROOT}/使用说明.txt"
if grep -q '__VERSION__' "${PKG_ROOT}/使用说明.txt"; then
  die "替换后使用说明里仍有 __VERSION__（不该发生，检查源文件占位符写法）"
fi
# 本包零依赖 Docker：包内不允许出现 Docker Desktop 安装包（README 四十.34.1 同口径）
if [ -e "${PKG_ROOT}/prereq/Docker Desktop Installer.exe" ]; then
  die "包内混入 Docker Desktop 安装包（prereq/ 只应有 ${MSI_NAME}）"
fi
( cd "${PKG_ROOT}" && {
    sha256sum "${PRODUCT_EXE_PREFIX}-安装.exe" "${PRODUCT_EXE_PREFIX}.exe" "${PRODUCT_EXE_PREFIX}-停止.exe" "${PRODUCT_EXE_PREFIX}-卸载.exe"
    sha256sum "${ROOTFS_REL}" "prereq/${MSI_NAME}" "映射工作文件夹到桌面.bat"
  } > SHA256SUMS )

echo "[wsl-pkg-tao] 完成：${PKG_ROOT}"
ls -l "${PKG_ROOT}"
echo "rootfs 包：${ROOTFS_REL}（$(wc -c < "${PKG_ROOT}/${ROOTFS_REL}") 字节）"
cat "${PKG_ROOT}/SHA256SUMS"
echo "[wsl-pkg-tao] Windows 侧未验，按使用说明回问题。"
