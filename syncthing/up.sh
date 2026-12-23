#!/usr/bin/env bash
# syncthing-studio 启动脚本 —— 方案 A 第一段（服务器端，模拟公网零入站端口形态）
# 零入站原理：GUI 仅绑 127.0.0.1:8384；同步监听只有中继拨号端点（dynamic+https://relays.syncthing.net/endpoint），
# 无 NAT 穿透、无本地发现、无任何入站监听端口；连接全部由本端主动出站发起。
# 幂等可重跑：重复执行只刷新 GUI 口令哈希并重建同名容器，设备 ID 与配置不变。
set -euo pipefail

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$BASE/config"
# v0.7：共享夹改指 /share（宿主 /root/share/NTD/tao/share，读写，双向同步源）
# 旧 workspace 目录与其 .stignore/.stfolder 保留不动（不再挂载、不再写入）。
SHARE_DIR="$(cd "$BASE/.." && pwd)/share"
ENV_FILE="/run/syncthing-studio.env"
IMAGE="docker.io/syncthing/syncthing:1.29.7"   # 钉死版本，禁用 latest
CONTAINER="syncthing-studio"
export PATH="/data/desks/_runtime/bin:$PATH"
export DOCKER_HOST=unix:///run/docker-pilot.sock

log() { printf '[up] %s\n' "$*"; }

# ---------- 1) GUI 凭据文件（0600，已存在则复用；口令绝不打印） ----------
if [[ ! -s "$ENV_FILE" ]]; then
  umask 077
  PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  printf 'ST_GUI_USER=admin\nST_GUI_PASSWORD=%s\n' "$PW" > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  unset PW
  log "GUI 凭据文件已生成：$ENV_FILE (0600)"
else
  log "复用已有凭据文件：$ENV_FILE"
fi
ST_GUI_USER="$(grep '^ST_GUI_USER=' "$ENV_FILE" | cut -d= -f2-)"
ST_GUI_PASSWORD="$(grep '^ST_GUI_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"

# ---------- 2) 先停旧容器，再动配置，避免运行中容器回写竞争 ----------
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true

# ---------- 3) 生成/刷新 config.xml（syncthing generate 直接产 bcrypt，无需外部依赖） ----------
mkdir -p "$CONFIG_DIR"
if [[ ! -f "$CONFIG_DIR/config.xml" ]]; then
  log "首次生成 config.xml（设备密钥 + 默认配置）"
  docker run --rm --network host -v "$CONFIG_DIR:/var/syncthing/config" \
    --entrypoint /bin/syncthing "$IMAGE" \
    generate --no-default-folder --home=/var/syncthing/config \
    --gui-user="$ST_GUI_USER" --gui-password="$ST_GUI_PASSWORD" >/dev/null
else
  log "config.xml 已存在，仅刷新 GUI 口令哈希（设备 ID 不变）"
  docker run --rm --network host -v "$CONFIG_DIR:/var/syncthing/config" \
    --entrypoint /bin/syncthing "$IMAGE" \
    generate --home=/var/syncthing/config \
    --gui-user="$ST_GUI_USER" --gui-password="$ST_GUI_PASSWORD" >/dev/null
fi

# ---------- 4) 补丁 config.xml：GUI 绑 127.0.0.1、零入站 options、ai-workspace sendonly ----------
python3 - "$CONFIG_DIR/config.xml" <<'PY'
import sys
import xml.etree.ElementTree as ET

path = sys.argv[1]
tree = ET.parse(path)
root = tree.getroot()

# gui：只绑回环地址、http（tls=false）
gui = root.find('gui')
if gui is None:
    sys.exit('config.xml 缺少 <gui> 段')
gui.set('enabled', 'true')
gui.set('tls', 'false')
addr = gui.find('address')
if addr is None:
    addr = ET.SubElement(gui, 'address')
addr.text = '127.0.0.1:8384'
if gui.find('user') is None:
    ET.SubElement(gui, 'user').text = 'admin'

# options：零入站（只走中继出站）
opt = root.find('options')
if opt is None:
    opt = ET.SubElement(root, 'options')

def setopt(name, text):
    el = opt.find(name)
    if el is None:
        el = ET.SubElement(opt, name)
    el.text = text

setopt('natEnabled', 'false')
setopt('urAccepted', '0')
setopt('globalAnnounceEnabled', 'true')
setopt('localAnnounceEnabled', 'false')
setopt('relaysEnabled', 'true')
setopt('autoUpgradeIntervalH', '0')

la_list = opt.findall('listenAddress')
for child in la_list:
    opt.remove(child)
ET.SubElement(opt, 'listenAddress').text = 'dynamic+https://relays.syncthing.net/endpoint'

# folders：唯一共享文件夹 ai-workspace（v0.7: sendreceive 双向 + simple 版本控制）
# 注意：v37 XML 里 <device>/<folder> 直接挂在根节点下（REST 才是 devices/folders 复数）
self_dev = root.find('device')
if self_dev is None:
    sys.exit('config.xml 缺少本机设备')
self_id = self_dev.get('id')
# v0.7：重建 folder 前先把旧 folder 里授权过的远端设备（如 Windows YUGIQ4F-…）读出来保留，
# 否则每次 up.sh 重跑都会把用户设备从共享夹授权名单里清掉。
keep_devs = []
for old in root.findall('folder'):
    if old.get('id') == 'ai-workspace':
        keep_devs = [d.get('id') for d in old.findall('device') if d.get('id')]
    root.remove(old)
for child in root.findall('folder'):  # 其他历史 folder 一并清除（唯一共享夹）
    root.remove(child)
folder = ET.SubElement(root, 'folder', {
    'id': 'ai-workspace',
    'label': 'AI工作区',
    'path': '/share',
    'type': 'sendreceive',
    'rescanIntervalS': '15',
    'fsWatcherEnabled': 'true',
    'fsWatcherDelayS': '5',
    'ignorePerms': 'false',
    'autoNormalize': 'true',
})
ET.SubElement(folder, 'device', {'id': self_id})
seen = {self_id}
for did in keep_devs:
    if did and did not in seen:
        ET.SubElement(folder, 'device', {'id': did})
        seen.add(did)
# v0.7 版本控制：simple（误删后悔药，保留 5 天），版本库放容器内可写的 /var/syncthing/versions
# XML 形状按 v1.29 config.xml 规范：type 用 attr，param 键名 attr 是 key（非 name），
# cleanupIntervalS/fsPath/fsType 是子元素（attr 形状 syncthing 不读，实测坑）
ver = ET.SubElement(folder, 'versioning', {'type': 'simple'})
ET.SubElement(ver, 'param', {'key': 'maxAge', 'val': '432000'})
ET.SubElement(ver, 'cleanupIntervalS').text = '86400'
ET.SubElement(ver, 'fsPath').text = '/var/syncthing/versions/ai-workspace'
ET.SubElement(ver, 'fsType').text = 'basic'

ET.indent(tree)
tree.write(path, encoding='utf-8', xml_declaration=True)
print('[up] config.xml 补丁完成：GUI=127.0.0.1:8384, 零入站 options, folder=ai-workspace(sendreceive,/share,simple版本控制)')
PY

# ---------- 5) 共享文件夹标记与忽略规则（v0.7：/share 为读写挂载，标记仍由宿主侧预落盘） ----------
mkdir -p "$SHARE_DIR/.stfolder"
if [[ ! -f "$SHARE_DIR/.stignore" ]]; then
  cp "$BASE/stignore.template" "$SHARE_DIR/.stignore"
  log ".stignore 已安装：$SHARE_DIR/.stignore（已存在则不覆盖）"
else
  log "复用已有 $SHARE_DIR/.stignore"
fi

# ---------- 6) 启动容器（host 网络、非特权、v0.7: /share 读写挂载） ----------
# 入口说明：官方镜像 entrypoint.sh 会经 su-exec 降组（setgroups），在 --cap-drop ALL 下
# 必报 "setgroups(0): Operation not permitted"（setgroups 无条件需要 CAP_SETGID）。
# 故按工单条款「按镜像实际入口调整」绕过 entrypoint 直启 /bin/syncthing：
# 仍以 root 运行但 capabilities 全空，配置目录 root 读写，安全姿势不变。
docker run -d --name "$CONTAINER" \
  --network host \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --restart unless-stopped \
  --env-file "$ENV_FILE" \
  -e STGUIADDRESS=127.0.0.1:8384 \
  -v "$CONFIG_DIR:/var/syncthing/config" \
  -v "$SHARE_DIR:/share" \
  --entrypoint /bin/syncthing \
  "$IMAGE" --home=/var/syncthing/config >/dev/null
log "容器已启动：$CONTAINER（镜像 $IMAGE）"

# ---------- 7) 等 GUI 就绪（最多 60 秒） ----------
ready=0
for i in $(seq 1 60); do
  if curl -fsS -u "$ST_GUI_USER:$ST_GUI_PASSWORD" http://127.0.0.1:8384/ >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" != 1 ]]; then
  log "GUI 60 秒未就绪，最近日志："
  docker logs --tail 20 "$CONTAINER" || true
  exit 1
fi
log "GUI 就绪（等待 ${i}s）"

# ---------- 8) 输出状态与设备 ID ----------
APIKEY="$(python3 -c 'import sys, xml.etree.ElementTree as ET; print(ET.parse(sys.argv[1]).getroot().findtext("gui/apikey"))' "$CONFIG_DIR/config.xml")"
MYID="$(curl -fsS -H "X-API-Key: $APIKEY" http://127.0.0.1:8384/rest/system/status \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["myID"])')"

# ---------- 9) API Key 落盘（0600，供 tao 容器只读挂载；明文不打印） ----------
umask 077
printf '%s' "$APIKEY" > /run/syncthing-studio-apikey
chmod 600 /run/syncthing-studio-apikey
unset APIKEY
log "API Key 已写 /run/syncthing-studio-apikey (0600)（明文不打印）"

log "容器状态：$(docker ps --filter "name=$CONTAINER" --format '{{.Status}}')"
log "GUI 地址：http://127.0.0.1:8384（admin，口令在 $ENV_FILE）"
log "设备 ID：$MYID"
