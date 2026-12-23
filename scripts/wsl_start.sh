#!/usr/bin/env bash
# wsl_start.sh — Windows 纯 WSL2 版启动入口（README 四十.34.2）。
# 由 windows-wsl 的 Tao工作台.exe 经 `wsl -d tao -- bash /app/scripts/wsl_start.sh`
# 无黑框调用；Docker 版不经过本文件（entrypoint.sh 直跑）。
# 职责：
#   ①显式设置启动环境（rootfs 不带镜像 ENV 元数据，不能指望默认值）；
#   ②确保 /etc/wsl.conf 关 automount（Windows 盘符不进沙箱，保隔离）；
#   ③单实例防重入（8410 已就绪＝已在跑；锁目录被占＝上一次拉起还在进行，锁主死了会接管）；
#   ④后台拉起 /app/scripts/entrypoint.sh（setsid＋nohup 脱离本次 wsl 会话），日志统一落
#     /tmp/studio-wsl.log。
# 注：/etc/wsl.conf 的变更要 `wsl --terminate` 一次才生效——安装阶段由 Windows 启动器统一
#     写文件并 terminate；本脚本只在文件缺失或内容不对时补写（不 terminate，免得杀掉自己）。
set -euo pipefail

export STUDIO_AUTH_REQUIRED=0
export TZ=Asia/Shanghai
export LANG=C.UTF-8
export PATH="/app/bin:$PATH"

LOG=/tmp/studio-wsl.log

# ---------- ①确保 /etc/wsl.conf（automount=false＋interop=false／不挂 Windows PATH；幂等，内容一致就不动） ----------
# T-UX-4（2026-12-13，J 真机反馈）：interop 开着时，席位里的 browser／xdg-open 会穿透到
# 外部 Windows 开网页（没落在沙箱 VNC 桌面 ：99 上）——出厂关掉进程穿透与 PATH 透传。
WSL_CONF=/etc/wsl.conf
WANT_CONF='[automount]
enabled = false

[interop]
enabled = false
appendWindowsPath = false'
if [ ! -f "$WSL_CONF" ] || [ "$(cat "$WSL_CONF" 2>/dev/null)" != "$WANT_CONF" ]; then
  printf '%s\n' "$WANT_CONF" > "$WSL_CONF"
  echo "[wsl_start] /etc/wsl.conf 已补写（automount=false＋interop=false；要 terminate 一次才生效，启动器在安装阶段会做）" >> "$LOG" 2>/dev/null || true
fi

# ---------- ②单实例防重入（探针认自己人，RENAME-3c） ----------
# probe_service：8410 健康探针，三态——
#   0＝应答的 JSON 里 product 等于产品指纹 slug（自己人已在跑）；
#   1＝端口没人应答（连接失败／超时／空应答）；
#   3＝有服务应答但不是本产品（多半旧版还在跑），往日志写一行提示。
# slug 从产品镜像里的 product.json 读（RENAME-3c 起随镜像带 /app/product.json）；
# PRODUCT_JSON_PATH 只为在宿主上可测（沙箱里用默认值）。
PRODUCT_JSON_PATH=${PRODUCT_JSON_PATH:-/app/product.json}
probe_service() {
  local resp rc want got
  resp="$(curl -s --noproxy '*' --max-time 3 http://127.0.0.1:8410/api/health 2>/dev/null)"
  rc=$?
  if [ "$rc" -ne 0 ] || [ -z "$resp" ]; then
    return 1
  fi
  want="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["slug"])' "$PRODUCT_JSON_PATH" 2>/dev/null)"
  got="$(printf '%s' "$resp" | python3 -c 'import json,sys
try:
    print(json.load(sys.stdin).get("product", ""))
except Exception:
    print("")' 2>/dev/null)"
  if [ -n "$got" ] && [ "$got" = "$want" ]; then
    return 0
  fi
  echo "[wsl_start] 8410 上应答的不是本产品（可能是旧版还在跑）" >> "$LOG"
  return 3
}
probe_rc=0
probe_service || probe_rc=$?
case "$probe_rc" in
  0) echo "[wsl_start] 服务已在运行（8410 就绪，探针认出自己人），无需重复拉起" >> "$LOG"
     exit 0 ;;
  1) : ;; # 没人应答：照旧往下起服务
  *) exit 3 ;; # 3＝不是本产品：直接退出，Windows 启动器按返回码 3 弹「端口被占用」
esac
LOCK=/tmp/studio-wsl.lock
if ! mkdir "$LOCK" 2>/dev/null; then
  lock_pid="$(cat "$LOCK/pid" 2>/dev/null || true)"
  if [ -n "$lock_pid" ] && ! kill -0 "$lock_pid" 2>/dev/null; then
    rm -rf "$LOCK"          # 锁主进程已死，接管重来
    mkdir "$LOCK"
  else
    echo "[wsl_start] 已有启动进程在跑（锁 $LOCK 被占），退出" >> "$LOG"
    exit 0
  fi
fi
echo "$$" > "$LOCK/pid"
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT

# ---------- ③后台拉起 entrypoint.sh ----------
echo "[wsl_start] $(date '+%F %T') 拉起 /app/scripts/entrypoint.sh" >> "$LOG"
setsid nohup bash /app/scripts/entrypoint.sh >> "$LOG" 2>&1 < /dev/null &
echo "[wsl_start] entrypoint 已后台启动（pid=$!）" >> "$LOG"
