#!/usr/bin/env python3
"""tao v0.13 · /share 内置 git 版本库（纯本地，README 第二十四节 7.5 小节）.

- /share 整体是一个 git 仓库（默认分支 main），身份固定 Herdr Studio，无任何远端。
- 三类自动提交：commit.sh（wiki 收录/分拣闸）、30 分钟定时快照线程、网页手动提交。
- restore：恢复前先自动提交当前状态（保证可再恢复）；config/sops 永不入库亦永不参与恢复。
- 红线：git 操作只在 /share 内；仓库损坏只降级（接口 503），不影响服务启动。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

GIT_BIN = os.environ.get("GIT_STORE_BIN", "git")
GIT_ROOT = Path(os.environ.get("STUDIO_SHARE_DIR", "/share"))
BRANCH = "main"
AUTHOR = "Herdr Studio <studio@localhost>"
AUTO_AUTHOR = "Herdr Studio Auto <studio@localhost>"
SNAPSHOT_INTERVAL_S = 30 * 60
SNAPSHOT_DIRS = ("cap1", "solo1", "resident", "download")


def commit_sh_path() -> Path:
    """commit.sh 落点随 GIT_ROOT 走（容器内即 /share/llmwiki/_meta/commit.sh）。"""
    return GIT_ROOT / "llmwiki" / "_meta" / "commit.sh"

COMMIT_SH = """#!/usr/bin/env bash
# /share/llmwiki/_meta/commit.sh —— wiki 收录/分拣后调一次的入库闸提交（v0.13 内置 git）
# 用法: bash commit.sh ["<说明>"]   纯本地提交，无远端不推送；无变更则不动历史
# v0.15.1：提交前强制走密钥替换闸（POST /api/vault/redact-changed）——
#           把本次要提交的 wiki 文件里的密钥原文换成 {{vault:名字}} 代码。
#           后端不可达／拒绝 → **不提交**（强制替换不因控制面没起而失效），非 0 退出。
set -euo pipefail
MSG="${1:-wiki: 更新知识库}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
API_BASE="${STUDIO_API_BASE:-http://127.0.0.1:8410}"

# ---- 1) 收集本次要提交的 wiki 文件（相对仓库根）→ 绝对路径 JSON
PAYLOAD="$(python3 - "$ROOT" <<'PY'
import json, os, subprocess, sys
root = sys.argv[1]


def git(*args):
    return subprocess.run(["git", "-C", root, *args], capture_output=True,
                          text=True, timeout=60).stdout


try:
    top = git("rev-parse", "--show-toplevel").strip() or root
except Exception:
    top = root
try:
    out = git("status", "--porcelain", "-z", "-uall", "--", "llmwiki")
except Exception:
    out = ""
paths = []
parts = out.split("\\0")
i = 0
while i < len(parts):
    ent = parts[i]
    i += 1
    if not ent:
        continue
    status, path = ent[:2], ent[3:]
    if status[:1] in ("R", "C"):
        i += 1          # 改名/复制：下一段是旧路径，跳过
        continue
    if "D" in status:
        continue        # 已删除的文件没有内容可替换
    paths.append(os.path.join(top, path))
print(json.dumps({"paths": paths}))
PY
)"

# ---- 2) 强制替换闸：后端不可达或拒绝 → 不提交
TMP_BODY="$(mktemp)"
TMP_ERR="$(mktemp)"
trap 'rm -f "$TMP_BODY" "$TMP_ERR"' EXIT
CODE="$(curl -sS -m 120 -o "$TMP_BODY" -w '%{http_code}' \\
  -X POST -H 'Content-Type: application/json' --data-binary "$PAYLOAD" \\
  "$API_BASE/api/vault/redact-changed" 2>"$TMP_ERR" || true)"
CODE="${CODE:-000}"
if [ "$CODE" != "200" ]; then
  echo "密钥替换闸未通过（HTTP ${CODE}）——本次不提交。" >&2
  echo "后端不可达或拒绝替换；请先确认 Tao 工作台控制面已启动（${API_BASE}），再重跑本脚本。" >&2
  [ -s "$TMP_ERR" ] && sed 's/^/[替换闸] /' "$TMP_ERR" >&2
  exit 3
fi
python3 - "$TMP_BODY" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    d = {}
files = d.get("files") or []
total = d.get("total", 0)
hit_files = [f for f in files if f.get("hits")]
print("密钥替换闸：%d 处命中已换成代码（涉 %d 个文件）" % (total, len(hit_files)))
for f in hit_files:
    print("  - %s（%d 处）" % (f.get("path", ""), len(f.get("hits") or [])))
PY

# ---- 3) 正常提交
git add llmwiki
if git diff --cached --quiet; then
  echo "无变更，未提交"
  exit 0
fi
git -c core.hooksPath=/dev/null commit --quiet \\
  --author="Herdr Studio Auto <studio@localhost>" \\
  -m "$MSG"
git log -1 --pretty=format:"%h %s"
echo
"""


class GitStoreError(Exception):
    """仓库不可用/损坏时的降级错误；detail 是给人看的一句原因。"""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


# ---------------------------------------------------------------- 基础

def repo_available() -> bool:
    return (GIT_ROOT / ".git").is_dir()


def _git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    if not repo_available():
        raise GitStoreError("历史版本不可用：/share 还不是 git 仓库")
    try:
        p = subprocess.run(
            [GIT_BIN, *args], cwd=str(GIT_ROOT), capture_output=True, text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        raise GitStoreError(f"历史版本不可用：git 执行异常（{type(e).__name__}）") from None
    return p


def _must(p: subprocess.CompletedProcess, what: str) -> subprocess.CompletedProcess:
    if p.returncode != 0:
        raise GitStoreError(f"历史版本不可用：{what} 失败（rc={p.returncode}）")
    return p


def ensure_repo() -> bool:
    """幂等补齐：init（main 分支）＋身份＋首个出厂提交。返回仓库是否可用。"""
    try:
        if not repo_available():
            subprocess.run([GIT_BIN, "init", "-b", BRANCH], cwd=str(GIT_ROOT),
                           capture_output=True, text=True, timeout=30, check=True)
        _git("config", "user.name", "Herdr Studio")
        _git("config", "user.email", "studio@localhost")
        _git("config", "core.quotepath", "false")  # 中文文件名不打引号
        head = _git("rev-parse", "--verify", "HEAD")
        if head.returncode != 0:  # 空仓库 → 打出厂基线提交（可回恢复的起点）
            _git("add", "-A")
            if _git("diff", "--cached", "--quiet").returncode != 0:
                _must(_git("commit", "-m", "init: /share 出厂初始化",
                           f"--author={AUTHOR}"), "首个提交")
        return True
    except (GitStoreError, subprocess.CalledProcessError):
        return False


def ensure_commit_sh() -> str:
    """幂等落 commit.sh（wiki 收录/分拣闸用）；返回路径或空串。

    v0.15.1：内容有变时也更新已有文件（老版本 commit.sh 不含密钥替换闸，
    必须被新版覆盖——否则等于强制替换失效）。写入走临时文件＋原子替换。
    """
    try:
        p = commit_sh_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = ""
        if p.exists():
            try:
                cur = p.read_text(encoding="utf-8")
            except OSError:
                cur = ""
        if cur != COMMIT_SH:
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(COMMIT_SH, encoding="utf-8")
            tmp.chmod(0o755)
            os.replace(tmp, p)
        elif p.exists():
            p.chmod(0o755)
        return str(p)
    except OSError:
        return ""


# ---------------------------------------------------------------- 提交与快照

def commit(message: str, author: str = AUTO_AUTHOR, add_all: bool = True) -> dict | None:
    """提交当前变更；无变更返回 None。author 传完整 'Name <email>'."""
    if add_all:
        _must(_git("add", "-A"), "git add")
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return None
    _must(_git("commit", "-m", message, f"--author={author}"), "git commit")
    return commit_info("HEAD")


# ---------------------------------------------------------------- 提交前替换闸（v0.15.1）
# 主程序（main.py）注册「提交前强制替换」钩子：把本次要提交的 wiki 文件里的密钥
# 换成 {{vault:名字}} 代码。git_store 只负责在提交前调它——不依赖保险箱模块，
# 避免 git_store ← secrets 的依赖环。钩子失败只告警、不挡提交（提交闸另有硬闸）。

_PRE_COMMIT_HOOK = None


def set_pre_commit_hook(fn) -> None:
    """注册提交前钩子（可传 None 注销）。"""
    global _PRE_COMMIT_HOOK
    _PRE_COMMIT_HOOK = fn


def _run_pre_commit_hook() -> None:
    if _PRE_COMMIT_HOOK is None:
        return
    try:
        _PRE_COMMIT_HOOK()
    except Exception as e:  # noqa: BLE001 —— 钩子失败只告警，不拖垮提交
        print(f"[git] 提交前替换闸异常（继续提交）: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)


def run_pre_commit_hook() -> None:
    """提交前替换闸的公开入口：内置 30 分钟快照与网页「提交版本」走这一个函数."""
    _run_pre_commit_hook()


def dirty_count(paths: tuple[str, ...] = SNAPSHOT_DIRS) -> int:
    """指定路径下的未提交变更文件数（porcelain 行数）。"""
    p = _git("status", "--porcelain")
    if p.returncode != 0:
        raise GitStoreError("历史版本不可用：git status 失败")
    rows = [ln for ln in p.stdout.splitlines() if ln.strip()]
    if not paths:
        return len(rows)
    prefixes = tuple(f"{d}/" for d in paths)
    return len([ln for ln in rows if ln[3:].lstrip('"').startswith(prefixes)])


def changed_paths(prefix: str = "llmwiki") -> list[str]:
    """相对 HEAD 新增或修改的文件（仓库根的绝对路径）.

    用 `git status --porcelain -z -uall`：-z 时路径不带引号（中文名安全），
    -uall 展开未跟踪目录（否则只报目录名，拿不到里面的文件）；
    改名/复制的第二段（旧路径）要跳过，已删除的文件没有内容可替换也跳过。
    """
    p = _git("status", "--porcelain", "-z", "-uall", "--", prefix)
    if p.returncode != 0:
        raise GitStoreError("历史版本不可用：git status 失败")
    out: list[str] = []
    parts = p.stdout.split("\0")
    i = 0
    while i < len(parts):
        ent = parts[i]
        i += 1
        if not ent:
            continue
        status, path = ent[:2], ent[3:]
        if status[:1] in ("R", "C"):
            i += 1                      # 改名/复制：下一段是旧路径
            continue
        if "D" in status:
            continue                    # 已删除：无内容
        out.append(str(GIT_ROOT / path))
    return out


def snapshot_if_dirty() -> str:
    """定时快照：四个工作目录有变更才提交（信息 snapshot: N 个文件变更）."""
    n = dirty_count()
    if n <= 0:
        return ""
    _run_pre_commit_hook()
    r = commit(f"snapshot: {n} 个文件变更")
    return (r or {}).get("hash", "")


def start_snapshot_thread(stop_event: threading.Event) -> threading.Thread:
    def _loop() -> None:
        # 首拍等满一个周期再查，避免和出厂基线提交打架
        while not stop_event.wait(SNAPSHOT_INTERVAL_S):
            try:
                snapshot_if_dirty()
            except Exception as e:  # noqa: BLE001 —— 仓库损坏只降级，不拖垮服务
                print(f"[git-snapshot] {type(e).__name__}: {e}", flush=True)

    t = threading.Thread(target=_loop, name="git-snapshot", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- 查询与恢复

def commit_info(rev: str) -> dict:
    # %x00 由 git 在输出里渲染成 NUL，参数本身不含 NUL 字节（subprocess 拒绝）
    NUL = "\x00"
    p = _must(_git("show", "--name-status",
                   "--pretty=format:%H%x00%h%x00%aI%x00%s", rev), "git show")
    first, _, rest = p.stdout.partition("\n")
    h, short, at, subj = (first.split(NUL) + ["", "", "", ""])[:4]
    files: list[dict] = []
    for ln in rest.splitlines():
        if not ln.strip():
            continue
        parts_ = ln.split("\t", 1)
        files.append({"action": parts_[0][:1], "path": parts_[1] if len(parts_) > 1 else ""})
    return {"hash": h, "short": short, "time": at, "message": subj,
            "files_changed": len(files), "files": files}


def log(limit: int = 30) -> list[dict]:
    limit = max(1, min(int(limit), 100))
    NUL = "\x00"
    p = _must(_git("log", "-n", str(limit), "--name-status",
                   "--pretty=format:@C@%H%x00%h%x00%aI%x00%s"), "git log")
    out: list[dict] = []
    cur: dict | None = None
    for ln in p.stdout.splitlines():
        if ln.startswith("@C@"):
            if cur:
                out.append(cur)
            h, short, at, subj = ln[3:].split(NUL)
            cur = {"hash": h, "short": short, "time": at, "message": subj,
                   "files_changed": 0, "files": []}
        elif cur is not None and ln.strip():
            parts_ = ln.split("\t", 1)
            cur["files"].append({"action": parts_[0][:1],
                                 "path": parts_[1] if len(parts_) > 1 else ""})
            cur["files_changed"] += 1
    if cur:
        out.append(cur)
    return out


def restore(commit_hash: str) -> dict:
    """恢复到指定提交：先自动保存当前状态（可再恢复），再 checkout 该提交的文件。

    保险箱目录（config/sops）从未入库，天然不参与恢复；恢复完成后即提交，
    工作区不悬挂未提交变更。
    """
    p = _git("cat-file", "-e", f"{commit_hash}^{{commit}}")
    if p.returncode != 0:
        raise GitStoreError(f"提交不存在：{commit_hash}")
    target = commit_info(commit_hash)
    auto = commit("auto: 恢复前保存当前状态")
    _must(_git("checkout", target["hash"], "--", "."), "git checkout 恢复")
    commit(f"restore: 已恢复到 {target['short']}（{target['message']}）")
    return {"ok": True, "restored_to": target["short"],
            "auto_save_commit": (auto or {}).get("short", "")}
