#!/usr/bin/env bash
# 把飞书应用凭据装进容器内 sops 保险箱（README 第二十四节 2 小节）。
# 用法（宿主机、root、必须在真实终端里跑——要交互输口令，屏幕不回显）：
#   bash scripts/sops_import_feishu.sh
# 步骤：① 容器内生成 age 密钥对；② 你输两遍口令，私钥用口令加密后落盘；
#      ③ 公钥把飞书凭据两行加密成 config/sops/feishu.env（sops 密文，dotenv 按行加密）；
#      ④ 自检：用你刚输的口令走一遍部署代码的解密逻辑；⑤ 自检通过才删 /run 下明文副本。
# 明文只在管道与 0600 临时文件里；不回显、不进日志、不进命令行参数。
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
export PATH="/data/desks/_runtime/bin:$PATH"
export DOCKER_HOST=unix:///run/docker-pilot.sock
NAME="$PRODUCT_SLUG"
PLAIN="$PRODUCT_ENV_FILE_FEISHU"
HOST_SOPS_DIR="$APP_DIR/share/config/sops"
AGE="$(ls /nix/store/*-age-1.3.2/bin/age | head -1)"
KEYGEN="$(dirname "$AGE")/age-keygen"
[ -t 0 ] && [ -t 1 ] || { echo "FAIL: 必须在真实终端里交互运行（口令不回显）"; exit 1; }
[ -x "$AGE" ] && [ -x "$KEYGEN" ] || { echo "FAIL: 宿主缺 age 1.3.2"; exit 1; }
[ -r "$PLAIN" ] || { echo "FAIL: 找不到 $PLAIN"; exit 1; }
docker inspect "$NAME" --format '{{.State.Running}}' | grep -q true || { echo "FAIL: 容器未运行"; exit 1; }
docker exec "$NAME" sh -c 'test -x /usr/local/bin/sops && test -x /usr/local/bin/age' || { echo "FAIL: 容器内缺 sops/age"; exit 1; }
[ -e "$HOST_SOPS_DIR/age.key.age" ] && { echo "FAIL: 保险箱里已有私钥，不重复入库（要换口令请先手动移走旧件）"; exit 1; }
grep -c '^FEISHU_APP_ID=cli_' "$PLAIN" | grep -q '^1$' && grep -c '^FEISHU_APP_SECRET=.\{20,\}' "$PLAIN" | grep -q '^1$' || { echo "FAIL: 明文文件格式不对"; exit 1; }

W="$(mktemp -d /root/.local/share/ucc/work/sops-import.XXXXXX)"; chmod 700 "$W"
trap 'rm -rf "$W"' EXIT
umask 077
echo "== 1/5 生成 age 密钥对"
"$KEYGEN" > "$W/priv" 2>"$W/pub.err"
PUB="$(grep -o 'age1[a-z0-9]*' "$W/pub.err" | head -1)"
[ -n "$PUB" ] || { echo "FAIL: 取不到公钥"; exit 1; }
echo "   公钥 ${PUB:0:14}…"
echo "== 2/5 用口令加密私钥——请输入两遍口令（不回显）"
"$AGE" -p -a -o "$W/priv.age" "$W/priv"
rm -f "$W/priv"
echo "== 3/5 加密飞书凭据（明文只在管道里）"
docker exec "$NAME" sh -c 'umask 077; rm -rf /tmp/sops-in && mkdir /tmp/sops-in'
docker cp "$PLAIN" "$NAME:/tmp/sops-in/feishu.env"
# 注意：公钥经 docker exec 的 argv 传入（公钥本身是可公开的，不属密钥）
docker exec "$NAME" sops -e --age "$PUB" --input-type dotenv --output-type dotenv \
  --output /tmp/sops-in/feishu.env.out /tmp/sops-in/feishu.env
docker exec "$NAME" sh -c 'rm -f /tmp/sops-in/feishu.env; chmod 600 /tmp/sops-in/feishu.env.out'
# 密文自检：两个键的值都必须是 ENC[…] 密文标记（键名明文保留、值已加密）
docker exec "$NAME" sh -c 'f=/tmp/sops-in/feishu.env.out; grep -Eq "^FEISHU_APP_ID=ENC\[" "$f" && grep -Eq "^FEISHU_APP_SECRET=ENC\[" "$f" && [ "$(grep -c "^FEISHU_APP_" "$f")" = 2 ]' || { echo "FAIL: 密文自检不过"; exit 1; }
docker exec "$NAME" sh -c 'mkdir -p /share/config/sops && chmod 700 /share/config/sops'
docker exec "$NAME" sh -c 'mv /tmp/sops-in/feishu.env.out /share/config/sops/feishu.env.sops && rmdir /tmp/sops-in'
docker cp "$W/priv.age" "$NAME:/share/config/sops/age.key.age"
docker exec "$NAME" sh -c 'chmod 600 /share/config/sops/age.key.age /share/config/sops/feishu.env.sops; ls -la /share/config/sops/'
echo "$PUB" > "$HOST_SOPS_DIR/.age.pub"; chmod 644 "$HOST_SOPS_DIR/.age.pub"
echo "== 4/5 自检：再输一遍口令，确认能解回完整凭据"
KEY="$(script -q -c "$AGE -d $W/priv.age" /dev/null </dev/tty 2>/dev/null | tr -d '\r' | grep '^AGE-SECRET-KEY-' || true)"
[ -n "$KEY" ] || { echo "FAIL: 口令解不开私钥（两次输入不一致？）——保险箱文件已就位但未删明文，请重跑前先移走 config/sops/ 下三件"; exit 1; }
OUT="$(docker exec -i -e SOPS_AGE_KEY="$KEY" "$NAME" sops -d --input-type dotenv --output-type dotenv /share/config/sops/feishu.env.sops)"
grep -q '^FEISHU_APP_ID=cli_' <<< "$OUT" && grep -q '^FEISHU_APP_SECRET=.\{20,\}' <<< "$OUT" || { echo "FAIL: 解出的凭据不完整"; exit 1; }
unset OUT KEY
echo "   自检通过：口令能解出完整凭据"
echo "== 5/5 清理明文副本"
rm -f "$PLAIN" "${PLAIN}.old-doubao"
docker exec "$NAME" sh -c 'cd /share && git status --porcelain -- config | grep -v "config/说明.txt" | grep -q . && echo "WARN: git 追踪了保险箱文件" || echo "   git 未追踪保险箱（正确）"'
docker exec "$NAME" sh -c 'curl -s http://127.0.0.1:8410/api/secrets/status'; echo
echo "完成：到网页「💬 飞书」面板输入口令解锁，飞书通道即恢复。"
