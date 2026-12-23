#!/usr/bin/env bash
# fetch_installers.sh — 幂等下载 WinFsp 与 rclone 官方 Windows 安装包到 static/installers/
# 已存在且校验通过的文件跳过；写出 manifest.json 供后端 /api/mount/installers 白名单使用。
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
DEST="$APP_DIR/static/installers"
mkdir -p "$DEST"

WINFSP_URL="https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi"
WINFSP_FILE="winfsp-2.2.26323.msi"
RCLONE_URL="https://github.com/rclone/rclone/releases/download/v1.76.0/rclone-v1.76.0-windows-amd64.zip"
RCLONE_FILE="rclone-v1.76.0-windows-amd64.zip"
RCLONE_SUMS_URL="https://github.com/rclone/rclone/releases/download/v1.76.0/SHA256SUMS"

fetch() { # fetch <url> <tmp_path>
    curl -fSL --retry 3 --retry-delay 2 --connect-timeout 20 -o "$2" "$1"
}

# --- WinFsp v2.2 -------------------------------------------------------------
if [ -f "$DEST/$WINFSP_FILE" ]; then
    magic=$(head -c 4 "$DEST/$WINFSP_FILE" | xxd -p)
    size=$(stat -c%s "$DEST/$WINFSP_FILE")
    if [ "$magic" = "d0cf11e0" ] && [ "$size" -gt 1048576 ]; then
        echo "[skip] $WINFSP_FILE 已存在且校验通过（magic=$magic size=$size）"
    else
        echo "[redo] $WINFSP_FILE 校验失败（magic=$magic size=$size），重新下载"
        rm -f "$DEST/$WINFSP_FILE"
    fi
fi
if [ ! -f "$DEST/$WINFSP_FILE" ]; then
    echo "[get ] $WINFSP_URL"
    fetch "$WINFSP_URL" "$DEST/.tmp.$WINFSP_FILE"
    mv "$DEST/.tmp.$WINFSP_FILE" "$DEST/$WINFSP_FILE"   # 原子落位防半截文件
fi
magic=$(head -c 4 "$DEST/$WINFSP_FILE" | xxd -p)
size=$(stat -c%s "$DEST/$WINFSP_FILE")
[ "$magic" = "d0cf11e0" ] || { echo "FATAL: WinFsp MSI 魔数不符: $magic" >&2; exit 1; }
[ "$size" -gt 1048576 ] || { echo "FATAL: WinFsp MSI 小于 1MB: $size" >&2; exit 1; }
WINFSP_SHA=$(sha256sum "$DEST/$WINFSP_FILE" | awk '{print $1}')
echo "[ok  ] winfsp magic=$magic size=$size sha256=$WINFSP_SHA"

# --- rclone v1.76.0 Win64 ----------------------------------------------------
RCLONE_SHA=""
if [ -f "$DEST/$RCLONE_FILE" ]; then
    RCLONE_SHA=$(sha256sum "$DEST/$RCLONE_FILE" | awk '{print $1}')
    echo "[info] 本地 rclone zip sha256=$RCLONE_SHA，稍后与官方 SHA256SUMS 比对"
fi
if [ -z "$RCLONE_SHA" ]; then
    echo "[get ] $RCLONE_URL"
    fetch "$RCLONE_URL" "$DEST/.tmp.$RCLONE_FILE"
    mv "$DEST/.tmp.$RCLONE_FILE" "$DEST/$RCLONE_FILE"
    RCLONE_SHA=$(sha256sum "$DEST/$RCLONE_FILE" | awk '{print $1}')
fi
SUMS="$DEST/.SHA256SUMS.tmp"
fetch "$RCLONE_SUMS_URL" "$SUMS"
EXPECT=$(grep "rclone-v1.76.0-windows-amd64.zip" "$SUMS" | awk '{print $1}')
rm -f "$SUMS"
[ -n "$EXPECT" ] || { echo "FATAL: 官方 SHA256SUMS 中找不到 $RCLONE_FILE" >&2; exit 1; }
[ "$RCLONE_SHA" = "$EXPECT" ] || { echo "FATAL: rclone sha256 不一致 本地=$RCLONE_SHA 官方=$EXPECT" >&2; exit 1; }
python3 -m zipfile -t "$DEST/$RCLONE_FILE" >/dev/null
python3 - "$DEST/$RCLONE_FILE" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    names = z.namelist()
assert any(n.endswith("/rclone.exe") for n in names), "zip 内未找到 rclone.exe: %s" % names[:5]
PY
echo "[ok  ] rclone sha256=$RCLONE_SHA 与官方 SHA256SUMS 一致，zip 完整且含 rclone.exe"

# --- manifest.json -----------------------------------------------------------
human_size() {
    python3 - "$1" <<'PY'
import sys
n = int(sys.argv[1])
for unit in ("B", "KB", "MB", "GB"):
    if n < 1024 or unit == "GB":
        print(f"{n:.1f} {unit}" if unit != "B" else f"{n} B")
        break
    n /= 1024
PY
}
WINFSP_SIZE_TEXT=$(human_size "$size")
RCLONE_SIZE=$(stat -c%s "$DEST/$RCLONE_FILE")
RCLONE_SIZE_TEXT=$(human_size "$RCLONE_SIZE")

python3 - "$DEST" "$WINFSP_FILE" "$size" "$WINFSP_SIZE_TEXT" "$WINFSP_SHA" "$RCLONE_FILE" "$RCLONE_SIZE" "$RCLONE_SIZE_TEXT" "$RCLONE_SHA" <<'PY'
import json, sys
dest = sys.argv[1]
winfsp_file, winfsp_size, winfsp_size_text, winfsp_sha = sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
rclone_file, rclone_size, rclone_size_text, rclone_sha = sys.argv[6], int(sys.argv[7]), sys.argv[8], sys.argv[9]
manifest = [
    {
        "id": "winfsp",
        "name": "WinFsp",
        "version": "2.2",
        "filename": winfsp_file,
        "size": winfsp_size,
        "size_text": winfsp_size_text,
        "sha256": winfsp_sha,
        "note": "Windows FUSE 文件系统驱动，rclone 挂盘依赖它（挂载脚本会自动安装，一般不用手动下载）",
        "source_url": "https://github.com/winfsp/winfsp/releases/tag/v2.2",
    },
    {
        "id": "rclone",
        "name": "rclone（Windows 64 位）",
        "version": "1.76.0",
        "filename": rclone_file,
        "size": rclone_size,
        "size_text": rclone_size_text,
        "sha256": rclone_sha,
        "note": "解压后取 rclone.exe，用于执行挂载命令",
        "source_url": "https://github.com/rclone/rclone/releases/tag/v1.76.0",
    },
]
with open(dest + "/manifest.json", "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
    f.write("\n")
print("[ok  ] manifest.json 已写出")
PY
echo "全部安装包就绪。"
