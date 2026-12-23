#!/usr/bin/env python3
"""product_info.py — 读命名单一真源 product.json（README 四十二.5，RENAME-2a 立源）。

用法：
    python3 scripts/product_info.py --sh    # 打印 export PRODUCT_*=…（shell 取法，product_env.sh eval 用）
    python3 scripts/product_info.py --go    # 打印 Go 常量块（windows-wsl/core_names.go 的生成源）

口径：
- 值一律以仓库根 product.json 为唯一来源，本脚本不含任何名字字面量；
- 改值归 RENAME-2b 班；本文件与 product.json 同在 scripts 的上层（仓库根）。
只用标准库。
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent

# --go 用：product.json 字段 -> Go 常量（安装器与脚本取的名字）
GO_MAP: list[tuple[str, str]] = [
    ("slug", "Slug"),
    ("wsl_distro", "DistroName"),
    ("install_dir", "LocalDirName"),
    ("launcher_mutex", "MutexName"),
    ("status_window_class", "StatusWindowClass"),
    ("installer_rootfs_glob", "RootfsGlob"),
    ("rootfs_prefix_legacy", "RootfsPrefixLegacy"),
    # 对外显示名（RENAME-3a 班加；LauncherExeName 由 ExePrefix + ".exe" 派生）
    ("display_name", "DisplayName"),
    ("exe_prefix", "ExePrefix"),
    ("shortcut_name", "ShortcutName"),
    ("folder_shortcut_name", "FolderShortcutName"),
    ("folder_link_name", "FolderLinkName"),
    # 旧名（RENAME-3c 班加：只用于认旧环境与清理旧环境，安装器／卸载器拼参数用）
    ("legacy_wsl_distro", "LegacyDistroName"),
    ("legacy_install_dir", "LegacyLocalDirName"),
    ("legacy_shortcut_name", "LegacyShortcutName"),
    ("legacy_folder_shortcut_name", "LegacyFolderShortcutName"),
    ("legacy_folder_link_name", "LegacyFolderLinkName"),
    ("legacy_exe_prefix", "LegacyExePrefix"),
]


def load() -> dict:
    return json.loads((APP_DIR / "product.json").read_text(encoding="utf-8"))


def main() -> int:
    names = load()
    args = set(sys.argv[1:])
    if "--sh" in args:
        for k in names:
            if k.startswith("_"):
                continue
            print("export PRODUCT_%s=%s" % (k.upper(), shlex.quote(str(names[k]))))
        return 0
    if "--go" in args:
        width = max(len(c) for _, c in GO_MAP)
        out = [
            "// Code generated from product.json（命名单一真源，README 四十二.5）；勿手改。",
            "// 生成命令：python3 scripts/product_info.py --go > windows-wsl/core_names.go",
            "// 值以仓库根 product.json 为唯一来源；改值归 RENAME-2b 班（对外显示名归 RENAME-3）。",
            "package main",
            "",
            "const (",
        ]
        for field, const in GO_MAP:
            out.append("\t%-*s = %s" % (width, const, json.dumps(names[field], ensure_ascii=False)))
        out.append("\t%-*s = ExePrefix + \".exe\"" % (width, "LauncherExeName"))
        out.append(")")
        print("\n".join(out))
        return 0
    sys.stderr.write("用法：product_info.py --sh | --go\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
