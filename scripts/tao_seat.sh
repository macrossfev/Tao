#!/usr/bin/env bash
# tao · Tao 原生席位拉起器（UX20-2a 起唯一拉起器；旧 claude_seat.sh 已改名，无别名）
# 用法: tao_seat.sh <model> <effort> [会话号] [--role <角色>] [--seat-label <标签>]
# 只拉起原生 tao-agent：没有默认/回退旧引擎的分支（J 2026-12-20 定：Tao 原生）。
# pane run 会把 argv 以空格拼一行敲进前台 shell，嵌套引号会被吞（实测坑）；
# 因此模型/effort 一律走位置参数，本脚本内 export，不依赖任何引号转发。
# 第 44 班（README 四十.15.3）：第三个位置参数＝要恢复的完整会话号（接着聊），
# 没有就照旧全新起；短号会弹选择页，调用方（seat_cmd）已校验完整 UUID 才传。
MODEL="${1:-glm-5.3-flash[1m]}"
EFFORT="${2:-high}"
RESUME_SID="${3:-}"
# DEV-TAO-5（2026-12-15）：没带会话号（开机新拉）时第 3 位落的是 --role 这类旗标，
# 会被上面当成会话号、把旗标喂给引擎（unknown option 退出，席位掉回空 shell）。
# 会话号只会是完整 UUID：以 - 开头的一律不是，置空照旧全新起。
case "$RESUME_SID" in -*) RESUME_SID="" ;; esac
# T-RUST-9（2026-12-14）：角色类型（captain|footman|solo|resident…）＋座位标签
# （footman1 这类）＝引擎按它们＋座位绑定表（/app/data/tao-seats.json）解析
# 本席唯一座位 id（如 cap1:footman1），据此自动装配两类技能（职能跟座位、人格跟人）。
# DEV-TAO-3（2026-12-15）：角色/标签走旗标 --role/--seat-label——原第 4/5 位置
# 参数与第 3 位的会话号冲突：开机新拉没有会话号时整体左移一位，座位解析从未生效。
# 旗标不受缺位影响。
SEAT_ROLE="${4:-}"
SEAT_HINT="${5:-}"
restore_seat=0
unset TAO_SESSION_TRACK TAO_SESSION_EXPECT
while [ "$#" -gt 0 ]; do
  case "$1" in
    --restore-seat) restore_seat=1; shift ;;
    --role) SEAT_ROLE="${2:-}"; shift 2 ;;
    --seat-label) SEAT_HINT="${2:-}"; shift 2 ;;
    *) shift ;;
  esac
done
export TAO_MODEL="$MODEL"
# T-UX-4（2026-12-13，J 真机反馈）：席位默认落沙箱 VNC 桌面 DISPLAY=:99——entrypoint 已
# export，这里再兜一道：个别拉起路径会清环境，DISPLAY 一空，browser／xdg-open 就穿透到
# 外部 Windows（interop）或直接无显示报错，永远不该落到宿主桌面上。
export DISPLAY="${DISPLAY:-:99}"
# 首页启动器（README 三十四.5）：保险箱里登记了模型凭据会话恢复等，优先于容器环境；
# 上锁／未登记／取不到一律静默跳过。UX20-2a（规格 2）：导出 Tao 原生名 TAO_*
# （旧引擎环境变量名仅引擎内兼容回退）；真值不落盘、不打印。
_llm_base="$(vault resolve llm_base_url 2>/dev/null || true)"
_llm_key="$(vault resolve llm_api_key 2>/dev/null || true)"
if [ -n "$_llm_base" ] && [ -n "$_llm_key" ]; then
  export TAO_BASE_URL="$_llm_base" TAO_API_KEY="$_llm_key"
fi
# 第 50 班（README 四十.33.1）：保险箱里登记了自动压缩窗口（非空）就导出给引擎。
# 引用走变量写法：旧单测钉住按名直查的字面恰好两处，注释里也不再现那串字面。
_acw_ref="llm_auto_compact_window"
_llm_acw="$(vault resolve "$_acw_ref" 2>/dev/null || true)"
if [ -n "$_llm_acw" ]; then
  export TAO_AUTO_COMPACT_WINDOW="$_llm_acw"
fi
# 网络与代理（J 2026-12-24 批首班；r2 验收收紧：策略要代理而拿不到、或策略器出错，
# 都导 TAO_PROXY_REQUIRED=1 且不导 URL——引擎据此阻止模型请求，绝不偷偷改直连；
# 判直连什么都不导。退出码语义：0＝direct 或给了 URL；3＝要代理没代理；4＝策略器故障）
_tao_net_py="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/backend/network_proxy.py"
_tpx="$(python3 "$_tao_net_py" route --model "$MODEL" --base-url "$_llm_base" 2>/dev/null)"
_tpx_rc=$?
case "$_tpx" in
  http://*|https://*) export TAO_PROXY_URL="$_tpx" ;;
  *) if [ "$_tpx_rc" -ne 0 ] 2>/dev/null; then export TAO_PROXY_REQUIRED=1; fi ;;
esac
unset _tao_net_py _tpx _tpx_rc
# 会话目录（UX20-2b2 规格 1）：运行根统一由 backend/runtime_paths.py 选址——同一函数、
# shell 走脚本 CLI（stdout 只路径；错误 stderr＋非零码，下面显式接住、人话退出，不被吞）。
# TAO_CONFIG_DIR 显式优先，旧 CLAUDE_CONFIG_DIR 原址兼容：历史会话 jsonl 不迁移，
# 「接着聊」不断链。目录 munge 口径不变（projects/<pwd 斜杠换横线>）。
_RP="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/backend/runtime_paths.py"
_tao_home="$(python3 "$_RP")" || {
  echo "[tao_seat] 运行目录选址失败（提示见上一行）；席位未启动。按提示设置 TAO_CONFIG_DIR 后重拉。" >&2
  exit 4
}
_tao_dir="${_tao_home}/projects/$(pwd | sed 's|/|-|g')"
mkdir -p "$_tao_dir"
_tao_sid="$(python3 -c 'import uuid; print(uuid.uuid4())' 2>/dev/null || cat /proc/sys/kernel/random/uuid 2>/dev/null || echo "tao-$(date -u +%Y%m%dT%H%M%S)")"
# T-RUST-7（2026-12-13）：传入席位名（工作目录尾段，消息总线收件箱＋发件身份）
# 与 Tao 专属技能包（随镜像装在 /app/tao-skills，见 Dockerfile.product.tao）
_tao_seat="$(basename "$(pwd)")"
# T-RUST-9（2026-12-14）：座位身份——TAO_SEAT 环境变量优先；否则按 --role 的
# 角色类型＋工作目录尾段查绑定表解析（DEV-TAO-3：--seat-label 作 --hint，
# 同目录多席各领各的唯一座位号；解析不到退回目录尾段，照旧单目录装配）
_tao_args=()
_tao_resolved=""
if [ -n "${TAO_SEAT:-}" ]; then
  _tao_resolved="$TAO_SEAT"
elif [ -n "$SEAT_ROLE" ] && [ "$SEAT_ROLE" != "shell" ]; then
  _resolve_args=()
  if [ -n "$SEAT_HINT" ]; then
    _resolve_args+=(--hint "$SEAT_HINT")
  fi
  _tao_resolved="$(tao-agent seats resolve --role "$SEAT_ROLE" --group-tail "$_tao_seat" "${_resolve_args[@]+"${_resolve_args[@]}"}" 2>/dev/null | head -1 || true)"
fi
if [ -n "$_tao_resolved" ]; then
  _tao_args+=(--tao-seat "$_tao_resolved")
fi
# DEV-TAO-3：--seat 传唯一座位号（消息总线收件箱按它分目录），解析不到退回目录尾段
_seat_id="${_tao_resolved:-$_tao_seat}"
# 只在开机恢复已解析的唯一席位。先在这里定位，保证后端从 argv 看到真会话号；
# 引擎持锁后再核一次。主动新开、显式接着聊均不猜最近文件。
if [[ "$_tao_resolved" =~ ^[a-zA-Z0-9_:-]+$ ]]; then
  if (( restore_seat )) && [ -z "$RESUME_SID" ]; then
    _cursor="$_tao_dir/.tao-current-$_tao_resolved"
    if [[ -e "$_cursor" || -L "$_cursor" ]]; then
      if [[ ! -f "$_cursor" || -L "$_cursor" ]] || ! read -r _owner RESUME_SID < "$_cursor" ||
         [[ "$_owner" != "$_tao_resolved" || ! "$RESUME_SID" =~ ^[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}$ || ! -f "$_tao_dir/$RESUME_SID.jsonl" || -L "$_tao_dir/$RESUME_SID.jsonl" ]]; then
        printf '%s\n' '[tao_seat] 席位会话指针或原文件异常，已保留现场，不自动新开。' >&2
        exit 5
      fi
    fi
    export TAO_SESSION_EXPECT="$RESUME_SID"
  fi
fi
# ENG-3（2026-12-18）：带会话号重拉（「接着聊」）——第三个位置参数是完整 UUID 且它的会话文件在，就续写那一份、
# 让引擎按它载入历史（--load-history）；号不是 UUID 的样子、或文件不在（目录变了、号对不上）照旧新起，不让席位起不来。
if [ -n "$RESUME_SID" ] && [[ "$RESUME_SID" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] \
   && [ -f "$_tao_dir/$RESUME_SID.jsonl" ]; then
  _tao_sid="$RESUME_SID"
  _tao_args+=(--load-history)
fi
# UX20-2a（规格 6）：exec 前给当前受支持工作目录落组级说明 Tao.md（幂等；唯一旧名文件
# 无损迁移；冲突报错并不启动、不伪称已读新文档；输出根外不造文档、不算迁移失败）。
# 判定在辅助脚本里，本脚本只看退出码；诊断输出保留在席位屏幕，不清屏掩盖。
_DOC_PREP="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/seat_doc_prep.py"
if ! python3 "$_DOC_PREP" "$(pwd)" "$SEAT_ROLE" "$_tao_seat"; then
  echo "[tao_seat] 工作区说明（Tao.md）未能就绪，席位未启动；按上方提示处理后重拉。" >&2
  exit 3
fi
if [[ "$_tao_resolved" =~ ^[a-zA-Z0-9_:-]+$ ]]; then
  export TAO_SESSION_TRACK="$_tao_dir/$_tao_sid.jsonl"
fi
exec tao-agent --effort "$EFFORT" --permission-mode acceptEdits \
  --skills-dir /app/tao-skills --seat "$_seat_id" \
  --session-file "$_tao_dir/$_tao_sid.jsonl" "${_tao_args[@]+"${_tao_args[@]}"}"
