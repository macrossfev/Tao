#!/usr/bin/env python3
"""tao v0.25 · 对话期间 /share 里变过的文件（README 四十.12.5 线 C 函数契约）.

对外一个函数 changed_files(group, started, ended, session_file) -> (files, source)：
这次对话（started～ended，秒级时间戳）期间，组目录（cap1／solo1／resident）下哪些文件变过。
files 每项 {"path": 相对 /share 的路径, "change": "A"|"M"|"D"}，按路径排序。

算法五步（每一步出错退回下一招，不把异常抛给调用方；退招时往 stderr 打一行）：
  ① started／ended 缺一个 → ([], "none")；
  ② 内置 git 可用：A＝提交时间 ≤ started 的最后一个提交（没有就当空树），
     B＝提交时间 ≤ ended＋1800 秒（一个快照间隔）的最后一个提交（没有就取 A），
     git diff --name-status A B -- <group>/（改名当新增）→ source="git"；
  ③ ②的结果为空、且现在离 ended 不超过 3600 秒（刚做完、半小时一次的快照还没存）→
     把工作区里还没存的改动（git status --porcelain）并进去；
  ④ git 不可用、A 和 B 都取不到，或 git 这一招查出来是空的（②③都没数出东西——
     快照还没存、内置 git 降级了都会这样）→ 读 session_file，取 Write／Edit／
     MultiEdit／NotebookEdit 的 file_path（相对路径按 /share/<group>/ 展开——
     席位的工作目录就是它），换成相对 /share 的路径、只留 <group>/ 开头的、去重
     （Write 记 A、其余记 M；同路径既有 Write 又有 Edit 时按新增算）→ source="transcript"；
  ⑤ 都没有 → ([], "none")。

纪律：全程只读——不提交、不 git add、不改任何文件；每个 git 命令都带 --no-optional-locks
（status/diff 不带它会顺手改写索引文件）；只在内存里算，不缓存、不起线程、不写文件。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import git_store as gs

SNAPSHOT_INTERVAL_S = gs.SNAPSHOT_INTERVAL_S   # ②里 B 的宽限：结束后一个快照间隔内的提交还算「本次对话存的」
RECENT_WINDOW_S = 3600                          # ③的窗口：ended 离现在不超过它才并工作区改动
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"   # git 的空树对象，A 取不到提交时当起点
TOOL_WRITE = {"Write"}                          # 记 A 的工具
TOOL_EDIT = {"Edit", "MultiEdit", "NotebookEdit"}          # 记 M 的工具


def _note(msg: str) -> None:
    """退招说明打到 stderr，一行，不吵调用方。"""
    print(f"[conversation_files] {msg}", file=sys.stderr, flush=True)


def _as_ts(v) -> float | None:
    """时间戳宽容化：数字直接用，字符串试着转；转不出来按缺一个办。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _commits() -> list[tuple[str, int]]:
    """全部提交（新在前）：[(hash, 提交时间戳)]。只读。"""
    p = gs._must(gs._git("--no-optional-locks", "log", "--all",
                         "--pretty=format:%H %ct"), "git log")
    out: list[tuple[str, int]] = []
    for ln in p.stdout.splitlines():
        parts = ln.split()
        if len(parts) == 2:
            out.append((parts[0], int(parts[1])))
    return out


def _pick(commits: list[tuple[str, int]], ts: float) -> str | None:
    """提交时间 ≤ ts 的最后一个提交（列表新在前 → 第一个满足的就是它）。"""
    for h, ct in commits:
        if ct <= ts:
            return h
    return None


def _diff(a: str, b: str, group: str) -> list[dict]:
    """git diff --name-status A B -- <group>/；改名（R/C）当新增，取新路径。"""
    p = gs._must(gs._git("--no-optional-locks", "-c", "core.quotepath=false",
                         "diff", "--name-status", "-M", a, b, "--", f"{group}/"),
                 "git diff")
    files: list[dict] = []
    for ln in p.stdout.splitlines():
        if not ln.strip():
            continue
        fields = ln.split("\t")
        st = fields[0][:1]
        if st in ("R", "C"):                     # 改名/复制：旧路径在前、新路径在后 → 按新增算
            path = fields[2] if len(fields) > 2 else (fields[1] if len(fields) > 1 else "")
        else:
            path = fields[1] if len(fields) > 1 else ""
        if not path:
            continue
        files.append({"path": path, "change": "A" if st in ("R", "C") else st})
    return files


def _status(group: str) -> list[dict]:
    """工作区里还没存的改动：git status --porcelain -- <group>/。"""
    p = gs._must(gs._git("--no-optional-locks", "-c", "core.quotepath=false",
                         "status", "--porcelain", "-z", "-uall", "--", f"{group}/"),
                 "git status")
    files: list[dict] = []
    parts = p.stdout.split("\0")
    i = 0
    while i < len(parts):
        ent = parts[i]
        i += 1
        if not ent:
            continue
        xy, path = ent[:2], ent[3:]
        if xy[:1] in ("R", "C"):                 # 改名/复制：下一段是旧路径，跳过；本段是新路径
            i += 1
            change = "A"
        elif "D" in xy:
            change = "D"
        elif xy == "??" or "A" in xy:
            change = "A"
        else:
            change = "M"
        if path:
            files.append({"path": path, "change": change})
    return files


def _rel_to_share(root: str, fp: str) -> str | None:
    """绝对化的 file_path 换成相对 /share 的路径；仓库外的回 None。"""
    try:
        p = os.path.normpath(os.path.abspath(fp))
        rel = os.path.relpath(p, root)
    except ValueError:                           # Windows 盘符之类的跨根路径，仓库外
        return None
    if rel == ".." or rel.startswith(".." + os.sep):
        return None
    return rel.replace(os.sep, "/")


def _from_transcript(group: str, session_file) -> list[dict]:
    """④：从会话记录里数本组写过的文件。Write→A、其余→M；去重，同路径 A 优先。

    绝对路径换算成相对 /share；相对路径按 /share/<group>/ 展开（席位的工作目录就是它）。
    """
    if not session_file:
        return []
    root = os.path.abspath(str(gs.GIT_ROOT))
    found: dict[str, str] = {}
    try:
        with Path(session_file).open(encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                msg = rec.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list):
                    continue
                for b in content:
                    if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                        continue
                    name = b.get("name")
                    if name not in TOOL_WRITE and name not in TOOL_EDIT:
                        continue
                    fp = (b.get("input") or {}).get("file_path")
                    if not isinstance(fp, str) or not fp:
                        continue
                    if not os.path.isabs(fp):    # 相对路径：席位的工作目录＝/share/<group>/
                        fp = os.path.join(root, group, fp)
                    rel = _rel_to_share(root, fp)
                    if rel is None or not rel.startswith(group + "/"):
                        continue                # 只留本组的
                    found[rel] = "A" if (name in TOOL_WRITE or found.get(rel) == "A") else "M"
    except OSError as e:
        _note(f"第④招读会话记录失败（{type(e).__name__}：{e}）→ 当没有记录")
        return []
    return [{"path": p, "change": c} for p, c in found.items()]


def changed_files(group: str, started, ended, session_file=None) -> tuple[list[dict], str]:
    """这次对话期间组目录里变过的文件。返回 (files, source)；source∈git/transcript/none。"""
    # ①started／ended 缺一个（或转不成秒数）→ 没得算
    ts_a, ts_b = _as_ts(started), _as_ts(ended)
    if ts_a is None or ts_b is None:
        return [], "none"
    git_failed = False                          # git 通道有没有退过招（退过＝git 不可用）
    files: list[dict] = []
    # ②内置 git：A＝开始前最后一个提交（没有当空树），B＝结束后一个快照间隔内最后一个（没有取 A）
    try:
        if not gs.repo_available():
            raise gs.GitStoreError(f"仓库不可用：{gs.GIT_ROOT} 下没有 .git")
        commits = _commits()
        a = _pick(commits, ts_a) or EMPTY_TREE
        b = _pick(commits, ts_b + SNAPSHOT_INTERVAL_S) or a
        files = _diff(a, b, str(group))
    except Exception as e:  # noqa: BLE001 —— 出错退下一招，不抛给调用方
        _note(f"第②招 git diff 失败（{type(e).__name__}：{e}）→ 退到第③招")
        git_failed = True
        files = []
    # ③②没数出东西、且现在离 ended 不超过 3600 秒 → 并入工作区还没存的改动
    if not files and time.time() - ts_b <= RECENT_WINDOW_S:
        try:
            files = _status(str(group))
            if files:
                _note("第②招为空，已并入工作区未提交改动（第③招）")
        except Exception as e:  # noqa: BLE001
            _note(f"第③招 git status 失败（{type(e).__name__}：{e}）→ 退到第④招")
            git_failed = True
            files = []
    if files:                                   # git 通道出了结果
        return sorted(files, key=lambda x: x["path"]), "git"
    # ④git 不可用（退过招），或 git 这一招查出来是空的（②③都没数出东西）→ 读会话记录
    files = _from_transcript(str(group), session_file)
    if files:
        return sorted(files, key=lambda x: x["path"]), "transcript"
    # ⑤都没有
    return [], "none"
