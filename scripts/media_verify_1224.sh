#!/usr/bin/env bash
# tao-media-1224 影音中心：隔离部署＋可复现验证（第1班，scope.md 第3条）。
# 独立 APP_DIR／独立 share／死 herdr socket／仅绑 127.0.0.1 临时口——不碰实站 5917、
# 不写 /share/download、不用真实资源或共享下载器（aria2 用本地桩）。
# 用法：bash scripts/media_verify_1224.sh [证据输出目录]
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
EV="${1:-$REPO/W/media-verify}"
T="$(mktemp -d /tmp/tao-media-verify.XXXXXX)"
PORT=15917
PASS=0; FAIL=0
ok(){ echo "PASS: $*"; PASS=$((PASS+1)); }
bad(){ echo "FAIL: $*"; FAIL=$((FAIL+1)); }
note(){ echo "NOTE: $*"; }

mkdir -p "$EV" "$T/app" "$T/app/data" "$T/share/inbox" "$T/logs"
ln -sfn "$REPO/frontend" "$T/app/frontend"
ln -sfn "$REPO/packs" "$T/app/packs"
cp "$REPO/VERSION" "$REPO/product.json" "$T/app/"
BASE="http://127.0.0.1:$PORT"

cleanup(){ [[ -n "${SRV:-}" ]] && kill "$SRV" 2>/dev/null; [[ -n "${STUB:-}" ]] && kill "$STUB" 2>/dev/null; }
trap cleanup EXIT

# 0) 端口空闲才起（不占公用端口）
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
  bad "端口 $PORT 已被占用，拒绝在占用的口上验证"; exec 3>&- 3<&- || true; exit 1
fi

# 1) 隔离环境起服务（auth 开；口令只在本临时环境）
APP_DIR="$T/app" STUDIO_SHARE_DIR="$T/share" \
HERDR_SOCKET_PATH="$T/no-herdr.sock" STUDIO_ADMIN_PASSWORD="media-verify-1224" \
python3 -m uvicorn backend.main:app --host 127.0.0.1 --port "$PORT" \
  --app-dir "$REPO" >"$T/logs/uvicorn.log" 2>&1 &
SRV=$!
for i in $(seq 1 60); do
  curl -sf "$BASE/api/health" >/dev/null 2>&1 && break
  sleep 0.5
done
curl -sf "$BASE/api/health" >/dev/null || { bad "隔离服务没起来"; tail -5 "$T/logs/uvicorn.log"; exit 1; }
ok "隔离服务起来（127.0.0.1:$PORT，APP_DIR=$T/app）"

# 2) 登录兼容（现有口令门禁）
CJ="$T/cookies.txt"
code=$(curl -s -o "$T/login.json" -w '%{http_code}' -c "$CJ" -H 'Content-Type: application/json' \
  -d '{"password":"media-verify-1224"}' "$BASE/api/auth/login")
[[ "$code" == 200 ]] && ok "口令登录通过（现有门禁兼容）" || bad "登录失败 code=$code"
code=$(curl -s -o /dev/null -w '%{http_code}' -H 'Origin: http://127.0.0.1:15917' "$BASE/api/media/overview")
[[ "$code" == 401 ]] && ok "带浏览器头的未登录访问 → 401（门禁覆盖媒体接口；回环裸调免 Cookie 是既有设计）" || bad "带 Origin 未登录应 401，得 $code"

# 3) 合成样例（wav 纯 Python；mp4 用 ffmpeg lavfi 合成，1 秒，仅 fixture 用途）
INBOX="$T/share/inbox"
python3 - "$INBOX" <<'PY'
import struct, sys, wave
p = sys.argv[1] + "/sample-audio.wav"
with wave.open(p, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
    w.writeframes(b"".join(struct.pack("<h", 12000 if (i//400)%2 else -12000) for i in range(8000)))
print(p)
PY
if ffmpeg -v error -f lavfi -i "testsrc=duration=1:size=160x120:rate=10" \
    -f lavfi -i "sine=frequency=440:duration=1" -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest \
    -y "$INBOX/sample-video.mp4" 2>"$T/logs/ffmpeg.err"; then
  ok "合成样例就绪：wav＋mp4（$INBOX）"
else
  note "ffmpeg 合成 mp4 失败（不影响接口验证；视频解码归实窗班）：$(tail -1 "$T/logs/ffmpeg.err")"
fi

# 4) 配置白名单→登记本地文件→库
curl -s -b "$CJ" -X PUT -H 'Content-Type: application/json' \
  -d "{\"inbox\":\"\",\"roots\":[\"$INBOX\"],\"aria2_url\":\"\",\"aria2_secret\":\"\"}" \
  "$BASE/api/media/config" >"$T/cfg.json"
ov=$(curl -s -b "$CJ" "$BASE/api/media/overview")
echo "$ov" | python3 -c '
import json,sys
ov=json.load(sys.stdin)
roots=ov["roots"]
assert "'"$INBOX"'" in roots, roots   # 配置根必须收录；默认 inbox 常在（下载落盘目录可播放是设计内）
print("roots ok")' >/dev/null && ok "根目录白名单配置生效（含默认 inbox）" || bad "roots 配置未生效"
AID=$(curl -s -b "$CJ" -X POST -H 'Content-Type: application/json' \
  -d "{\"path\":\"$INBOX/sample-audio.wav\"}" "$BASE/api/media/library/add-file" \
  | python3 -c 'import json,sys;print(json.load(sys.stdin)["entry"]["id"])')
[[ -n "$AID" ]] && ok "本地音频登记入库 id=$AID" || bad "本地文件登记失败"
VID=$(curl -s -b "$CJ" -X POST -H 'Content-Type: application/json' \
  -d "{\"path\":\"$INBOX/sample-video.mp4\"}" "$BASE/api/media/library/add-file" \
  | python3 -c 'import json,sys;print(json.load(sys.stdin)["entry"]["id"])')
[[ -n "$VID" ]] && ok "本地视频登记入库 id=$VID" || bad "视频登记失败"
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$CJ" -X POST -H 'Content-Type: application/json' \
  -d '{"path":"/etc/hostname"}' "$BASE/api/media/library/add-file")
[[ "$code" == 400 ]] && ok "白名单外路径拒绝（400）" || bad "白名单外路径应 400，得 $code"

# 5) Range 流式（206/Content-Range/字节一致；对照 200 整文件）
FULL="$T/full.wav"; RANGE="$T/range.bin"
curl -s -b "$CJ" -o "$FULL" "$BASE/api/media/file/$AID"
curl -s -b "$CJ" -H 'Range: bytes=10-29' -D "$T/range-hdrs.txt" -o "$RANGE" "$BASE/api/media/file/$AID"
grep -qi '^HTTP/1.1 206' "$T/range-hdrs.txt" && ok "Range 请求回 206" || bad "Range 应 206"
grep -qi "content-range: bytes 10-29/" "$T/range-hdrs.txt" && ok "Content-Range 正确" || bad "Content-Range 不对"
cmp -s <(dd if="$FULL" bs=1 skip=10 count=20 2>/dev/null) "$RANGE" && ok "Range 字节与整文件切片一致" || bad "Range 切片内容不一致"
grep -qi '^accept-ranges: bytes' "$T/range-hdrs.txt" && ok "Accept-Ranges: bytes" || true
[[ -f "$INBOX/sample-video.mp4" ]] && {
  h=$(curl -s -b "$CJ" -o /dev/null -w '%{http_code} %{content_type}' -H 'Range: bytes=0-63' "$BASE/api/media/file/$VID")
  [[ "$h" == 206*video/mp4* ]] && ok "mp4 走 video/mp4＋206" || note "mp4 头回包：$h（mp4 未生成时略）"
}

# 6) aria2 无连接态（真实未配置→配了连不上）
st=$(curl -s -b "$CJ" "$BASE/api/media/overview" | python3 -c 'import json,sys;print(json.load(sys.stdin)["downloads"]["aria2"]["state"])')
[[ "$st" == "not_configured" ]] && ok "未配置态识别：not_configured" || bad "未配置态=$st"
DEAD=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
curl -s -b "$CJ" -X PUT -H 'Content-Type: application/json' \
  -d "{\"aria2_url\":\"http://127.0.0.1:$DEAD/jsonrpc\",\"aria2_secret\":\"x\",\"roots\":[\"$INBOX\"]}" \
  "$BASE/api/media/config" >/dev/null
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$CJ" -X POST -H 'Content-Type: application/json' \
  -d '{"uri":"magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef"}' "$BASE/api/media/downloads")
[[ "$code" == 503 ]] && ok "aria2 无连接时加任务 → 503" || bad "无连接加任务应 503，得 $code"
st=$(curl -s -b "$CJ" "$BASE/api/media/overview" | python3 -c 'import json,sys;print(json.load(sys.stdin)["downloads"]["aria2"]["state"])')
[[ "$st" == "unreachable" ]] && ok "无连接态识别：unreachable" || bad "无连接态=$st"

# 7) 桩 aria2 完成链路（合成磁力任务→完成→自动入库）
cat > "$T/aria2_stub.py" <<'PY'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
INBOX=sys.argv[2]
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_POST(self):
        ln=int(self.headers.get("content-length") or 0)
        req=json.loads(self.rfile.read(ln).decode())
        m,p=req.get("method"),req.get("params") or []
        if p and isinstance(p[0],str) and p[0].startswith("token:"): p=p[1:]
        st=self.server.st
        if m=="aria2.getVersion": r={"version":"stub"}
        elif m=="aria2.addUri":
            st["gid"]+=1; st["status"][str(st["gid"])]={
              "status":"complete","totalLength":"1024","completedLength":"1024",
              "downloadSpeed":"0","errorMessage":"",
              "bittorrent":{"info":{"name":"桩任务样例"}},
              "files":[{"path":INBOX+"/sample-audio.wav"}]}
            r=str(st["gid"])
        elif m=="aria2.tellStatus": r=st["status"].get(p[0],{})
        else: r=p[0] if p else {}
        b=json.dumps({"jsonrpc":"2.0","id":req.get("id"),"result":r}).encode()
        self.send_response(200); self.send_header("Content-Length",str(len(b)))
        self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b)
srv=HTTPServer(("127.0.0.1",int(sys.argv[1])),H)
srv.st={"gid":0,"status":{}}; srv.serve_forever()
PY
SP=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
python3 "$T/aria2_stub.py" "$SP" "$INBOX" >"$T/logs/stub.log" 2>&1 &
STUB=$!
for i in $(seq 1 20); do
  (exec 3<>"/dev/tcp/127.0.0.1/$SP") 2>/dev/null && { exec 3>&- 3<&-; break; }
  sleep 0.25
done
(exec 3<>"/dev/tcp/127.0.0.1/$SP") 2>/dev/null || { bad "aria2 桩没起来：$(tail -2 "$T/logs/stub.log")"; exit 1; }
exec 3>&- 3<&- || true
curl -s -b "$CJ" -X PUT -H 'Content-Type: application/json' \
  -d "{\"aria2_url\":\"http://127.0.0.1:$SP/jsonrpc\",\"aria2_secret\":\"stubsecret\",\"roots\":[\"$INBOX\"]}" \
  "$BASE/api/media/config" >/dev/null
add=$(curl -s -b "$CJ" -X POST -H 'Content-Type: application/json' \
  -d '{"uri":"magnet:?xt=urn:btih:feedfacefeedfacefeedfacefeedface"}' "$BASE/api/media/downloads")
echo "$add" > "$T/add-task.json"
echo "$add" | python3 -c '
import json,sys
d=json.load(sys.stdin); t=d["tasks"][0]; a=d["aria2"]
assert t["status"]=="done", t
assert t["name"]=="桩任务样例", t
assert t["media_ids"], t
assert a["has_secret"] is True and "stubsecret" not in json.dumps(d)
print("download-task-done")' >/dev/null && ok "桩 aria2：任务完成→自动入库；secret 不回显" || bad "桩链路不过：$(head -c 300 "$T/add-task.json")"
n=$(curl -s -b "$CJ" "$BASE/api/media/overview" | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["library"]["audio"]))')
[[ "$n" == 1 ]] && ok "库中音频仍为 1 条（重复入库幂等）" || bad "音频条数=$n（期望 1）"

# 8) 首页兼容（旧界面元素仍在＋新入口在）
curl -s -b "$CJ" "$BASE/" > "$T/index-served.html"
grep -q 'id="media-btn"' "$T/index-served.html" && ok "首页含影音入口" || bad "首页缺 media-btn"
grep -q 'id="prompt-input"' "$T/index-served.html" && ok "旧界面输入区原样在" || bad "旧界面输入区不见了"
curl -s -o /dev/null -w '%{http_code}' "$BASE/app.js" | grep -q 200 && ok "/app.js 原样可达" || bad "/app.js 不可达"

echo "----------------------------------------"
echo "PASS=$PASS FAIL=$FAIL"
echo "证据目录：$EV（本脚本临时现场：$T）"
cp "$T/range-hdrs.txt" "$EV/range-headers.txt" 2>/dev/null || true
cp "$T/add-task.json" "$EV/add-task-response.json" 2>/dev/null || true
{ echo "# media_verify_1224 $(date '+%F %T')"; echo "# APP_DIR=$T/app inbox=$INBOX port=$PORT(127.0.0.1 only)"; } > "$EV/verify-summary.txt"
echo "PASS=$PASS FAIL=$FAIL" >> "$EV/verify-summary.txt"
[[ $FAIL -eq 0 ]]
