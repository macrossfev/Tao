#!/usr/bin/env bash
# tao v0.2 容器入口：
# 隔离 herdr server → 运行目录统一选址（TAO_CONFIG_DIR）→ 技能/子代理软链同步 →
# seed 5 席 → 前台 uvicorn（UX20-2b2：原生唯一初始化，旧引擎初始化分支已移除）
# 红线自证：全部写入均在 /app/runtime、/tmp 与 /share（读写挂载，容器内），不写任何 :ro 挂载。
# v0.10：/share/llmwiki 独立知识库出厂初始化（幂等补缺，绝不覆盖用户/席位沉淀内容）。
set -euo pipefail

# v0.27（README 四十.34.2）：WSL2 版 env 兜底——docker export 的 rootfs 不带镜像 ENV
# 元数据（PATH 里的 /app/bin、LANG、TZ 都随镜像层走），由本脚本兜底；仅在未设置时给
# 默认值，绝不覆盖 docker run -e 或 scripts/wsl_start.sh 传入的值。
# STUDIO_AUTH_REQUIRED 不在这里兜底（保持原逻辑：WSL 包装层 scripts/wsl_start.sh 显式传 0）。
case ":${PATH:-}:" in
  *:/app/bin:*) ;;
  *) export PATH="/app/bin:${PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}" ;;
esac
export LANG="${LANG:-C.UTF-8}"
export TZ="${TZ:-Asia/Shanghai}"

export HOME=/tmp/herdr-sandbox-home
export HERDR_CONFIG_PATH=/tmp/herdr-sandbox-home/config.toml
export HERDR_SOCKET_PATH=/tmp/herdr-sandbox-home/herdr.sock
# UX20-2b2（规格 2）：原生唯一——无 tao-agent 不回落旧引擎，启动服务前人话失败。
if [ ! -x /usr/local/bin/tao-agent ]; then
  echo "[entrypoint] FATAL: 原生引擎 /usr/local/bin/tao-agent 不存在（本入口只拉起原生 Tao），拒绝启动" >&2
  exit 1
fi
# 运行入口统一导出 tao；旧传值（STUDIO_ENGINE=claude 等）不再启用旧引擎。
export STUDIO_ENGINE=tao

# UX20-2b2（规格 1）：运行目录统一选址（同一函数的脚本 CLI；非零码＋人话，不吞）。
# 选定后导出 TAO_CONFIG_DIR 供全部子进程沿用；本脚本不再设置旧变量。
_tao_home="$(python3 /app/backend/runtime_paths.py)" || {
  echo "[entrypoint] FATAL: 运行目录选址失败（提示见上一行），拒绝启动" >&2
  exit 1
}
export TAO_CONFIG_DIR="$_tao_home"
unset CLAUDE_CONFIG_DIR || true
export QUERY_ALL_LOG=/tmp/query-all.log
export TZ=Asia/Shanghai
# UX20-2b2（规格 2）：CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC 仅为旧引擎而设，已删；
# 其余通用变量不顺手清理。
export DISABLE_TELEMETRY=1
export DISABLE_AUTOUPDATER=1   # 引擎版本由镜像钉死，不自我更新（v0.16）

mkdir -p "$HOME" /app/data "$TAO_CONFIG_DIR/skills" "$TAO_CONFIG_DIR/agents" \
  "$TAO_CONFIG_DIR/projects"

# ---------- v0.7 /share 用户数据区（宿主挂载，读写；幂等仅补缺，绝不覆盖用户文件） ----------
SHARE=/share
mkdir -p "$SHARE"/cap1 "$SHARE"/solo1 "$SHARE"/resident "$SHARE"/download "$SHARE"/config
if [ ! -f "$SHARE/README.txt" ]; then
  cat > "$SHARE/README.txt" <<'EOF'
AI工作区说明（/share）
======================

这个文件夹由 Tao 工作台沙箱与你双向同步（Syncthing）。你在桌面同步夹里
看到的，就是沙箱内各 AI 席位的实时工作区；你放进来的文件，AI 也能直接读到。

各目录用途：
  cap1/      cap1 队长与 footman1、footman2 的工作目录（日程表、文档等产出落这里）
  solo1/     solo1 单人席的工作目录
  resident/  vnc、wiki、mechanics 常驻席的工作目录
  download/  你想给 AI 的文件放这里；AI 给你的交付物也可能放这里
  config/    你的个人配置（AI 可能按需读取）
  llmwiki/   本系统自建知识库（AI 席位动手前先查、收工过入库闸投条目，wiki 席分拣）

怎么同步到桌面：
  打开网页顶部「🔄 同步到桌面」，复制设备 ID 或扫码，在你电脑的 Syncthing
  客户端里「添加远程设备」粘贴，回网页点「✅ 接纳」，桌面即出现「AI工作区」。
  同步是双向的：你在桌面上改文件、拖文件进来，沙箱内同样生效。
  若 Syncthing 提示「文件夹已更改」，请点确认（路径或类型升级后会出现一次）。

注意事项：
  - 席位的系统说明文件（Tao.md）不会同步到你的桌面，属正常现象。
  - 误删的文件可在 Syncthing 的版本控制里找回（保留 5 天）。
EOF
fi
for d in cap1 solo1 resident download config; do
  if [ ! -f "$SHARE/$d/说明.txt" ]; then
    case "$d" in
      cap1)     txt="cap1 队长与 footman1/footman2 的工作目录：日程表、文档等产出落这里。" ;;
      solo1)    txt="solo1 单人席的工作目录。" ;;
      resident) txt="vnc、wiki、mechanics 常驻席的工作目录。" ;;
      download) txt="把你想给 AI 的文件放到这里；AI 也会把交付物放这里。" ;;
      config)   txt="你的个人配置目录。" ;;
    esac
    printf '%s\n' "$txt" > "$SHARE/$d/说明.txt"
  fi
done
echo "[entrypoint] /share 结构就绪（仅补缺，未覆盖用户文件）"

# ---------- v0.10 /share/llmwiki 独立知识库（幂等补缺，文件已存在绝不覆盖；零宿主私有信息） ----------
LLWIKI="$SHARE/llmwiki"
mkdir -p "$LLWIKI"/notes "$LLWIKI"/raw/done "$LLWIKI"/_meta
if [ ! -e "$LLWIKI/notes/00-Tao本实例操作边界.md" ]; then
  cat > "$LLWIKI/notes/00-Tao本实例操作边界.md" <<'TAO_LOCAL_RULES'
---
title: Tao 本实例操作边界
type: procedure
---
## 本实例的适用范围

只在当前 Tao 的工作区、知识库与授权工具内办事。先核对本席身份、实际文件、权限和可用工具；历史资料只能作依据，旧环境的机器、路径、定时任务和授权都不继承。用户保留的决定和更严格的限制不因迁移解除。

- 网页、下载页面、图形软件、作图和界面验证仅在本实例 VNC 看屏执行。先读 `desktop-browser`，用 `studio-desk status` 确认可用与放行。仅获授权的桌面席可操作，不借用外部设备、不改显示号、不用无头或接口绕行。登录、验证码由用户亲办。未放行或缺工具就停，禁止自行开通。
- 纯文件、计算、检索、协作使用本实例原生工具；工作路径从当前目录和实际挂载确定。正式工单走 `tao-agent dispatch`，用当前绑定的席位号，不照抄历史地址或跨组占用执行席。
- 新建或修订 Skill、SOP、note 时写清适用场景、能力与授权前提、操作、成功判据、失败停点及证据。用角色、相对路径和现场查法代替固定机器、账号、端口、会话号和坐标。迁入资料不自动成为现行规程；没有在本实例验证的步骤注明待核。不要记录凭据、聊天原文或登录状态。

## 知识库

新任务、跨域或异常先 WikiSearch 一词起查，WikiRead 核对来源、时点、适用性和权限。查不到说实际查词与缺口，不当作无解。工具不可用时只在本实例已配置的库内查阅。可复用的新事实、经验或勘误用 WikiRawPut 投 raw/，普通席不直写 notes/。只有获用户指令的知识库席可分拣；先核对本库 `_meta/sop-分拣.md`。档案只在本实例已启用档案库时按本库登记规程处理，不能假定原附件存在。
TAO_LOCAL_RULES
fi

# v0.22：notes/00-使用指南.md 出厂自有整文件（两层说明），统一走下方
# 「档案库出厂升级段」的 --whole 落盘（单一真源，见 EOF_FACTORY_GUIDE_V2）。

if [ ! -f "$LLWIKI/_meta/sop-收录.md" ]; then
  cat > "$LLWIKI/_meta/sop-收录.md" <<'EOF_LLWIKI_IN'
---
title: 入库闸规程（收工必过）
type: procedure
tags: [知识库, 收录, 规程]
created: 2026-12-04
updated: 2026-12-05
status: active
---

# 入库闸规程（收工必过）

收工前自问三问：

1. 这条经验换个任务还用得上吗？（可复用做法 / 踩坑根因 / 定下的口径）
先按本库 notes/00-Tao本实例操作边界.md 检查工具、授权与 VNC 适用性。
2. 库里是不是已经有了？（先 `bash /share/llmwiki/_meta/query.sh <关键词>` 查一遍）
3. 有没有敏感信息？（有就脱敏或干脆不写）

有可留内容 → 写一条投 `raw/` 收件箱：

- **只写 `raw/`，严禁直写 `notes/`**（notes/ 归 wiki 席分拣后写入）。
- 文件命名：`raw/YYYY-MM-DD-HHMMSS-<席名>-<slug>.md`（时间取写条目时刻）。
- frontmatter 模板（必填）：

        ---
        title: 一句话说清这条讲什么
        type: note        # note=经验/坑；procedure=可复跑的规程
        tags: [相关标签]
        seat: <席名>
        created: YYYY-MM-DD
        updated: YYYY-MM-DD
        status: active
        ---

- 正文写全：背景、症状、根因、解法、证据（命令与输出要点），后来人照着能复现。
- 脱敏红线：不写口令、令牌、密钥、内网地址、账号与真实人名；凭据一律写代码
  `{{vault:名字}}`（口径见下方「密钥口径」出厂块，不确定名字就留空并在条目里说明）。
- 条目落盘后提交一次版本：`bash /share/llmwiki/_meta/commit.sh "wiki: 收录 N 条 raw"`。
- 没有值得留的内容：收工语里写一句「本轮无可入库」即可，**不硬凑**。

<!-- studio-factory: sop-收录 v=2 -->
## 密钥口径（v2 · 入库自动替换）

- 入库自动替换：条目里的密钥原文由 `commit.sh` 提交前自动换成 `{{vault:名字}}` 代码，
  不必再人工搜密钥特征词。
- 写条目时直接用 `{{vault:名字}}`；不确定名字就留空，并在条目里说明待主人登记。
- 条目落盘后提交一次版本：`bash /share/llmwiki/_meta/commit.sh "wiki: 收录 N 条 raw"`。
<!-- studio-factory-end -->

<!-- studio-factory: sop-收录-交档案 v=1 -->
## 交档案（v0.22 · 档案库）

- 有原件（PDF）要留档：PDF 原件放 `/share/llmwiki/sources/_inbox/<席位>/`
  （没有自己席位的目录就以席位名新建；主人的入档口是 `_inbox/主人/`），
  同目录放 `入档单.md`，一件一行：`文件名｜大类｜它是什么｜什么时候来查它｜来源`。
- 大类只有**文献、书籍**两类；非 PDF 不算档案，不进入档口。
- 登记入档（发编号、搬件、写封面与登记表）归 wiki 席。
<!-- studio-factory-end -->
EOF_LLWIKI_IN
fi

if [ ! -f "$LLWIKI/_meta/sop-分拣.md" ]; then
  cat > "$LLWIKI/_meta/sop-分拣.md" <<'EOF_LLWIKI_SORT'
---
title: 分拣提升规程（wiki 席专用）
type: procedure
tags: [知识库, 分拣, 规程]
created: 2026-12-04
updated: 2026-12-04
status: active
---

# 分拣提升规程（wiki 席专用）

wiki 席收到「分拣/整理」指令时按本规程走：

只将符合本库 notes/00-Tao本实例操作边界.md 的内容提升为现行规程；工具或权限未核实就留待核。
1. **扫描收件箱**：列出 `/share/llmwiki/raw/*.md` 待分拣条目（跳过 `raw/done/`）。
2. **逐条核对**：
   - 用 `bash /share/llmwiki/_meta/query.sh <关键词>` 查 `notes/` 是否已有同主题页；
   - 内容冲突 → 以新条目为准更新旧页，并标注「已过时/被取代」；
   - 内容重复 → 合并进既有页，不新建重复页。
3. **提升进 `notes/`**：合并或新建正式页，frontmatter 齐全
   （title/type/tags/created/updated/status），`updated` 改为分拣当日。
4. **归档原条目**：处理完把原文件移到 `/share/llmwiki/raw/done/`（保留原始记录，收件箱清空）。
5. **提交版本**：调一次 `bash /share/llmwiki/_meta/commit.sh "wiki: 分拣 N 条进 notes"`。
6. **汇报**：报一句本轮分拣几条、提升几条、归档几条。

红线：分拣也要过脱敏红线，发现敏感信息先脱敏再提升；拿不准的条目留在 `raw/` 不动并注明原因。

<!-- studio-factory: sop-分拣-登记入档 v=1 -->
## 登记入档（v0.22 · 档案库）

0. **登记入档**（分拣前先做；主人说「登记档案」时也单独跑）：
   `python3 /share/llmwiki/_meta/archive/archive.py ingest`
   ——把各入档口（`sources/_inbox/<席位>/`）里带入档单的 PDF 原件登记进档案库
   （发编号、搬进大类目录、写封面与全文、记登记表），汇报一句入档与跳过件数；
   跳过原因看工具输出（缺入档单／大类不在表／不是 PDF／同内容重复）。
<!-- studio-factory-end -->
EOF_LLWIKI_SORT
fi

if [ ! -f "$LLWIKI/_meta/词表.md" ]; then
  cat > "$LLWIKI/_meta/词表.md" <<'EOF_LLWIKI_VOCAB'
---
title: 词表（type 与基础分类标签）
type: note
tags: [知识库, 词表]
created: 2026-12-04
updated: 2026-12-04
status: active
---

# 词表

## type（页面类型，只有两种）

| type | 含义 |
|---|---|
| `note` | 经验、坑、结论、口径类记录 |
| `procedure` | 可复跑的规程、SOP、步骤说明（查库命中优先照办） |

## 基础分类标签（tags 备选）

- 场景：`知识库`、`入门`、`规程`、`排障`、`口径`
- 主题：`终端`、`网络`、`桌面`、`文件`、`运维`

标签不求全，先小后大；同一页 1～4 个即可。
EOF_LLWIKI_VOCAB
fi

# v0.22：query.sh 出厂自有整文件（新版三处检索），首装与升级统一走下方
# 「档案库出厂升级段」的 --whole 落盘（单一真源，见 EOF_FACTORY_QUERY_V2）；
# 落盘后的 chmod 也在该段（整文件替换后保持可执行）。
echo "[entrypoint] /share/llmwiki 独立知识库就绪（出厂补缺，未覆盖已有内容）"

# ---------- v0.15.2 wiki 规程出厂文件（版本标记落盘：换了产品语义就同步旧产物） ----------
# 落盘逻辑（不再「存在即跳过」）：出厂自有内容带 <!-- studio-factory: <名> v=N --> 版本标记；
# 标记缺失时按旧版出厂原文定位替换（主人自己加的段落保留在块外），版本低于当前只换块。
# 幂等：同一内容重建两次结果相同。宿主可单测（tests/test_v0152.py 抽取本段真源跑）。
cat > /tmp/studio_factory_ensure.py <<'PYEOF_FACTORY'
#!/usr/bin/env python3
"""studio 出厂规程块版本化落盘（entrypoint 专用；幂等）.

用法:
  studio_factory_ensure.py <path> <name> <version> <new_block> [legacy ...]
    块模式：文件不存在 → 写入出厂块（首行须是 <name> 的版本标记，末行
    studio-factory-end）；已有同名出厂块：v >= 当前 → 原样不动（幂等根），
    v < 当前 → 只换块，块外内容保留；无标记：按参数顺序找旧版出厂原文，
    命中第一处即换成出厂块（主人段落保留在块外）；一个都不命中 → 原样不动
    （视为主人自有内容，只报一行日志）。
  studio_factory_ensure.py --append <path> <name> <version> <new_block>
    追加模式（v0.22）：文件不存在 → 写入块；文件里已有 <name> 的出厂块
    → 原样不动（幂等根）；没有该块 → 追加到文末（给已有文件加全新块用）。
  studio_factory_ensure.py --whole <path> <name> <version> <new_file> [legacy ...]
    整文件模式（v0.22，出厂自有、主人不该改的文件）：目标不存在 → 写入新版；
    带 <name> 版本标记且 v >= 当前 → 原样不动（幂等根）；带标记且 v < 当前
    → 整文件替换；无标记：内容与某个旧版出厂原文（legacy）完全一致 → 整文件
    替换，否则视为主人改过的内容 → 原样不动并打一行日志。
"""
import pathlib
import re
import sys


def _ensure_dir(p):
    p.parent.mkdir(parents=True, exist_ok=True)


def _write(p, text):
    tmp = p.with_name(p.name + ".factory.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)


def _block_marker_rx(name):
    return re.compile(r"<!--\s*studio-factory:\s*" + re.escape(name)
                      + r"\s+v=(\d+)\s*-->")


def _whole_marker_rx(name):
    # sh/py 用 `# studio-factory: name v=N`，md 用 `<!-- studio-factory: name v=N -->`
    return re.compile(r"(?:^|\n)(?:#\s*|<!--\s*)studio-factory:\s*"
                      + re.escape(name) + r"\s+v=(\d+)\s*(?:-->|\s)", re.S)


def main(argv):
    mode = "block"
    if argv and argv[0] in ("--append", "--whole"):
        mode = argv[0].lstrip("-")
        argv = argv[1:]
    path, name, version, src_file, *legacies = argv
    version = int(version)
    new_text = pathlib.Path(src_file).read_text(encoding="utf-8")
    p = pathlib.Path(path)

    if mode == "append":
        first = new_text.splitlines()[0] if new_text else ""
        if not _block_marker_rx(name).match(first):
            print(f"[factory] {src_file} 首行不是 {name} 的版本标记，拒绝写入",
                  file=sys.stderr)
            return 2
        if not p.exists():
            _ensure_dir(p)
            _write(p, new_text)
            print(f"[factory] {path}: 出厂块已写入 (v{version})")
            return 0
        cur = p.read_text(encoding="utf-8")
        if _block_marker_rx(name).search(cur):
            return 0  # 已有该块：不动（幂等根）
        if cur and not cur.endswith("\n"):
            cur += "\n"
        _write(p, cur + "\n" + new_text)
        print(f"[factory] {path}: 出厂块 {name} 已追加到文末 (v{version})")
        return 0

    if mode == "whole":
        m = _whole_marker_rx(name).search(new_text)
        if not m:
            print(f"[factory] {src_file} 没有 {name} 的版本标记，拒绝写入",
                  file=sys.stderr)
            return 2
        if not p.exists():
            _ensure_dir(p)
            _write(p, new_text)
            print(f"[factory] {path}: 出厂整文件已写入 ({name} v{version})")
            return 0
        cur = p.read_text(encoding="utf-8")
        cm = _whole_marker_rx(name).search(cur)
        if cm:
            if int(cm.group(1)) >= version:
                return 0  # 已是当前或更新版本：不动（幂等根）
            _write(p, new_text)
            print(f"[factory] {path}: {name} v{cm.group(1)} -> v{version}（整文件替换）")
            return 0
        for lf in legacies:  # 无标记：与旧版出厂原文完全一致才换
            lt = pathlib.Path(lf).read_text(encoding="utf-8")
            if lt and cur == lt:
                _write(p, new_text)
                print(f"[factory] {path}: 旧版出厂整文件已替换为 {name} v{version}")
                return 0
        print(f"[factory] {path}: 非出厂原文（视为主人改过的内容），原样不动")
        return 0

    # 块模式（既有行为）
    first = new_text.splitlines()[0] if new_text else ""
    if not re.match(r"<!--\s*studio-factory:\s*" + re.escape(name)
                    + r"\s+v=\d+\s*-->\s*$", first):
        print(f"[factory] {src_file} 首行不是 {name} 的版本标记，拒绝写入",
              file=sys.stderr)
        return 2
    rx = re.compile(r"<!--\s*studio-factory:\s*" + re.escape(name)
                    + r"\s+v=(\d+)\s*-->.*?<!--\s*studio-factory-end\s*-->\n?", re.S)
    if not p.exists():
        _ensure_dir(p)
        _write(p, new_text)
        print(f"[factory] {path}: 出厂块已写入 (v{version})")
        return 0
    cur = p.read_text(encoding="utf-8")
    m = rx.search(cur)
    if m:
        if int(m.group(1)) >= version:
            return 0  # 已是当前或更新版本：不动（幂等根）
        _write(p, cur[:m.start()] + new_text + cur[m.end():])
        print(f"[factory] {path}: 出厂块 v{m.group(1)} -> v{version}（块外内容保留）")
        return 0
    for lf in legacies:  # 旧版出厂原文（按参数顺序找第一处命中）
        lt = pathlib.Path(lf).read_text(encoding="utf-8")
        if lt and lt in cur:
            _write(p, cur.replace(lt, new_text, 1))
            print(f"[factory] {path}: 旧版出厂段落已同步为 v{version}")
            return 0
    print(f"[factory] {path}: 未发现出厂自有段落（视为主人内容），原样不动")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PYEOF_FACTORY

# sop-凭据.md v2（代码表版四条：wiki 只写 {{vault:名字}}／主人面板登记／vault resolve
# 取用／commit.sh 自动替换＋每月全库扫描）。整页出厂自有；旧版整页原文做迁移锚。
cat > /tmp/factory-sop-凭据-v2.md <<'EOF_FACTORY_CRED_V2'
<!-- studio-factory: sop-凭据 v=2 -->
---
title: 凭据规程（密钥代码表版）
type: procedure
tags: [知识库, 凭据, 规程]
created: 2026-12-05
updated: 2026-12-05
status: active
---

# 凭据规程（密钥代码表版）

1. 凭据在 wiki 里只能写代码：`{{vault:名字}}`（名字对应「🔑 密钥库」面板的代码表）；
   wiki、raw、notes、席位说明与产出文件一律不放真值。
2. 新凭据由主人在网页「🔑 密钥库」面板登记；席位不得自行登记，也不得读取
   `/share/config/sops/` 下任何文件内容。
3. 取用走 `vault resolve <名字>`（真值只在取用进程的内存里）；未解锁时请主人
   在网页输口令解锁。
4. 入库由 `commit.sh` 自动替换（密钥原文落盘前换成代码）；全库扫描每月一次
   （网页「🔑 密钥库」→「扫描 wiki」）。
<!-- studio-factory-end -->
EOF_FACTORY_CRED_V2
cat > /tmp/factory-sop-凭据-legacy.md <<'EOF_FACTORY_CRED_OLD'
---
title: 凭据规程（保险箱指针，不含真值）
type: procedure
tags: [知识库, 凭据, 规程]
created: 2026-12-05
updated: 2026-12-05
status: active
---

# 凭据规程（保险箱指针，不含真值）

1. 凭据只放 sops 加密文件（`/share/config/sops/feishu.env.sops`，0600）；
   wiki、raw、notes、席位说明与产出文件一律不放真值。
2. 取用路径：主人在网页「💬 飞书」面板输入口令解锁（`POST /api/secrets/unlock`）；
   席位不得自行解密，也不得读取 `/share/config/sops/` 下任何文件内容。
3. wiki 提到凭据只写指针：格式「在 /share/config/sops/ 下的 X」，不写值。
4. 收工入库闸增补：落 `raw/` 前搜密钥特征词（`SECRET`、`TOKEN`、`PASSWORD`、
   `AGE-SECRET-KEY`、`app_secret`），命中一律改成指针。
EOF_FACTORY_CRED_OLD
python3 /tmp/studio_factory_ensure.py "$LLWIKI/_meta/sop-凭据.md" "sop-凭据" 2 \
  /tmp/factory-sop-凭据-v2.md /tmp/factory-sop-凭据-legacy.md \
  || echo "[entrypoint] sop-凭据.md 出厂同步失败（继续启动）"

# sop-收录.md v2：v0.13「搜密钥特征词」增补段（及旧底稿里的同口径句）换成代码表口径；
# 主人自己加的段落保留。新装底稿（上方 heredoc）已内嵌 v2 块，走「标记在 → 不动」。
cat > /tmp/factory-sop-收录-v2.md <<'EOF_FACTORY_IN_V2'
<!-- studio-factory: sop-收录 v=2 -->
## 密钥口径（v2 · 入库自动替换）

- 入库自动替换：条目里的密钥原文由 `commit.sh` 提交前自动换成 `{{vault:名字}}` 代码，
  不必再人工搜密钥特征词。
- 写条目时直接用 `{{vault:名字}}`；不确定名字就留空，并在条目里说明待主人登记。
- 条目落盘后提交一次版本：`bash /share/llmwiki/_meta/commit.sh "wiki: 收录 N 条 raw"`。
<!-- studio-factory-end -->
EOF_FACTORY_IN_V2
cat > /tmp/factory-sop-收录-legacy1.md <<'EOF_FACTORY_IN_OLD1'
## 增补（v0.13 凭据红线与版本提交）

- 落条目前搜密钥特征词：`SECRET`、`TOKEN`、`PASSWORD`、`AGE-SECRET-KEY`、`app_secret`；
  命中一律改成指针（只写「在 /share/config/sops/ 下的 X」），不写真值。
- 条目落盘后提交一次版本：`bash /share/llmwiki/_meta/commit.sh "wiki: 收录 N 条 raw"`。
EOF_FACTORY_IN_OLD1
cat > /tmp/factory-sop-收录-legacy2.md <<'EOF_FACTORY_IN_OLD2'
落条目前搜密钥特征
  （`SECRET`、`TOKEN`、`PASSWORD`、`AGE-SECRET-KEY`、`app_secret`），命中一律改成指针
  （只写「在 /share/config/sops/ 下的 X」，不写真值）。
EOF_FACTORY_IN_OLD2
python3 /tmp/studio_factory_ensure.py "$LLWIKI/_meta/sop-收录.md" "sop-收录" 2 \
  /tmp/factory-sop-收录-v2.md /tmp/factory-sop-收录-legacy1.md /tmp/factory-sop-收录-legacy2.md \
  || echo "[entrypoint] sop-收录.md 出厂同步失败（继续启动）"

# 既有 sop-分拣.md 增补（v0.13）：分拣完调 commit.sh；幂等
if [ -f "$LLWIKI/_meta/sop-分拣.md" ] && ! grep -q "commit.sh" "$LLWIKI/_meta/sop-分拣.md"; then
  cat >> "$LLWIKI/_meta/sop-分拣.md" <<'EOF_LLWIKI_SORT_PATCH'

## 增补（v0.13）

5.5. **提交版本**：分拣/归档完成后调一次
   `bash /share/llmwiki/_meta/commit.sh "wiki: 分拣 N 条进 notes"`。
EOF_LLWIKI_SORT_PATCH
fi

# query.sh 默认排除 /share/config/：检索只扫 notes/、raw/ 与 _meta/（本就不在库内，写明以防软链）
if [ -f "$LLWIKI/_meta/query.sh" ] && ! grep -q "share/config" "$LLWIKI/_meta/query.sh"; then
  cat >> "$LLWIKI/_meta/query.sh" <<'EOF_QUERY_PATCH'

# v0.13：检索只扫 notes/、raw/ 与 _meta/；/share/config/（凭据保险箱）与全库软链不读不列。
# 若库内出现指向库外的软链，glob 只收 .md 常规文件路径，凭据目录默认排除。
EOF_QUERY_PATCH
fi
# v0.13：检索范围补 _meta/（sop-凭据.md 等规程页要能被「凭据」命中）
if [ -f "$LLWIKI/_meta/query.sh" ] && ! grep -q "'notes', 'raw', '_meta'" "$LLWIKI/_meta/query.sh"; then
  sed -i "s/for sub in ('notes', 'raw'):/for sub in ('notes', 'raw', '_meta'):/" "$LLWIKI/_meta/query.sh"
  sed -i 's/检索顺序 notes\/ → raw\/（跳过 raw\/done\/）/检索顺序 notes\/ → raw\/ → _meta\/（跳过 raw\/done\/）/' "$LLWIKI/_meta/query.sh"
fi
# ---------- v0.22 档案库（README 三十三）：独立知识库两层化，出厂与升级 ----------
# 新增：sources/ 骨架与入档口（archive.py init）、archive.py 工具、.gitignore PDF 规则；
# 升级：query.sh v2（三处检索）与 notes/00-使用指南.md v2（两层说明）出厂自有整文件
#       版本化替换（主人改过的原样不动并打日志）；sop-收录.md 追加「交档案」块、
#       sop-分拣.md 追加「登记入档」块（无该块就追加到文末）。
# 幂等：同一数据卷重复启动结果相同；首装（文件不存在）与旧安装走同一路径。
cat > /tmp/factory-query-v2.md <<'EOF_FACTORY_QUERY_V2'
#!/usr/bin/env bash
# studio-factory: query v=2
# /share/llmwiki/_meta/query.sh — 独立知识库检索（纯 python3，零外部依赖）
# 用法: bash query.sh <关键词1> [关键词2 ...]   多词 AND；大小写不敏感
# v0.22：检索三处 —— notes/ → raw/（跳过 raw/done/）→ sources/ 各大类目录里的封面 md
set -euo pipefail
if [ "$#" -eq 0 ]; then
  echo "用法: bash $0 <关键词1> [关键词2 ...]"
  echo "说明: 多个关键词为 AND；大小写不敏感；检索顺序 notes/ → raw/ → _meta/ →"
  echo "      sources/ 各大类目录里的封面 md（跳过 raw/done/ 与 sources/_inbox/ 等下划线目录）。"
  echo "      /share/config/（凭据保险箱）不读不列。"
  exit 1
fi
WIKI_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 - "$WIKI_ROOT" "$@" <<'PYEOF'
import sys, os, glob

wiki = sys.argv[1]
keywords = [k.lower() for k in sys.argv[2:]]

def front_meta(text):
    meta = {}
    if text.startswith('---'):
        lines = text.splitlines()
        if lines and lines[0].strip() == '---':
            for ln in lines[1:]:
                s = ln.strip()
                if s == '---':
                    break
                if ':' in s:
                    k, v = s.split(':', 1)
                    meta[k.strip().lower()] = v.strip()
    return meta

def body_of(text):
    if text.startswith('---'):
        parts = text.split('---', 2)
        if len(parts) >= 3:
            return parts[2]
    return text

paths = []
for sub in ('notes', 'raw', '_meta'):
    paths.extend(sorted(glob.glob(os.path.join(wiki, sub, '*.md'))))
# v0.22：档案库封面 md（sources/<大类>/*.md；_inbox 等下划线目录不入索引）
for p in sorted(glob.glob(os.path.join(wiki, 'sources', '*', '*.md'))):
    if os.path.basename(os.path.dirname(p)).startswith('_'):
        continue
    paths.append(p)

rows = []
seen = set()
for p in paths:
    if not os.path.isfile(p) or p in seen or os.sep + 'done' + os.sep in p:
        continue
    seen.add(p)
    try:
        with open(p, 'r', encoding='utf-8') as f:
            text = f.read()
    except OSError:
        continue
    low = text.lower()
    if not all(k in low for k in keywords):
        continue
    meta = front_meta(text)
    body = body_of(text)
    snippet = ''
    for ln in body.splitlines():
        s = ln.strip()
        if s and any(k in s.lower() for k in keywords):
            snippet = s
            break
    if not snippet:
        for ln in body.splitlines():
            s = ln.strip()
            if s:
                snippet = s
                break
    rows.append((os.path.relpath(p, wiki), meta.get('type', '-'),
                 meta.get('updated', '-'), meta.get('title', '-'),
                 snippet.replace('\t', ' ')[:80]))

if not rows:
    print('无命中，可砍词换说法再查')
    sys.exit(0)

print('path\ttype\tupdated\ttitle\tsnippet')
for r in rows:
    print('\t'.join(r))
PYEOF
EOF_FACTORY_QUERY_V2
# 旧版 query.sh 出厂原文（v0.13 patch 跑完的成品形态）＝升级迁移锚；
# 主人改过的（与锚不一致）原样不动。
cat > /tmp/factory-query-legacy.md <<'EOF_FACTORY_QUERY_LEGACY'
#!/usr/bin/env bash
# /share/llmwiki/_meta/query.sh — 独立知识库检索（纯 python3，零外部依赖）
# 用法: bash query.sh <关键词1> [关键词2 ...]   多词 AND；大小写不敏感；先 notes/ 再 raw/（跳过 raw/done/）
set -euo pipefail
if [ "$#" -eq 0 ]; then
  echo "用法: bash $0 <关键词1> [关键词2 ...]"
  echo "说明: 多个关键词为 AND；大小写不敏感；检索顺序 notes/ → raw/ → _meta/（跳过 raw/done/）。"
  exit 1
fi
WIKI_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 - "$WIKI_ROOT" "$@" <<'PYEOF'
import sys, os, glob

wiki = sys.argv[1]
keywords = [k.lower() for k in sys.argv[2:]]

def front_meta(text):
    meta = {}
    if text.startswith('---'):
        lines = text.splitlines()
        if lines and lines[0].strip() == '---':
            for ln in lines[1:]:
                s = ln.strip()
                if s == '---':
                    break
                if ':' in s:
                    k, v = s.split(':', 1)
                    meta[k.strip().lower()] = v.strip()
    return meta

def body_of(text):
    if text.startswith('---'):
        parts = text.split('---', 2)
        if len(parts) >= 3:
            return parts[2]
    return text

rows = []
seen = set()
for sub in ('notes', 'raw', '_meta'):
    for p in sorted(glob.glob(os.path.join(wiki, sub, '*.md'))):
        if not os.path.isfile(p) or p in seen or os.sep + 'done' + os.sep in p:
            continue
        seen.add(p)
        try:
            with open(p, 'r', encoding='utf-8') as f:
                text = f.read()
        except OSError:
            continue
        low = text.lower()
        if not all(k in low for k in keywords):
            continue
        meta = front_meta(text)
        body = body_of(text)
        snippet = ''
        for ln in body.splitlines():
            s = ln.strip()
            if s and any(k in s.lower() for k in keywords):
                snippet = s
                break
        if not snippet:
            for ln in body.splitlines():
                s = ln.strip()
                if s:
                    snippet = s
                    break
        rows.append((os.path.relpath(p, wiki), meta.get('type', '-'),
                     meta.get('updated', '-'), meta.get('title', '-'),
                     snippet.replace('\t', ' ')[:80]))

if not rows:
    print('无命中，可砍词换说法再查')
    sys.exit(0)

print('path\ttype\tupdated\ttitle\tsnippet')
for r in rows:
    print('\t'.join(r))
PYEOF

# v0.13：检索只扫 notes/ 与 raw/；/share/config/（凭据保险箱）与全库软链不读不列。
# 若库内出现指向库外的软链，glob 只收 .md 常规文件路径，凭据目录默认排除。
EOF_FACTORY_QUERY_LEGACY
cat > /tmp/factory-guide-v2.md <<'EOF_FACTORY_GUIDE_V2'
---
title: 知识库使用指南
type: procedure
tags: [知识库, 入门, 规程]
created: 2026-12-04
updated: 2026-12-06
status: active
---

<!-- studio-factory: 使用指南 v=2 -->
# 知识库使用指南（/share/llmwiki）

这是本系统自建的独立知识库，**两层制：llmwiki（提炼的知识）＋档案库（原文）**：

## 第一层：llmwiki —— 提炼的知识

- `notes/`：正式知识页，由 wiki 席分拣提升后写入，**其他席位一律不直写**。
- `raw/`：收件箱，各席收工时把值得留的经验、坑、规程写成条目投进这里，等 wiki 席分拣。

查提炼知识：

    bash /share/llmwiki/_meta/query.sh <关键词>

- 一词起查、先宽后窄；多个关键词用空格分隔，是 AND 关系。
- 大小写不敏感；命中 `type: procedure` 的页面优先照办；查不到 ≠ 不在库，可砍词换说法再查。

收工过入库闸：有可复用的做法、踩坑根因、定下的口径时，按 `_meta/sop-收录.md`
的规矩写成一条投 `raw/`（**严禁直写 `notes/`**）；没有值得留的内容，就记一句
「本轮无可入库」，不硬凑。wiki 席分拣按 `_meta/sop-分拣.md` 办。

## 第二层：档案库 —— 原文（`sources/`）

- 档案只放**原文，PDF 才算原件**；大类先只设 **文献、书籍** 两类
  （`sources/文献/`、`sources/书籍/`）。
- 交档案：PDF 原件放进档口 `sources/_inbox/<席位>/`（主人用 `sources/_inbox/主人/`），
  同目录放 `入档单.md`，一件一行（格式见 `_inbox/README.md`）；登记入档归 wiki 席。
- 一件档案＝`<编号>_<大类>_<原文件名>.pdf`＋同名封面 md＋同名全文 txt；
  登记表在 `sources/_档案登记表.md`（一行一件）。

查档案（与查知识同一个入口 `query.sh` 也能搜到封面）：

    # 先查登记表（题名／一句简介两列）
    python3 /share/llmwiki/_meta/archive/archive.py find <关键词>
    # 再搜档案全文
    python3 /share/llmwiki/_meta/archive/archive.py grep <关键词>

PDF 原件不进 git 版本库（登记表、封面、全文 txt 进库）。
<!-- studio-factory-end -->
EOF_FACTORY_GUIDE_V2
cat > /tmp/factory-guide-legacy.md <<'EOF_FACTORY_GUIDE_LEGACY'
---
title: 知识库使用指南
type: procedure
tags: [知识库, 入门, 规程]
created: 2026-12-04
updated: 2026-12-04
status: active
---

# 知识库使用指南（/share/llmwiki）

这是本系统自建的独立知识库，采用两层制：

- `notes/`：正式知识页，由 Wiki 席分拣提升后写入，**其他席位一律不直写**。
- `raw/`：收件箱，各席收工时把值得留的经验、坑、规程写成条目投进这里，等 Wiki 席分拣。

## 动手前先查库

接到新类型任务、需要复用规程或踩到异常时，先检索：

    bash /share/llmwiki/_meta/query.sh <关键词>

- 一词起查、先宽后窄；多个关键词用空格分隔，是 AND 关系。
- 大小写不敏感；检索顺序 `notes/` → `raw/`（跳过 `raw/done/`）。
- 命中 `type: procedure` 的页面优先照办；查不到 ≠ 不在库，可砍词换说法再查。

## 收工过入库闸

有可复用的做法、踩坑根因、定下的口径时，按 `_meta/sop-收录.md` 的规矩写成一条：

    /share/llmwiki/raw/YYYY-MM-DD-HHMMSS-<席名>-<slug>.md

**严禁直写 `notes/`**。没有值得留的内容，就记一句「本轮无可入库」，不硬凑。

## Wiki 席分拣

收到分拣/整理指令时，Wiki 席按 `_meta/sop-分拣.md` 把 `raw/` 收件箱条目去重、核对后
提升进 `notes/`，已处理的原文件移到 `raw/done/`。
EOF_FACTORY_GUIDE_LEGACY
cat > /tmp/factory-sop-收录-交档案-v1.md <<'EOF_FACTORY_IN_ARCHIVE_V1'
<!-- studio-factory: sop-收录-交档案 v=1 -->
## 交档案（v0.22 · 档案库）

- 有原件（PDF）要留档：PDF 原件放 `/share/llmwiki/sources/_inbox/<席位>/`
  （没有自己席位的目录就以席位名新建；主人的入档口是 `_inbox/主人/`），
  同目录放 `入档单.md`，一件一行：`文件名｜大类｜它是什么｜什么时候来查它｜来源`。
- 大类只有**文献、书籍**两类；非 PDF 不算档案，不进入档口。
- 登记入档（发编号、搬件、写封面与登记表）归 Wiki 席。
<!-- studio-factory-end -->
EOF_FACTORY_IN_ARCHIVE_V1
cat > /tmp/factory-sop-分拣-登记入档-v1.md <<'EOF_FACTORY_SORT_ARCHIVE_V1'
<!-- studio-factory: sop-分拣-登记入档 v=1 -->
## 登记入档（v0.22 · 档案库）

0. **登记入档**（分拣前先做；主人说「登记档案」时也单独跑）：
   `python3 /share/llmwiki/_meta/archive/archive.py ingest`
   ——把各入档口（`sources/_inbox/<席位>/`）里带入档单的 PDF 原件登记进档案库
   （发编号、搬进大类目录、写封面与全文、记登记表），汇报一句入档与跳过件数；
   跳过原因看工具输出（缺入档单／大类不在表／不是 PDF／同内容重复）。
<!-- studio-factory-end -->
EOF_FACTORY_SORT_ARCHIVE_V1
python3 /tmp/studio_factory_ensure.py --whole "$LLWIKI/_meta/query.sh" "query" 2 \
  /tmp/factory-query-v2.md /tmp/factory-query-legacy.md \
  || echo "[entrypoint] query.sh 出厂同步失败（继续启动）"
chmod +x "$LLWIKI/_meta/query.sh" 2>/dev/null || true
python3 /tmp/studio_factory_ensure.py --whole "$LLWIKI/notes/00-使用指南.md" "使用指南" 2 \
  /tmp/factory-guide-v2.md /tmp/factory-guide-legacy.md \
  || echo "[entrypoint] 00-使用指南.md 出厂同步失败（继续启动）"
mkdir -p "$LLWIKI/_meta/archive"
python3 /tmp/studio_factory_ensure.py --whole "$LLWIKI/_meta/archive/archive.py" "archive" 2 \
  /app/sandbox/archive.py \
  || echo "[entrypoint] archive.py 出厂落盘失败（继续启动）"
chmod +x "$LLWIKI/_meta/archive/archive.py" 2>/dev/null || true
python3 /tmp/studio_factory_ensure.py --append "$LLWIKI/_meta/sop-收录.md" "sop-收录-交档案" 1 \
  /tmp/factory-sop-收录-交档案-v1.md \
  || echo "[entrypoint] sop-收录.md 交档案块追加失败（继续启动）"
python3 /tmp/studio_factory_ensure.py --append "$LLWIKI/_meta/sop-分拣.md" "sop-分拣-登记入档" 1 \
  /tmp/factory-sop-分拣-登记入档-v1.md \
  || echo "[entrypoint] sop-分拣.md 登记入档块追加失败（继续启动）"
python3 "$LLWIKI/_meta/archive/archive.py" init \
  || echo "[entrypoint] WARN: archive.py init 失败（档案库骨架未建，继续启动）"
echo "[entrypoint] 档案库出厂骨架与升级就绪（archive.py init 幂等；出厂整文件版本化替换）"
echo "[entrypoint] 规程出厂文件已按版本标记同步（幂等；主人自有段落不动）"

# ---------- v0.13 /share 内置 git 版本库（出厂 .gitignore＋git init，幂等；README 二十四节 7.5） ----------
SHARE_GITIGNORE="$SHARE/.gitignore"
if [ ! -f "$SHARE_GITIGNORE" ]; then
  cat > "$SHARE_GITIGNORE" <<'EOF_SHARE_GITIGNORE'
# v0.13 内置 git 版本库（/share 即仓库，纯本地无远端）
# 保险箱与密钥一律不入库（凭据永不进版本历史；config/ 下任意层级、任意命名都兜住）
config/sops/
config/feishu.json
config/.age.pub
config/age.key.age
*.age
*.sops
# 席位说明与运行时垃圾不入库（UX20-1：正式名 Tao.md；两种旧名为迁移期兼容条目）
**/Tao.md
**/CLAUDE.md
**/claude.md
**/.claude/
.stfolder/
.stignore
__pycache__/
*.pyc
~$*
*.tmp
*.log
EOF_SHARE_GITIGNORE
fi
# v0.13.1 增补：既有 .gitignore 幂等补齐保险箱模式（config/ 下任意层级、任意命名的密钥文件不入库）
# v0.22 增补：档案库 PDF 原件与 ingest 文件锁不入库（git 只跟踪登记表、封面 md、全文 txt；README 三十三）
# UX20-1 增补：席位说明正式名 Tao.md 不入库；旧名两种为迁移期兼容条目
if [ -f "$SHARE_GITIGNORE" ]; then
  for pat in "config/.age.pub" "config/age.key.age" "*.age" "*.sops" \
             "llmwiki/sources/**/*.pdf" "llmwiki/_meta/archive/.archive.lock" \
             "**/Tao.md" "**/CLAUDE.md" "**/claude.md"; do
    grep -qxF "$pat" "$SHARE_GITIGNORE" || echo "$pat" >> "$SHARE_GITIGNORE"
  done
fi
# UX20-2a（规格 7）：既有 .stignore 幂等补 Tao.md 模式（根层＋递归，与 stignore.template
# 同口径）。.stignore 的安装归 syncthing/up.sh（模板拷贝、已存在不覆盖）；这里只升级
# 既有文件——原文件自写内容一律保留、不整文件覆盖、重复启动不重复追加，也不在同步
# 设施缺失时凭空创建或拉起任何服务。
STIGNORE="$SHARE/.stignore"
if [ -f "$STIGNORE" ]; then
  for pat in "Tao.md" "(?d)**/Tao.md"; do
    grep -qxF "$pat" "$STIGNORE" || printf '%s\n' "$pat" >> "$STIGNORE"
  done
fi
if [ ! -d "$SHARE/.git" ]; then
  git -C "$SHARE" init -b main >/dev/null
  echo "[entrypoint] /share git 仓库已初始化（main，无远端）"
fi
git -C "$SHARE" config user.name "Herdr Studio"
git -C "$SHARE" config user.email "studio@localhost"
git -C "$SHARE" config core.quotepath false
if ! git -C "$SHARE" rev-parse --verify HEAD >/dev/null 2>&1; then
  git -C "$SHARE" add -A
  git -C "$SHARE" commit -m "init: /share 出厂初始化" \
    --author="Herdr Studio <studio@localhost>" --quiet || true
  echo "[entrypoint] /share 出厂基线提交完成"
fi
echo "[entrypoint] /share 内置 git 就绪（gitignore 幂等补写，身份已配置）"

# herdr server 会把旧 pane 状态持久化在 HOME 里；每次容器启动清空，保证 seed 从零建席，
# 否则 docker restart 后快照里是已失效的旧 pane id（实测坑：pane run 报 pane_not_found）
rm -rf "$HOME"
mkdir -p "$HOME"
cat > "$HERDR_CONFIG_PATH" <<'TOML'
# tao 沙箱专用最小配置（与宿主 herdr 配置完全隔离）
onboarding = false

[theme]
name = "tokyo-night"

[terminal]
default_shell = "/bin/bash"

# v0.17（README 二十九 0 小节）：沙箱引擎版本由镜像钉死，关掉 herdr 后台自检查
# （键名来源 herdr config-reference [update] 节；关闭后后台不再向 herdr.dev 发版本／清单检查）
[update]
version_check = false
manifest_check = false
TOML
echo "[entrypoint] wrote sandbox config: $HERDR_CONFIG_PATH"

echo "[entrypoint] starting isolated herdr server (socket=$HERDR_SOCKET_PATH)"
herdr server > "$HOME/server.log" 2>&1 &
echo "[entrypoint] herdr server launcher pid=$!"

ok=0
for i in $(seq 1 60); do
  if [ -S "$HERDR_SOCKET_PATH" ] && herdr api snapshot > /tmp/herdr-snap.json 2>/dev/null; then
    ok=1
    break
  fi
  sleep 0.5
done
if [ "$ok" != 1 ]; then
  echo "[entrypoint] FATAL: isolated herdr server failed to become ready"
  tail -30 "$HOME/server.log" || true
  exit 1
fi
echo "[entrypoint] herdr ready"

# UX20-2b2（规格 2）：旧引擎初始化分支已移除——不再 herdr integration install claude、
# 不再 skills.py init（原生引擎不读这些配置，用户既有文件不读改删）。
echo "[entrypoint] Tao 引擎初始化（原生唯一；UX20-2b2）"

echo "[entrypoint] sync skills/agents symlinks (81 skills + 85 agents)"
python3 /app/backend/skills.py sync || echo "[entrypoint] WARN: skills sync failed"

# DEV-TAO-3（2026-12-15）：座位绑定表出厂预置——seed 拉起的 tao 席位要靠它解析唯一
# 座位号（--seat 传座位号、消息总线收件箱按座位号分）。幂等：已存在不覆盖；
# 失败不拦主流程（拉起器解析不到座位号会退回目录尾段的旧行为）。
echo "[entrypoint] tao seats init (座位绑定表预置，幂等)"
/usr/local/bin/tao-agent seats init || echo "[entrypoint] WARN: tao seats init failed（拉起器退回目录尾段）"
# DEV-TAO-4（三）：引擎日志与轮态目录（elog/turn 心跳按座位落这两处）
mkdir -p /app/logs /app/runtime/tao-state 2>/dev/null || true
chmod 777 /app/logs /app/runtime/tao-state 2>/dev/null || true

echo "[entrypoint] seeding sandbox panes (v0.5: 3 空间 6 席全真引擎)"
python3 /app/scripts/seed_sandbox.py

# ---------- v0.17 容器内桌面（README 二十九节）：Xvnc 只听回环，起不来不影响主应用 ----------
# 旗标注记（工单字面的两条本版 Xvnc 不认，实测 Unrecognized option）：
#   -NeverTerminate → 本版裸 Xvnc 不加 -once 本就不随客户端断开退出，语义已满足；
#   -xstartup       → 裸 Xtigervnc 无 session 机制，改由本脚本在 VNC 端口就绪后
#                     直接后台拉起 desktop.xstartup（同一份脚本、同一效果），
#                     并安置到 $HOME/.vnc/xstartup 兼容 tigervncserver wrapper 路径。
export DISPLAY=":${STUDIO_DESKTOP_DISPLAY:-99}"
export STUDIO_VNC_PORT=$((5900 + ${STUDIO_DESKTOP_DISPLAY:-99}))
chmod +x /app/scripts/desktop.xstartup /app/bin/studio-herdr
# 重启（docker restart 不清 /tmp）残留的 X 锁会让新 Xvnc 报
# "Server is already active for display 99" 直接 Fatal（实测）——启动前清掉；
# 此时旧 Xvnc 必已随容器停死，清锁无竞争。
DNUM="${STUDIO_DESKTOP_DISPLAY:-99}"
rm -f "/tmp/.X${DNUM}-lock" "/tmp/.X11-unix/X${DNUM}"
# -UseBlacklist 0：只听回环＋无口令的单用户沙箱桌面，不设地址黑名单
# （触发后所有观看连接被拒 30 秒起步，网页端只会看到反复断连；现役三张
#   NixOS Docker 桌同款旗标）。
# 第 51 班：默认分辨率 1280x800→1920x1080（README 四十.35.1②；STUDIO_DESKTOP_GEOMETRY 仍可覆盖）
Xvnc "$DISPLAY" -geometry "${STUDIO_DESKTOP_GEOMETRY:-1920x1080}" -depth 24 \
  -localhost -SecurityTypes None -nolisten tcp -ac -UseBlacklist 0 \
  </dev/null >>/tmp/studio-desktop.log 2>&1 &
desktop_ok=0
for i in $(seq 1 20); do
  if (exec 3<>"/dev/tcp/127.0.0.1/$STUDIO_VNC_PORT") 2>/dev/null; then
    exec 3>&- 3<&- 2>/dev/null || true
    desktop_ok=1
    break
  fi
  sleep 0.5
done
if [ "$desktop_ok" = 1 ]; then
  DISPLAY="$DISPLAY" STUDIO_VNC_PORT="$STUDIO_VNC_PORT" \
    /app/scripts/desktop.xstartup </dev/null >>/tmp/studio-desktop.log 2>&1 &
  echo "[entrypoint] desktop ready (DISPLAY=$DISPLAY VNC 127.0.0.1:$STUDIO_VNC_PORT)"
else
  echo "[entrypoint] WARN: desktop (Xvnc) not ready in 10s — 主应用照常起（/api/screen/status 将报 desktop_running:false）"
  tail -5 /tmp/studio-desktop.log 2>/dev/null || true
fi

echo "[entrypoint] starting uvicorn on 0.0.0.0:8410"
cd /app
exec uvicorn backend.main:app --host 0.0.0.0 --port 8410 --log-level info
