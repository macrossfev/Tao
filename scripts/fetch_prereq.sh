#!/usr/bin/env bash
# fetch_prereq.sh — 幂等下载 Docker Desktop 与 WSL 官方安装程序到 windows/prereq/
# 直链／文件名／字节数／sha256 全部钉死在脚本里；已存在且字节数、魔数、sha256 三样全对就跳过，
# 否则删了重下。任一校验不过即删掉该文件、以非 0 退出并写明差在哪。全过后写 windows/prereq/manifest.json。
# 只管这两个文件，不碰 static/installers/（那个目录会进产品镜像）。
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
DEST="$APP_DIR/windows/prereq"
mkdir -p "$DEST"

# --- WSL 3.0.5.0（x64 MSI）----------------------------------------------------
# 出处：GitHub Release microsoft/WSL v3.0.5 资产摘要；字节数取官方资产头
WSL_URL="https://github.com/microsoft/WSL/releases/download/3.0.5/wsl.3.0.5.0.x64.msi"
WSL_FILE="wsl.3.0.5.0.x64.msi"
WSL_SIZE=367788032
WSL_SHA="2313efc5873e3f8552f42e77f950fabd913c0289078fa89d2100f3421a525eaa"
WSL_MAGIC="d0cf11e0"          # OLE 复合文档

# --- Docker Desktop 4.101.0（Windows amd64 EXE）--------------------------------
# 出处：Docker 官网 checksums.txt（https://desktop.docker.com/win/main/amd64/247714/checksums.txt）
DOCKER_URL="https://desktop.docker.com/win/main/amd64/247714/Docker%20Desktop%20Installer.exe"
DOCKER_FILE="Docker Desktop Installer.exe"
DOCKER_SIZE=603889584
DOCKER_SHA="a0b3689ecab384bd17db0d34c1ae4c9ff84e3923a309473d42e1d4c7b930a492"
DOCKER_MAGIC="4d5a"           # PE 可执行文件

fetch() { # fetch <url> <tmp_path>
    curl -fSL --retry 3 --retry-delay 2 --connect-timeout 20 --continue-at - -o "$2" "$1"
}

# verify <file> <exp_size> <exp_magic_hex> <exp_sha> <label>；三样全对返回 0，否则逐条打印差在哪
verify() {
    local file="$1" exp_size="$2" exp_magic="$3" exp_sha="$4" label="$5"
    local path="$DEST/$file" nbytes=$(( ${#exp_magic} / 2 ))
    local magic size sha ok=1
    size=$(stat -c%s "$path")
    magic=$(head -c "$nbytes" "$path" | xxd -p)
    sha=$(sha256sum "$path" | awk '{print $1}')
    [ "$size" = "$exp_size" ] || { echo "  字节数不符: 实际=$size 期望=$exp_size"; ok=0; }
    [ "$magic" = "$exp_magic" ] || { echo "  魔数不符: 实际=$magic 期望=$exp_magic"; ok=0; }
    [ "$sha" = "$exp_sha" ] || { echo "  sha256 不符: 实际=$sha 期望=$exp_sha"; ok=0; }
    return $(( 1 - ok ))
}

# ensure <label> <file> <url> <exp_size> <exp_magic> <exp_sha>
ensure() {
    local label="$1" file="$2" url="$3" exp_size="$4" exp_magic="$5" exp_sha="$6"
    local path="$DEST/$file"
    if [ -f "$path" ]; then
        if verify "$file" "$exp_size" "$exp_magic" "$exp_sha" "$label"; then
            echo "[skip] $label $file 已存在且三项校验全对（size=$exp_size sha256=$exp_sha）"
            return 0
        fi
        echo "[redo] $label $file 校验不过，删除重下"
        rm -f "$path"
    fi
    echo "[get ] $label <- $url"
    fetch "$url" "$DEST/.tmp.$file"
    mv "$DEST/.tmp.$file" "$path"   # 原子落位防半截文件
    if ! verify "$file" "$exp_size" "$exp_magic" "$exp_sha" "$label"; then
        echo "FATAL: $label $file 校验不过，已删除该文件" >&2
        rm -f "$path"
        return 1
    fi
    echo "[ok  ] $label $file 三项校验通过（size=$exp_size sha256=$exp_sha）"
}

echo "目标目录：$DEST"

ensure "WSL" "$WSL_FILE" "$WSL_URL" "$WSL_SIZE" "$WSL_MAGIC" "$WSL_SHA"
ensure "Docker Desktop" "$DOCKER_FILE" "$DOCKER_URL" "$DOCKER_SIZE" "$DOCKER_MAGIC" "$DOCKER_SHA"

# --- manifest.json ------------------------------------------------------------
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

WSL_ACTUAL_SIZE=$(stat -c%s "$DEST/$WSL_FILE")
DOCKER_ACTUAL_SIZE=$(stat -c%s "$DEST/$DOCKER_FILE")
WSL_SIZE_TEXT=$(human_size "$WSL_ACTUAL_SIZE")
DOCKER_SIZE_TEXT=$(human_size "$DOCKER_ACTUAL_SIZE")
DOWNLOAD_DATE=$(date +%F)

python3 - "$DEST" "$DOWNLOAD_DATE" \
    "$WSL_FILE" "$WSL_ACTUAL_SIZE" "$WSL_SIZE_TEXT" "$WSL_SHA" "$WSL_URL" \
    "$DOCKER_FILE" "$DOCKER_ACTUAL_SIZE" "$DOCKER_SIZE_TEXT" "$DOCKER_SHA" "$DOCKER_URL" <<'PY'
import json, sys

dest, date = sys.argv[1], sys.argv[2]
wsl_file, wsl_size, wsl_size_text, wsl_sha, wsl_url = sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6], sys.argv[7]
dk_file, dk_size, dk_size_text, dk_sha, dk_url = sys.argv[8], int(sys.argv[9]), sys.argv[10], sys.argv[11], sys.argv[12]

manifest = [
    {
        "id": "wsl",
        "name": "适用于 Linux 的 Windows 子系统（WSL）",
        "version": "3.0.5.0",
        "filename": wsl_file,
        "size": wsl_size,
        "size_text": wsl_size_text,
        "sha256": wsl_sha,
        "source_url": wsl_url,
        "checksum_source": "GitHub Release 资产摘要（microsoft/WSL v3.0.5）：https://github.com/microsoft/WSL/releases/tag/3.0.5",
        "downloaded": date,
    },
    {
        "id": "docker",
        "name": "Docker Desktop",
        "version": "4.101.0",
        "filename": dk_file,
        "size": dk_size,
        "size_text": dk_size_text,
        "sha256": dk_sha,
        "source_url": dk_url,
        "checksum_source": "Docker 官网校验文件：https://desktop.docker.com/win/main/amd64/247714/checksums.txt",
        "downloaded": date,
    },
]
with open(dest + "/manifest.json", "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
    f.write("\n")
print("[ok  ] manifest.json 已写出")
PY
echo "两个前置件就绪。"
