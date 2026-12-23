#!/usr/bin/env python3
"""test_product_names.py — 命名单一真源哨兵（README 四十二.5；RENAME-2a 立班）。

钉两件事：
① 各路取法与 product.json 一致：shell 加载器输出（scripts/product_info.py --sh）、
   Go 生成文件 windows-wsl/core_names.go（且可再生成复现＝没被手改）、
   windows-wsl/go.mod 模块名。
② 扫「不许再出现名字字面量」的文件范围：scripts/*.sh、Dockerfile*、windows/*（一层）、
   windows-wsl/（一层全部文本文件，core_names.go 生成文件除外）、scripts/product_assets.py、
   backend/*.py、sandbox/*.py、frontend/（一层）、syncthing/（一层 *.sh 与 README.md，
   不进 syncthing/config/）、tao-agent/src/*.rs、design/ 下的 .md/.json/.css/.html/.py、
   本项目 README.md、workspace/*/Tao.md（范围＝RENAME-3b 班扩大；UX20-1 起正式名 Tao.md）。
   命中 ALLOWLIST 之外的旧名字面量即红；ALLOWLIST（路径＋允许命中行数＋理由）列出
   RENAME-4a（2026-12-16）收工后仍合法保留旧名字面量的位置（读兼容常量、事实陈述），
   测试断言实际命中行数与清单写的数严丝合缝——多了是越界、少了是清单过期，都红。
   宿主路径字面量随目录改名清零（旧目录名 → tao）。余 4 条：读兼容常量 2 条、
   事实陈述 2 条。

只用标准库；不在容器外起服务。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCT_JSON = ROOT / "product.json"
GEN_GO = ROOT / "windows-wsl" / "core_names.go"

# 旧名字面量（内部标识族＋对外显示串族；RENAME-3a 起两族都进本表）
NAME_PATTERNS = ("ntd-herdr-studio", "NTD-Herdr-Studio", "NTDStudio", "herdr-studio",
                 "NTD 工作台", "NTD工作台", "NTD工作文件夹", "NTD Herdr", "NTD AI", "NTD_ANSI",
                 "NTD herdr-studio")

# product.json 字段 -> Go 常量（与 scripts/product_info.py 的 GO_MAP 保持一致）
GO_FIELD_MAP = {
    "Slug": "slug",
    "DistroName": "wsl_distro",
    "LocalDirName": "install_dir",
    "MutexName": "launcher_mutex",
    "StatusWindowClass": "status_window_class",
    "RootfsGlob": "installer_rootfs_glob",
    "RootfsPrefixLegacy": "rootfs_prefix_legacy",
    # 对外显示名（RENAME-3a 加，与 product_info.py 的 GO_MAP 保持一致）
    "DisplayName": "display_name",
    "ExePrefix": "exe_prefix",
    "ShortcutName": "shortcut_name",
    "FolderShortcutName": "folder_shortcut_name",
    "FolderLinkName": "folder_link_name",
    # 旧名（RENAME-3c 加，与 product_info.py 的 GO_MAP 保持一致）
    "LegacyDistroName": "legacy_wsl_distro",
    "LegacyLocalDirName": "legacy_install_dir",
    "LegacyShortcutName": "legacy_shortcut_name",
    "LegacyFolderShortcutName": "legacy_folder_shortcut_name",
    "LegacyFolderLinkName": "legacy_folder_link_name",
    "LegacyExePrefix": "legacy_exe_prefix",
}

# RENAME-4a（2026-12-16）收紧：子目录改名（旧目录名 → tao），7 条宿主路径字面量
# 清零并从清单删除；每条改「（允许命中行数, 理由）」，测试断言实际命中行数与清单
# 严丝合缝——多了是越界、少了是清单过期，都红。余 4 条：读兼容常量 2 条、事实陈述 2 条。
ALLOWLIST = {
    # —— 读兼容常量（旧标记的存档能读，写入只写新值）——
    "backend/ui_config.py": (1, "KIND_LEGACY 读兼容常量（旧存档能读）"),
    "backend/conversations.py": (1, "KIND_LEGACY 读兼容常量（旧存档能读）"),
    # —— 事实陈述 ——
    "README.md": (1, "首行「原 ntd-herdr-studio」＝改名出处说明（全文别处不许再有）"),
    "design/README.md": (1, "第 10 行＝设计稿交接当时的事实陈述"),
}


def _names() -> dict:
    return json.loads(PRODUCT_JSON.read_text(encoding="utf-8"))


def _loader_vars() -> dict:
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "product_info.py"), "--sh"],
        capture_output=True, text=True, check=True).stdout
    vars_: dict[str, str] = {}
    for ln in out.splitlines():
        m = re.match(r"^export (PRODUCT_[A-Z_]+)=(.*)$", ln)
        if m:
            v = m.group(2)
            if v.startswith("'") and v.endswith("'"):
                v = v[1:-1].replace("'\\''", "'")
            vars_[m.group(1)] = v
    return vars_


def _scope_files() -> list[Path]:
    files: list[Path] = []
    files += sorted((ROOT / "scripts").glob("*.sh"))
    files += sorted(ROOT.glob("Dockerfile*"))
    files += [q for q in sorted((ROOT / "windows").iterdir()) if q.is_file()]
    files += [q for q in sorted((ROOT / "windows-wsl").glob("*.go"))
              if q.name != "core_names.go"]
    files.append(ROOT / "scripts" / "product_assets.py")
    # —— RENAME-3b（2026-12-15）扩大的范围 ——
    files += sorted((ROOT / "backend").glob("*.py"))
    files += sorted((ROOT / "sandbox").glob("*.py"))
    files += [q for q in sorted((ROOT / "frontend").iterdir()) if q.is_file()]
    files += [q for q in sorted((ROOT / "windows-wsl").iterdir())
              if q.is_file() and q.suffix != ".go"]
    files += sorted((ROOT / "syncthing").glob("*.sh"))
    files.append(ROOT / "syncthing" / "README.md")
    files += sorted((ROOT / "tao-agent" / "src").glob("*.rs"))
    files += [q for q in sorted((ROOT / "design").rglob("*"))
              if q.is_file() and q.suffix in (".md", ".json", ".css", ".html", ".py")]
    files.append(ROOT / "README.md")
    files += sorted((ROOT / "workspace").glob("*/Tao.md"))
    seen: set[Path] = set()
    uniq: list[Path] = []
    for q in files:
        if q not in seen:
            seen.add(q)
            uniq.append(q)
    return uniq


class TestLoaderMatchesProductJson(unittest.TestCase):
    """① shell 加载器输出与 product.json 逐字段一致。"""

    def test_loader_output_matches(self):
        names = _names()
        got = _loader_vars()
        for k, v in names.items():
            if k.startswith("_"):
                continue
            self.assertEqual(got.get("PRODUCT_" + k.upper()), str(v),
                             f"加载器 PRODUCT_{k.upper()} 与 product.json 不一致")


class TestGoGeneratedFile(unittest.TestCase):
    """① Go 生成文件与 product.json 一致，且再生成可复现（没被手改）。"""

    def test_core_names_values(self):
        names = _names()
        text = GEN_GO.read_text(encoding="utf-8")
        for const, field in GO_FIELD_MAP.items():
            want = names[field]
            m = re.search(r'^\s*%s\s*=\s*"([^"]*)"' % const, text, re.M)
            self.assertIsNotNone(m, f"core_names.go 缺常量 {const}")
            self.assertEqual(m.group(1), want, f"core_names.go {const} 与 product.json.{field} 不一致")

    def test_regeneration_reproducible(self):
        out = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "product_info.py"), "--go"],
            capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, GEN_GO.read_text(encoding="utf-8"),
                         "core_names.go 与再生成输出不一致＝被手改过（勿手改，跑 python3 scripts/product_info.py --go 重生成）")

    def test_go_mod_module_name(self):
        names = _names()
        text = (ROOT / "windows-wsl" / "go.mod").read_text(encoding="utf-8")
        m = re.search(r"^module (\S+)$", text, re.M)
        self.assertIsNotNone(m, "go.mod 缺 module 行")
        self.assertEqual(m.group(1), names["go_module"], "go.mod module 与 product.json.go_module 不一致")


class TestNoStrayNameLiterals(unittest.TestCase):
    """② 扫描范围内不许再出现旧名字面量（允许清单除外）；清单过期也红。"""

    def test_scope_clean(self):
        offenders: list[str] = []
        hit_by_file: dict[str, list[str]] = {}
        for p in _scope_files():
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                offenders.append(f"{p.relative_to(ROOT)}: <二进制文件，人工核>")
                continue
            for i, ln in enumerate(lines, 1):
                if any(s in ln for s in NAME_PATTERNS):
                    hit_by_file.setdefault(str(p.relative_to(ROOT)), []).append(f"{i}: {ln.strip()[:120]}")
        for f, hits in sorted(hit_by_file.items()):
            if f not in ALLOWLIST:
                offenders.append(f"{f}（不在允许清单）: " + "；".join(hits[:3]))
        for f, (want, why) in sorted(ALLOWLIST.items()):
            got = len(hit_by_file.get(f, []))
            if got == 0:
                offenders.append(f"{f}: 允许清单过期（已零命中，请删这行清单）")
            elif got != want:
                offenders.append(f"{f}: 命中 {got} 行 ≠ 清单允许 {want} 行（{why}）——多了是越界、少了是清单过期")
        self.assertEqual(offenders, [], "旧名字面量越界／清单过期：\n" + "\n".join(offenders))


if __name__ == "__main__":
    unittest.main(verbosity=2)
