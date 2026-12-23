"""真实 Claude Code JSONL 会话解析（v0.3 · 严格会话绑定）。

会话文件位于 <运行根>/projects/<munged-cwd>/<session-uuid>.jsonl；运行根由
backend.runtime_paths 统一选址（UX20-2b2：TAO_CONFIG_DIR 优先，旧 CLAUDE_CONFIG_DIR 原址兼容）。

v0.3 核心修复（彻底根治对话/终端错配）：
- 严格按 pane.agent_session.value（快照顶层字段）定位 <uuid>.jsonl；
- 当运行真 claude 且有 agent_session.value 但对应 .jsonl 尚不存在（刚启动或刚
  /clear），绝不回落读旧会话：返回 source="jsonl", messages=[], session_state="fresh"；
- cwd「最新文件」回落仅用于显式历史回看（list_sessions / read_session_by_id），
  绝不用于当前实时对话流。

telemetry：从最新 assistant 记录提取真实 model/usage（上下文、输出 token）。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import uploads  # 第 45 班（README 四十.16.4）：user 消息认附件段、标题只取人话
from .runtime_paths import resolve_runtime_home  # UX20-2b2（规格 1）：运行根统一选址

TAO_HOME = resolve_runtime_home()
PROJECTS = TAO_HOME / "projects"

# JSONL timestamp 为 UTC ISO 串（…Z）；展示统一转 Asia/Shanghai（+08:00，无夏令时）
_TZ_SH = timezone(timedelta(hours=8))


def _ts_text(raw: str) -> str:
    """UTC ISO → 上海时区 HH:MM:SS；解析失败回落截取原串。"""
    t = (raw or "").strip()
    if not t:
        return ""
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_TZ_SH).strftime("%H:%M:%S")
    except ValueError:
        return t[11:19] if len(t) >= 19 else t


def _live_label(tool_name: str) -> str:
    name = (tool_name or "工具").strip() or "工具"
    if name == "Bash":
        return "正在执行 Bash…"
    return f"正在调用 {name}…"


def clean_messages(messages: list[dict]) -> list[dict]:
    """纯人话过滤：仅保留 user/assistant（供班组格卡与全队群聊 feed 使用）。"""
    return [m for m in messages if m.get("role") in ("user", "assistant")]

MAX_TEXT = 4000
MAX_TOOL_IN = 300
MAX_TOOL_OUT = 400
MAX_MESSAGES = 120

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _munge_cwd(cwd: str) -> str:
    return cwd.replace("/", "-")


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    out = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                out.append(b.get("text", ""))
    return "\n".join(t for t in out if t)


def session_path_by_id(sid: str) -> Path | None:
    v = str(sid).strip()
    if v.endswith(".jsonl"):
        cand = Path(v)
        if cand.is_file():
            return cand
        v = Path(v).stem
    if not _UUID_RE.match(v):
        return None
    if PROJECTS.is_dir():
        for d in PROJECTS.glob("*/"):
            f = d / f"{v}.jsonl"
            if f.is_file():
                return f
    return None


def find_session_file(agent_session: str | None, cwd: str | None) -> Path | None:
    """严格绑定：只用 agent_session.value 定位；不匹配返回 None（绝不猜）。"""
    if not agent_session:
        return None
    return session_path_by_id(agent_session)


# ---------------------------------------------------------------- DEV-TAO-2：tao 引擎会话定位

def _tao_image() -> bool:
    """本后端是否跑在纯净 Tao 镜像里（STUDIO_ENGINE=tao，与 main._is_tao_image 同源）。
    claude 镜像绝不走 tao 兜底——v0.3 的「无会话号绝不回落读旧会话」保证一字不让。"""
    return (os.environ.get("STUDIO_ENGINE") or "").strip().lower() == "tao"


def _head_clear_rec(path: Path) -> dict | None:
    """文件头部首条有效记录是 clear 就回这条记录；不是 clear 或读不了回 None。
    tao 的 /clear 新开会话文件（旧文件留档），新文件第一行即
    {"type":"clear","new_file":…,"prev_file":…}（实测 cd42a03e/bf58a8ac 均在第 0 行）。"""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for _ in range(4):
                line = fh.readline(65536)
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("type") == "clear":
                    return rec
                return None
    except OSError:
        return None
    return None


def _clear_time(rec: dict) -> float:
    """clear 记录里的清场时间（纪元秒）；没有或认不出回负无穷（排在有时间戳的后面）。"""
    txt = rec.get("timestamp")
    txt = txt.strip() if isinstance(txt, str) else ""
    if txt:
        if txt[-1] in "Zz":
            txt = txt[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(txt)
        except ValueError:
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
    return float("-inf")


def tao_chain_current(base: Path, not_before: float | None = None) -> Path:
    """tao 会话精确定位（DEV-TAO-2）：从席位进程 argv 的 --session-file 出发，沿 /clear
    轮换链（后继文件头部 clear 记录的 prev_file 精确指回前文件）追到当前会话文件；
    链走不动就回原文件。只认 prev_file 精确指回的文件——同目录别的席位文件一律不碰，
    多席同 cwd（如队长＋footman 共用目录）也不串。
    MATCH-5：引擎清场后不回写自己的会话指针，第二次清场起新文件都指回同一个前文件
    （星形，不是一条链）。所以本目录每个文件的头记录只读一遍、按「前文件→后继们」
    归好，再从 base 沿精确指回一跳一跳往前走；一个前文件有多个后继时取清场时间
    最新的那个（时间相同取文件名靠后的）；不设跳数上限。
    ENG-3（接着聊真做成）：带会话号重拉的席位，argv 文件是旧对话自己——它当初清场时留下的后继
    （头部 clear 记录指回它）还在，不滤就会顺着旧链接走到后一场。not_before＝这一任 tao-agent 进程的
    启动时间（纪元秒）：后继的清场时间早于它的不跟（不是这一任进程清出来的）；None＝不滤，照旧。"""
    succ: dict[str, list[tuple[float, str, Path]]] = {}
    try:
        for cand in sorted(base.parent.glob("*.jsonl")):
            rec = _head_clear_rec(cand)
            pf = rec.get("prev_file") if rec else None
            if pf:
                succ.setdefault(str(pf), []).append((_clear_time(rec), str(cand), cand))
    except OSError:
        return base
    cur = base
    seen = {str(cur)}
    while True:
        nxts = [s for s in succ.get(str(cur), ()) if s[1] not in seen
                and (not_before is None or s[0] >= not_before)]
        if not nxts:
            return cur
        cur = max(nxts)[2]
        seen.add(str(cur))


def _tao_build(path: Path, fresh_on_missing: bool) -> dict | None:
    """按已定位的 tao 会话文件构建（形状与 claude 分支一致）；文件不存在且 fresh_on_missing
    （席位进程活着、JSONL 懒创建还没首条）按 fresh 空会话回，绝不串读同目录旧文件。"""
    try:
        mtime = int(path.stat().st_mtime)
    except OSError:
        if not fresh_on_missing:
            return None
        return {
            "source": "jsonl",
            "messages": [],
            "session_file": None,
            "session_id": path.stem,
            "session_short_id": path.stem[:8],
            "session_state": "fresh",
            "session_mtime": 0,
            "telemetry": {},
        }
    msgs, telemetry, pending_question = parse_session(path)
    return {
        "source": "jsonl",
        "messages": msgs,
        "session_file": str(path),
        "session_id": path.stem,
        "session_short_id": path.stem[:8],
        "session_state": "active",
        "session_mtime": mtime,
        "telemetry": telemetry,
        "pending_question": pending_question,
    }


def _build_tao(argv_file: str, not_before: float | None = None) -> dict | None:
    """tao 主路：席位前台 tao-agent 进程 argv 的 --session-file（main 经 herdr
    process-info 取来）＋ clear 轮换链。锚是本进程自己的，零猜测。
    ENG-3：走链按这一任 tao-agent 进程的启动时间滤旧后继（not_before，main 喂进 meta）——
    与快照里的自研会话锚同一个口径；两处必须同源，不然锚与读接口会报两个号。"""
    return _tao_build(tao_chain_current(Path(argv_file), not_before), fresh_on_missing=True)


_TAO_CUR_CACHE: dict[str, tuple[int, float, str, float | None]] = {}   # argv 文件 →（目录改动时间, 取的时刻, 会话号, 进程启动时间）
_TAO_CUR_TTL = 2.0


def tao_current_session_id(argv_file: str, not_before: float | None = None) -> str:
    """自研会话锚（ANCHOR-1 量尺会话锚班）：席位前台 tao-agent 进程 argv 的 --session-file 沿清场
    轮换链走到当前会话文件，回文件名（会话号）——与读接口 session_id 同一个来源（tao_chain_current）。
    只读各文件头一条记录，不解析全文；文件还没建（新席位懒创建）也回得出号。
    拿不到（没给 argv 文件／目录读不了）回空串，调用方走原逻辑。
    短缓存：每个 argv 文件记一份，目录改动时间变了（清场新建了文件）就重算——快照每次都问，
    不必每次都扫目录；同一目录换了新的 argv 文件（席位重拉）就把旧的那份挤掉。
    ENG-3：not_before＝这一任 tao-agent 进程的启动时间，交给走链滤掉旧后继（见 tao_chain_current）；
    缓存连它一起认——同一份 argv 文件换了一任进程（带会话号重拉）就重算。"""
    f = str(argv_file or "").strip()
    if not f:
        return ""
    try:
        dmtime = os.stat(Path(f).parent).st_mtime_ns
    except OSError:
        return ""
    now = time.monotonic()
    hit = _TAO_CUR_CACHE.get(f)
    if hit and hit[0] == dmtime and now - hit[1] < _TAO_CUR_TTL and hit[3] == not_before:
        return hit[2]
    out = tao_chain_current(Path(f), not_before).stem
    parent = os.path.dirname(f)
    for k in [k for k in _TAO_CUR_CACHE if k != f and os.path.dirname(k) == parent]:
        _TAO_CUR_CACHE.pop(k, None)
    _TAO_CUR_CACHE[f] = (dmtime, now, out, not_before)
    return out


def _build_tao_blind(cwd: str) -> dict | None:
    """tao 兜底（无 argv 锚：tao-agent 不在前台／进程信息拿不到）：与 conversations.py
    T-UX-3 盲组同一套口径——席位 cwd 目录里最新且 LIVE_FALLBACK_S 内还在写的
    *.jsonl 视为当前会话；定位不到回 None（回落 PTY），不猜别的席位的文件。"""
    try:
        from . import conversations as cv  # noqa: PLC0415
    except ImportError:
        return None
    if not cwd or not PROJECTS.is_dir():
        return None
    d = PROJECTS / _munge_cwd(cwd)
    if not d.is_dir():
        return None
    try:
        cands = sorted(d.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for f in cands[:5]:
        if cv._looks_live_without_session(f, None):
            return _tao_build(f, fresh_on_missing=False)
    return None


# DEV-TAO-4 二③：消息里的本地图片引用——markdown 图片写法＋裸 /share 路径（图片后缀）
_IMG_REF_RE = re.compile(
    r'!\[[^\]]*\]\(\s*(/share/[^)\s]+)\s*\)'                       # ![alt](/share/…)
    r'|(?<![\w/])(/share/[\w./\-]+\.(?:png|jpe?g|gif|webp|bmp))',  # 裸路径
    re.IGNORECASE,
)


def _image_refs(text: str) -> list[dict]:
    """消息文本里的本地图片引用（去重保序，上限 4 张）。前端按 path 走
    /api/images/local 受控出口画图（只放 /share 下、只放图片后缀）。"""
    out: list[dict] = []
    seen: set[str] = set()
    for m in _IMG_REF_RE.finditer(text or ""):
        p = (m.group(1) or m.group(2) or "").strip()
        if p and p not in seen:
            seen.add(p)
            out.append({"path": p})
            if len(out) >= 4:
                break
    return out


def _tool_summary(inp) -> str:
    if inp is None:
        return ""
    if isinstance(inp, dict):
        parts = []
        for k, v in inp.items():
            s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            parts.append(f"{k}={s}")
        s = " ".join(parts)
    else:
        s = json.dumps(inp, ensure_ascii=False)
    return s.replace("\n", " ").strip()[:MAX_TOOL_IN]


def _result_summary(content) -> str:
    if isinstance(content, str):
        s = content
    elif isinstance(content, list):
        s = "\n".join(
            (b.get("content") or "") if isinstance(b, dict) and b.get("type") == "text" else ""
            for b in content
        ) or json.dumps(content, ensure_ascii=False)
    else:
        s = json.dumps(content, ensure_ascii=False)
    return s.replace("\n", " ").strip()[:MAX_TOOL_OUT]


def _result_text(content) -> str:
    """工具结果的原文文字（不折叠换行、不截断），取得到就回串，取不到回空串。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                parts.append(b.get("content") or "")
        if parts:
            return "\n".join(parts)
    return "" if content is None else json.dumps(content, ensure_ascii=False)


# ---------------------------------------------------------------- 第 44 班：提问的认（README 四十.15.4）

_FEISHU_ASK_RE = re.compile(r"^(?:/app/bin/)?feishu ask ")


def _feishu_ask_of_command(cmd: str):
    """feishu ask 命令原文 → (问题, [选项])；解析不了（引号不配对等）回 None。
    问题与选项从原始 input 的 command 取（摘要截 300 字不够用）。"""
    cmd = (cmd or "").strip()
    if not _FEISHU_ASK_RE.match(cmd):
        return None
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None
    if len(toks) < 2 or toks[1] != "ask":
        return None
    options: list[str] = []
    q_parts: list[str] = []
    rest = toks[2:]
    i = 0
    while i < len(rest):
        t = rest[i]
        if t == "--option" and i + 1 < len(rest):
            options.append(rest[i + 1])
            i += 2
            continue
        if t.startswith("--"):
            i += 2 if i + 1 < len(rest) else 1
            continue
        q_parts.append(t)
        i += 1
    question = " ".join(q_parts).strip()
    if not question or not options:
        return None
    return question, options


def _norm_ask_questions(inp) -> list[dict]:
    """AskUserQuestion 工具的 input.questions → 页面画卡要的结构（原样搬运，缺的补空）。"""
    out = []
    for q in (inp or {}).get("questions") or []:
        if not isinstance(q, dict):
            continue
        opts = []
        for o in q.get("options") or []:
            if isinstance(o, dict):
                opts.append({"label": str(o.get("label") or ""),
                             "description": str(o.get("description") or "")})
        out.append({
            "header": str(q.get("header") or ""),
            "question": str(q.get("question") or ""),
            "multiSelect": bool(q.get("multiSelect")),
            "options": opts,
        })
    return out


def _ask_of_tool(name: str, inp) -> dict | None:
    """工具调用 → 两种提问卡的 ask 结构；不是提问工具回 None（其余工具卡一个字不动）。"""
    if name == "AskUserQuestion":
        return {"kind": "question", "questions": _norm_ask_questions(inp),
                "answers": None, "declined": False}
    if name == "Bash":
        parsed = _feishu_ask_of_command((inp or {}).get("command") or "")
        if parsed is None:
            return None
        question, options = parsed
        return {"kind": "feishu",
                "questions": [{"question": question,
                               "options": [{"label": o} for o in options]}],
                "answers": None, "declined": False}
    return None


def _fill_ask_result(card: dict, block: dict, rec: dict) -> None:
    """提问卡的工具结果落下来：answers／declined 按记录回填。"""
    ask = card.get("ask") or {}
    if ask.get("kind") == "question":
        if block.get("is_error"):
            ask["declined"] = True
            return
        tur = rec.get("toolUseResult")
        if isinstance(tur, dict) and isinstance(tur.get("answers"), dict):
            ask["answers"] = tur["answers"]
        return
    if ask.get("kind") == "feishu":
        text = _result_text(block.get("content"))
        if "提问超时" in text:
            ask["declined"] = True
            return
        q = (ask.get("questions") or [{}])[0].get("question") or ""
        first = text.split("\n")[0].strip() if text.strip() else ""
        if q and first:
            ask["answers"] = {q: first}


def parse_session(path: Path) -> tuple[list[dict], dict, dict | None]:
    """解析 JSONL → (结构化消息数组, telemetry, 待答提问)。
    thinking 块折叠为 💭 消息。待答提问＝文件里最后一个 AskUserQuestion 工具调用
    还没有对应工具结果时的 {tool_use_id, questions, ts}；没有待答的回 None。"""
    messages: list[dict] = []
    pending_tools: dict[str, dict] = {}
    telemetry: dict = {}
    total_output = 0
    turns = 0
    last_pending_name = ""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                rtype = rec.get("type")
                ts_raw = str(rec.get("timestamp") or "")
                ts = ts_raw[:19].replace("T", " ")
                ts_text = _ts_text(ts_raw)
                if rtype == "user":
                    msg = rec.get("message") or {}
                    content = msg.get("content")
                    if isinstance(content, list):
                        for b in content:
                            if not isinstance(b, dict):
                                continue
                            if b.get("type") == "text":
                                t = (b.get("text") or "").strip()
                                if t:
                                    # 第 45 班（README 四十.16.4）：有附件段时 text 只是人的话
                                    human, atts = uploads.split_message(t)
                                    m = {"role": "user", "text": human[:MAX_TEXT], "ts": ts,
                                         "ts_raw": ts_raw, "ts_text": ts_text}
                                    if atts:
                                        m["attachments"] = atts
                                    imgs = _image_refs(t)
                                    if imgs:
                                        m["images"] = imgs
                                    messages.append(m)
                                    turns += 1
                            elif b.get("type") == "tool_result":
                                card = pending_tools.get(b.get("tool_use_id"))
                                if card is not None:
                                    card["tool_result"] = _result_summary(b.get("content"))
                                    if card.get("ask"):
                                        _fill_ask_result(card, b, rec)
                                    pending_tools.pop(b.get("tool_use_id"), None)
                    elif isinstance(content, str) and content.strip():
                        t = content.strip()
                        if t.startswith("<"):
                            continue
                        # 第 45 班（README 四十.16.4）：有附件段时 text 只是人的话
                        human, atts = uploads.split_message(t)
                        m = {"role": "user", "text": human[:MAX_TEXT], "ts": ts,
                             "ts_raw": ts_raw, "ts_text": ts_text}
                        if atts:
                            m["attachments"] = atts
                        messages.append(m)
                        turns += 1
                elif rtype == "assistant":
                    msg = rec.get("message") or {}
                    usage = msg.get("usage")
                    if isinstance(usage, dict):
                        ctx = (
                            int(usage.get("input_tokens") or 0)
                            + int(usage.get("cache_creation_input_tokens") or 0)
                            + int(usage.get("cache_read_input_tokens") or 0)
                        )
                        total_output += int(usage.get("output_tokens") or 0)
                        model = str(msg.get("model") or "")
                        limit = 1_000_000 if ("[1m]" in model or model.endswith("-1m")) else 200_000
                        telemetry = {
                            "actual_model": model,
                            "context_tokens": ctx,
                            "context_limit": limit,
                            "context_pct": round(ctx / limit * 100, 1) if limit else 0,
                            "total_output_tokens": total_output,
                            "cache_read_tokens": int(usage.get("cache_read_input_tokens") or 0),
                            "input_tokens": int(usage.get("input_tokens") or 0),
                            "turns": turns,
                            "last_ts": ts,
                        }
                    for b in msg.get("content") or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text":
                            t = (b.get("text") or "").strip()
                            if t:
                                m = {"role": "assistant", "text": t[:MAX_TEXT], "ts": ts,
                                     "ts_raw": ts_raw, "ts_text": ts_text}
                                imgs = _image_refs(t)
                                if imgs:
                                    m["images"] = imgs
                                messages.append(m)
                        elif b.get("type") == "thinking":
                            t = (b.get("thinking") or "").strip()
                            if t:
                                messages.append({"role": "thinking", "text": t[:1500], "ts": ts,
                                                 "ts_raw": ts_raw, "ts_text": ts_text})
                        elif b.get("type") == "tool_use":
                            card = {
                                "role": "tool",
                                "tool_name": b.get("name", "?"),
                                "tool_input": _tool_summary(b.get("input")),
                                "text": "",
                                "ts": ts,
                                "ts_raw": ts_raw,
                                "ts_text": ts_text,
                            }
                            ask = _ask_of_tool(str(card.get("tool_name") or ""), b.get("input"))
                            if ask is not None:
                                card["ask"] = ask
                            messages.append(card)
                            tid = b.get("id")
                            if tid:
                                pending_tools[tid] = card
                                last_pending_name = str(card.get("tool_name") or "")
    except OSError:
        return [], {}
    if telemetry:
        telemetry["total_output_tokens"] = total_output
        telemetry["turns"] = turns
    # v0.5.1 live_activity：末尾有未闭合 tool_use → 正在执行/调用该工具；
    # 末尾是 thinking（尚未出文本）→ 思考中…；否则空串
    live = ""
    if pending_tools:
        live = _live_label(last_pending_name)
    elif messages and messages[-1].get("role") == "thinking":
        live = "思考中…"
    if telemetry or live:
        telemetry["live_activity"] = live
    # 第 44 班（15.4）：最后一个还没拿到结果的 AskUserQuestion → 待答提问
    pending_question: dict | None = None
    for tid, card in reversed(list(pending_tools.items())):
        if (card.get("ask") or {}).get("kind") == "question":
            pending_question = {
                "tool_use_id": tid,
                "questions": card["ask"]["questions"],
                "ts": card.get("ts_raw") or "",
            }
            break
    return messages[-MAX_MESSAGES:], telemetry, pending_question


def build(meta: dict) -> dict | None:
    """严格会话绑定构建当前对话流。

    meta 需含：agent_session（uuid 或 None）、engine（"claude"/其他）、cwd；
    tao 引擎席位（无会话号）另带 tao_session_file＝前台 tao-agent 进程 argv 的
    --session-file（main 经 herdr process-info 解析）。
    返回 None = 非 JSONL 场景（mock/shell/定位不到会话），回落 PTY。
    """
    agent_session = meta.get("agent_session") or ""
    if isinstance(agent_session, dict):  # 兼容原始快照结构
        agent_session = agent_session.get("value") or ""
    engine = (meta.get("engine") or "").lower()
    if not agent_session:
        # DEV-TAO-2：tao 引擎席位 herdr 不认 tao-agent，恒无会话号——原样回 None 会让
        # 网页实时气泡流永远空白。两路定位：①席位前台 tao-agent 进程 argv 的
        # --session-file（main 经 herdr pane process-info 取来喂进 meta）＋ /clear 轮换链；
        # ②拿不到进程锚时按 cwd 目录走 conversations.py T-UX-3 盲组同一套口径。
        # 原版 claude（有会话号）分支一字不动；claude 镜像绝不下盲组兜底。
        tao_file = str(meta.get("tao_session_file") or "").strip()
        if tao_file:
            return _build_tao(tao_file, meta.get("tao_not_before"))
        if _tao_image():
            return _build_tao_blind(meta.get("cwd") or "")
        return None
    sid = str(agent_session).strip()
    path = session_path_by_id(sid)
    if path is None:
        if engine == "claude":
            # 新会话已就绪但 .jsonl 未生成：绝不串读旧会话
            return {
                "source": "jsonl",
                "messages": [],
                "session_file": None,
                "session_id": sid,
                "session_short_id": sid[:8],
                "session_state": "fresh",
                "session_mtime": 0,
                "telemetry": {},
            }
        return None
    try:
        mtime = int(path.stat().st_mtime)
    except OSError:
        return None
    msgs, telemetry, pending_question = parse_session(path)
    return {
        "source": "jsonl",
        "messages": msgs,
        "session_file": str(path),
        "session_id": sid,
        "session_short_id": sid[:8],
        "session_state": "active",
        "session_mtime": mtime,
        "telemetry": telemetry,
        "pending_question": pending_question,
    }


# ---------------------------------------------------------------- 历史只读回看

def list_sessions(cwd: str) -> list[dict]:
    """列出某 cwd 目录的历史会话（最新在前，只读元数据）。"""
    if not cwd or not PROJECTS.is_dir():
        return []
    d = PROJECTS / _munge_cwd(cwd)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
        try:
            st = f.stat()
            first_user = ""
            with f.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"type": "user"' not in line and '"type":"user"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    t = _content_text((rec.get("message") or {}).get("content")).strip()
                    if t and not t.startswith("<"):
                        # 第 45 班（README 四十.16.4）：标题只取人的话；只有附件时是「📎 …」
                        first_user = uploads.title_of(t)[:80]
                        break
            out.append({
                "session_id": f.stem,
                "session_short_id": f.stem[:8],
                "mtime": int(st.st_mtime),
                "mtime_text": time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)),
                "size": st.st_size,
                "first_user": first_user,
            })
        except OSError:
            continue
    return out


def read_session_by_id(cwd: str, sid: str) -> dict | None:
    """按 id 读历史会话（优先全局定位，失败回落 cwd 目录）。只读。"""
    path = session_path_by_id(sid)
    if path is None and cwd and PROJECTS.is_dir():
        cand = PROJECTS / _munge_cwd(cwd) / f"{sid}.jsonl"
        if cand.is_file():
            path = cand
    if path is None:
        return None
    msgs, telemetry, _pending = parse_session(path)
    return {
        "source": "jsonl",
        "session_id": path.stem,
        "session_short_id": path.stem[:8],
        "messages": msgs,
        "telemetry": telemetry,
        "session_file": str(path),
    }
