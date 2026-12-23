#!/usr/bin/env python3
"""v0.28.0 单测：RENAME-5a 悬空桌面链接静态钉（2026-12-16）.

对 windows-wsl/core.go 与 main_windows.go 原文钉四条（静态断言，不发 HTTP）：
① core.go 有 func DesktopEntryPresent(p string) bool {，函数体里是 os.Lstat(p)、没有 os.Stat；
② DanglingLink 的函数体里 os.Lstat 与 os.Stat 都出现；
③ scanUninstallTargets 的函数体（从 func scanUninstallTargets() UninstallScan { 那一行
   到下一个 \\nfunc 之前）里 DesktopEntryPresent( 出现 2 次、pathExists( 出现 2 次；
④ runInstall 的函数体里 SweepDanglingDesktopEntries(d, LegacyDesktopEntryNames())
   出现 1 次、desktopDir() 恰出现 1 次（取桌面目录只调一次），且调用位置在
   hits := detectLegacyEnv() 之后。

跑法（容器内或宿主）：python3 -I -B tests/test_v0280_rename5a.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CORE_GO = (ROOT / "windows-wsl" / "core.go").read_text(encoding="utf-8")
MAIN_GO = (ROOT / "windows-wsl" / "main_windows.go").read_text(encoding="utf-8")


def go_func_body(src: str, sig: str) -> str:
    """取一个顶层 Go 函数的原文：从签名行起，到下一个「\\nfunc」之前；文件末尾没有下一个
    func 时取到文件尾。"""
    i = src.index(sig)
    j = src.find("\nfunc ", i)
    return src[i:] if j == -1 else src[i:j]


DESKTOP_BODY = go_func_body(CORE_GO, "func DesktopEntryPresent(p string) bool {")
DANGLING_BODY = go_func_body(CORE_GO, "func DanglingLink(p string) bool {")
SCAN_BODY = go_func_body(MAIN_GO, "func scanUninstallTargets() UninstallScan {")
INSTALL_BODY = go_func_body(MAIN_GO, "func runInstall(pkgDir string) {")


class Rename5aStaticPins(unittest.TestCase):
    """RENAME-5a：悬空桌面链接四条静态钉。"""

    def test_desktop_entry_present_uses_lstat_only(self):
        # 按链接本身判：Lstat 成功即真；函数体里不许出现 os.Stat（悬空链接它扫不到）
        self.assertIn("func DesktopEntryPresent(p string) bool {", DESKTOP_BODY)
        self.assertIn("os.Lstat(p)", DESKTOP_BODY)
        self.assertNotIn("os.Stat", DESKTOP_BODY)

    def test_dangling_link_uses_lstat_and_stat(self):
        # 三条同时成立才算悬空：Lstat 成功、是符号链接、目标 Stat 失败
        self.assertIn("os.Lstat", DANGLING_BODY)
        self.assertIn("os.Stat", DANGLING_BODY)

    def test_scan_uninstall_targets_entry_loops(self):
        # 新旧两个桌面入口循环改按链接本身判（DesktopEntryPresent）；两个安装目录仍 pathExists
        self.assertEqual(SCAN_BODY.count("DesktopEntryPresent("), 2)
        self.assertEqual(SCAN_BODY.count("pathExists("), 2)

    def test_run_install_sweeps_after_legacy_check(self):
        # 安装器只在旧环境检测通过之后顺手摘坏链接，且只摘旧版三个入口名里的；
        # 桌面目录只取一次（Windows 上每调一次起一个 PowerShell）
        call = "SweepDanglingDesktopEntries(d, LegacyDesktopEntryNames())"
        self.assertEqual(INSTALL_BODY.count(call), 1)
        self.assertEqual(INSTALL_BODY.count("desktopDir()"), 1)
        self.assertGreater(
            INSTALL_BODY.index(call), INSTALL_BODY.index("hits := detectLegacyEnv()")
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
