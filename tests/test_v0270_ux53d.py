#!/usr/bin/env python3
"""v0.27.0 第 53d 班单测：「映射到桌面」抽屉只留 WSL2 本地直连（README 四十.35.1④ 口径改）。

D1  frontend/index.html：抽屉里 WinFsp/rclone 下载、安装包、脚本生成、当前挂载 UI 整块删；
    只剩路径展示 +「一键复制路径」＋两句白话（含『Tao工作文件夹』快捷方式与地址栏用法）；
    #mount-btn title 去 rclone 提法；缓存 ?v=0.27.0-ux4 ×3。
D2  frontend/app.js：bindMountDrawer 只剩开关抽屉＋mount-wsl-copy 复制接线；
    loadInstallers／refreshMount／renderMountList／挂载轮询全删；后端 /api/mount/* 调用在前端归零。
D3  backend/main.py：WebDAV 接口保留（/api/mount/installers、/api/mount/tokens、script.bat 等字面仍在），
    免得破坏旧单测与 Windows 包挂载脚本。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0152／test_v0270_ux51 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux53d.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestUX53DMountDrawerClean(unittest.TestCase):
    """D1/D2 抽屉只留本地直连。"""

    def setUp(self):
        self.html = _read("frontend/index.html")
        self.app = _read("frontend/app.js")

    def test_drawer_kept_only_direct(self):
        self.assertIn('id="mount-drawer"', self.html)
        self.assertIn("\\\\wsl.localhost\\tao\\share", self.html)
        self.assertIn('id="mount-wsl-path"', self.html)
        self.assertIn('id="mount-wsl-copy"', self.html)
        self.assertIn("复制路径", self.html)
        self.assertIn("Tao工作文件夹", self.html)
        self.assertIn("资源管理器地址栏", self.html)

    def test_drawer_legacy_ui_gone(self):
        for banned in ("rclone", "WinFsp", "安装包一键下载", "生成挂载脚本", "自配 WebDAV", "当前挂载"):
            self.assertNotIn(banned, self.html, banned)   # 旧 UI 字样全仓不再出现（mount-adv/mount-steps 类名被别的抽屉共用，只查本抽屉块）
        block = self.html.split('id="mount-drawer"', 1)[1].split('</aside>', 1)[0]
        for banned in ("mount-adv", "mount-steps"):
            self.assertNotIn(banned, block, banned)
        for eid in ("mount-installers", "mount-create", "mount-name", "mount-out",
                    "mount-bat-dl", "mount-url", "mount-url-copy", "mount-list", "mount-error"):
            self.assertNotIn('id="%s"' % eid, block, eid)

    def test_btn_title_clean(self):
        self.assertIn('id="mount-btn" title="打开工作文件夹（WSL2 直连）"', self.html)
        self.assertNotIn("临时挂载到桌面", self.html)

    def test_app_js_slim_bindings(self):
        self.assertIn("mount-wsl-copy", self.app)
        self.assertIn("copyText($('mount-wsl-path').textContent || '', '已复制工作文件夹路径')", self.app)
        for dead in ("loadInstallers", "refreshMount", "renderMountList", "startMountPoll",
                     "stopMountPoll", "collapseMountOut", "mountTyping", "mountState"):
            self.assertNotIn(dead, self.app, dead)
        self.assertNotIn("/api/mount/", self.app)   # 前端不再调挂载接口

    def test_cache_bust_53d(self):
        self.assertEqual(self.html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(self.html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做再升）
        self.assertEqual(self.html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(self.html.count("?v=0.29.3-ux4"), 1)   # screen.js 未动，仍在 ux4
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", self.app)


class TestUX53DBackendKept(unittest.TestCase):
    """D3 后端 WebDAV 接口与挂载脚本生成保留。"""

    def setUp(self):
        self.py = _read("backend/main.py")

    def test_mount_api_endpoints_intact(self):
        for s in ('"/api/mount/installers"', "/api/mount/tokens", "script.bat", "/dav/"):
            self.assertIn(s, self.py, s)


if __name__ == "__main__":
    unittest.main()
