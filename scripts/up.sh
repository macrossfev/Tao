#!/usr/bin/env bash
# 宿主侧一键构建并启动沙箱容器（docker-pilot 通道，非特权，零碰宿主 herdr）
# v0.2：全量只读挂入 claude 引擎＋81 技能＋85 子代理＋personality；
#       凭据经 /run/tao.env（0600，tmpfs）注入，绝不落 /root/share/NTD/tao/
# v0.10：切断宿主知识库——不再挂载 /root/share/llmwiki 与 mrd，容器自建独立 /share/llmwiki/（entrypoint 幂等补缺）
# v0.11：飞书通道——bin/feishu 进 PATH
# v0.13：飞书凭据不再走环境变量注入——容器内改用 sops（age）保险箱，主人在网页确认解锁
#       （README 第二十四节）；up.sh 只保留 ANTHROPIC_*＋门禁口令。
# v0.14（2026-12-05 ZT 定）：网页口令门禁默认关闭——会话密钥随进程重生成，开发期频繁重建
#       容器等于每次都要重新登录；要临时开回：把 /run/tao.env 的
#       STUDIO_AUTH_REQUIRED 改成 1 再重建（口令保留逻辑不变）。
# v0.16（2026-12-05）：镜像标签不再写死——从仓库根 VERSION 取（版本单一真源）。
# v0.17（2026-12-14 DEV-TAO-1，J 定「8410 开发实例与纯净 Tao 包保持一致」）：开发容器
#       默认 STUDIO_ENGINE=tao（所有席位默认走 tao-agent）。镜像层不设该 ENV——
#       Dockerfile.product 以本镜像为基底且不设它，镜像层 ENV 会漏进下次产品构建。
#       UX20-2b2（规格 2）：原生唯一——传值固定 tao，旧引擎切换提示作废（传
#       STUDIO_ENGINE=claude 不再启用旧引擎；entrypoint 统一导出 tao）。
# v0.28（DEPS-2a，2026-12-16 J 定「测和装要统一」）：镜像构建改走 scripts/build_dev_image.sh——先过依赖闸，
#       从冻结的依赖底包（deps/BASE）出发拷源码，构建期不带代理；依赖版本不再看当时缓存。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
. "$APP_DIR/scripts/product_env.sh"   # 命名单一真源（README 四十二.5）
export PATH="/data/desks/_runtime/bin:$PATH"
export DOCKER_HOST=unix:///run/docker-pilot.sock

NAME="$PRODUCT_SLUG"
IMAGE="${PRODUCT_IMAGE_DEV}:$(cat "$APP_DIR/VERSION")"
PORT=8410
ENV_FILE="$PRODUCT_ENV_FILE"
# DEV-TAO-1：引擎凭据源可显式覆盖（默认不变＝glm53flash profile）；测试 Mock API 用——
#   STUDIO_PROFILE_ENV=/tmp/xxx.env bash scripts/up.sh
PROFILE_ENV="${STUDIO_PROFILE_ENV:-/root/.local/share/ucc/profiles/glm53flash/.env}"
UCC_SHARED=/root/.local/share/ucc/shared

echo "[up] 1/5 清理本沙箱旧容器＋端口占用检查（$PORT）"
# 只清自己的旧容器（升级重启路径）；外部进程占口则 FAIL
docker rm -f "$NAME" >/dev/null 2>&1 || true
if ss -ltn 2>/dev/null | grep -Eq ":${PORT}([^0-9]|$)"; then
  echo "[up] FAIL: 端口 $PORT 已被占用，先排查再启动"; exit 1
fi

echo "[up] 2/5 生成凭据注入文件 $ENV_FILE（0600，引擎凭据＋门禁口令，不落 APP_DIR）"
if [ ! -r "$PROFILE_ENV" ]; then
  echo "[up] FAIL: 找不到 $PROFILE_ENV"; exit 1
fi
umask 077
# v0.6：保留已有门禁口令与门禁开关（不覆盖、不重生成；口令只在该次生成时打印一次）
OLD_PW="$(grep -E '^STUDIO_ADMIN_PASSWORD=' "$ENV_FILE" 2>/dev/null | head -1 || true)"
OLD_AUTH="$(grep -E '^STUDIO_AUTH_REQUIRED=' "$ENV_FILE" 2>/dev/null | head -1 || true)"
grep -E '^(ANTHROPIC_BASE_URL|ANTHROPIC_AUTH_TOKEN|ANTHROPIC_MODEL)=' "$PROFILE_ENV" > "$ENV_FILE"
if [ -n "$OLD_PW" ]; then
  printf '%s\n' "$OLD_PW" >> "$ENV_FILE"
else
  PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
  printf 'STUDIO_ADMIN_PASSWORD=%s\n' "$PW" >> "$ENV_FILE"
  unset PW
  echo "[up] 初始口令已生成，请立即保存：$(grep -E '^STUDIO_ADMIN_PASSWORD=' "$ENV_FILE" | cut -d= -f2-)"
fi
if [ -n "$OLD_AUTH" ]; then
  printf '%s\n' "$OLD_AUTH" >> "$ENV_FILE"
else
  printf 'STUDIO_AUTH_REQUIRED=0\n' >> "$ENV_FILE"   # v0.14 起默认关门禁（ZT 2026-12-05 定）
fi
# v0.13：不再合并任何 FEISHU_*（凭据入库归 sops 保险箱，见 README 第二十四节 2 小节）
chmod 600 "$ENV_FILE"
for k in ANTHROPIC_BASE_URL ANTHROPIC_AUTH_TOKEN ANTHROPIC_MODEL STUDIO_ADMIN_PASSWORD STUDIO_AUTH_REQUIRED; do
  grep -q "^${k}=" "$ENV_FILE" || { echo "[up] FAIL: $ENV_FILE 缺 $k"; exit 1; }
done

echo "[up] 3/5 构建镜像 $IMAGE（scripts/build_dev_image.sh：先过依赖闸，从依赖底包出发拷源码）"
bash "$APP_DIR/scripts/build_dev_image.sh" "$IMAGE"

echo "[up] 4/5 启动容器 $NAME（--network host --cap-drop ALL，宿主资源全只读挂载）"
# v0.6：Syncthing API Key 单文件只读挂载（文件不存在或为空时跳过 → sync_enabled=false）
APIKEY_MOUNT=()
[ -s /run/syncthing-studio-apikey ] && APIKEY_MOUNT=(-v /run/syncthing-studio-apikey:/run/syncthing-studio-apikey:ro)
# v0.7：/share 用户数据区（读写挂载；与 syncthing-studio 共用同一宿主目录，双向同步源）
mkdir -p "$APP_DIR/share"
docker run -d --name "$NAME" \
  --network host \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --env-file "$ENV_FILE" \
  -e TZ=Asia/Shanghai \
  -e STUDIO_ENGINE=tao \
  -v "$APP_DIR:/app" \
  -v "$APP_DIR/share:/share" \
  -v /root/.local/bin/herdr.real:/usr/local/bin/herdr:ro \
  -v /root/share/NTD/ntd-web/public/avatars:/app/static/ntd-avatars:ro \
  -v "$UCC_SHARED/skills:/opt/ucc-ro/skills:ro" \
  -v "$UCC_SHARED/agents:/opt/ucc-ro/agents:ro" \
  -v "$UCC_SHARED/cc-continuity:$UCC_SHARED/cc-continuity:ro" \
  -v /root/share/config/personality:/root/share/config/personality:ro \
  "${APIKEY_MOUNT[@]}" \
  "$IMAGE"

echo "[up] 5/5 冒烟测试 /api/health（v0.6 门禁开启时返回 401 亦算就绪）"
for i in $(seq 1 120); do
  code="$(curl -s -o "$PRODUCT_HEALTH_JSON" -w '%{http_code}' --noproxy '*' "http://127.0.0.1:${PORT}/api/health" || true)"
  if [ "$code" = "200" ] || [ "$code" = "401" ]; then
    echo "[up] OK: 容器已就绪 http://127.0.0.1:${PORT}（/api/health -> $code；401=门禁已开启）"
    cat "$PRODUCT_HEALTH_JSON"
    echo
    exit 0
  fi
  sleep 1
done
echo "[up] FAIL: 120 秒内 /api/health 未就绪，最近日志："
docker logs --tail 40 "$NAME" || true
exit 1
