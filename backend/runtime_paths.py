"""统一运行目录选址（UX20-2b2 规格 1）。

优先级固定（空串视未设；只 stat 路径、不读目录内容、不创建/迁移/合并任何文件）：
1. 非空 TAO_CONFIG_DIR：显式选择，胜旧变量。
2. 仅非空 CLAUDE_CONFIG_DIR：旧配置输入兼容，原址使用。
3. 都未设：默认父目录下的 tao-home / claude-home——
   都不在 → 新 tao-home；仅一个是现有目录 → 用在的那个（旧目录不搬）；
   两者同一真实目录 → 用 tao-home 路径；两个不同目录同时存在 → 拒绝隐式选边，
   人话报错请设置 TAO_CONFIG_DIR（不合并、不删、不悄悄丢掉一边历史）。
4. 选定/候选路径上已有对象但不是目录、坏链接或候选冲突 → 清楚报错，不回落新空目录。

用法：Python 消费者 `from backend.runtime_paths import resolve_runtime_home`；
shell 用脚本 CLI（stdout 只输出路径，错误走 stderr＋非零码，命令替换必须配 `|| 处理`）。
允许清单（UX20-2b2）：旧变量名 CLAUDE_CONFIG_DIR 与旧目录名 claude-home 的字面
只保留在本模块选址兼容逻辑、相关测试夹具与事实说明中。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_RUNTIME_PARENT = "/app/runtime"
NEW_HOME_NAME = "tao-home"
LEGACY_HOME_NAME = "claude-home"   # 旧目录名；仅选址兼容保留（允许清单内）


class RuntimePathError(RuntimeError):
    """选址失败（冲突／对象不是目录／坏链接）；消息为人话，调用方原样展示。"""


def _absolute(raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else Path(os.path.abspath(raw))


def _validate_existing_dir(p: Path, what: str, hint: str) -> None:
    if p.is_symlink() and not p.exists():
        raise RuntimePathError(f"{what} {p} 是坏链接（指向的对象不存在）；{hint}")
    if p.exists() and not p.is_dir():
        raise RuntimePathError(f"{what} {p} 已存在但不是目录；{hint}")


def _explicit_from_env(name: str) -> Path | None:
    raw = os.environ.get(name)
    if not raw:
        return None
    p = _absolute(raw)
    _validate_existing_dir(p, f"{name} 指定的运行目录",
                           "不回落新建空目录，请修正该路径或显式设置 TAO_CONFIG_DIR。")
    return p


def resolve_runtime_home(runtime_parent: str | Path | None = None) -> Path:
    """按固定优先级解析运行根目录；只读路径状态，绝不创建、迁移、合并。"""
    explicit = _explicit_from_env("TAO_CONFIG_DIR")
    if explicit is not None:
        return explicit
    legacy = _explicit_from_env("CLAUDE_CONFIG_DIR")
    if legacy is not None:
        return legacy
    parent = Path(runtime_parent) if runtime_parent is not None else Path(DEFAULT_RUNTIME_PARENT)
    new, old = parent / NEW_HOME_NAME, parent / LEGACY_HOME_NAME
    # 默认候选只认「现有目录」；候选位置上已有非目录对象（含坏链接）都算冲突
    for cand, what in ((new, "默认新目录"), (old, "默认旧目录")):
        _validate_existing_dir(cand, what, "不替你隐式选边，请设置 TAO_CONFIG_DIR 明确指定。")
    new_dir, old_dir = new.is_dir(), old.is_dir()
    if new_dir and old_dir:
        if new.samefile(old):      # 同一真实目录（含软链互指）→ 用 tao-home 路径
            return new
        raise RuntimePathError(
            f"{new} 与 {old} 是两个不同的现有目录，各自可能留有会话历史；"
            "不合并、不删除、不悄悄丢掉任何一边。请设置 TAO_CONFIG_DIR 明确指定用哪一个。")
    if old_dir:                    # 仅旧目录在 → 原址使用（旧目录不搬）
        return old
    return new                     # 都不在、或仅新目录在 → 新 tao-home


def _main(argv: list[str]) -> int:
    parent = None
    rest = list(argv)
    if rest and rest[0] == "--runtime-parent":
        if len(rest) < 2:
            print("用法: runtime_paths.py [--runtime-parent <目录>]", file=sys.stderr)
            return 2
        parent = rest[1]
        rest = rest[2:]
    if rest:
        print(f"未知参数: {rest[0]}", file=sys.stderr)
        return 2
    try:
        print(resolve_runtime_home(parent))
        return 0
    except RuntimePathError as e:
        print(f"运行目录选址失败：{e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
