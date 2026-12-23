#!/usr/bin/env python3
"""v0.27.0 第 52 班单测（J 真机深度体验修复，README 四十.36）：
两套皮肤对话框修宽＋「映射到桌面」WSL2 直连置顶＋静态资源缓存破除。

W1  packs/sanguo/extra.css 与 packs/shanhaijing/extra.css：#chat-stream／#composer 不再限宽
    760px 居中（随主界面同宽）；我方气泡行 70% 帽保留（气泡形状不变）；
W2  frontend/index.html：「映射到桌面」抽屉重构——顶部 WSL2 直连工作文件夹
    （\\wsl.localhost\tao\share）＋一键复制路径按钮＋桌面「Tao工作文件夹」快捷方式提示；
    WinFsp/rclone（WebDAV）整体收进底部 <details>「高级 / 非 WSL2 环境（WebDAV + rclone）」；
W3  frontend/index.html：styles.css／app.js／screen.js 三个静态引用带 ?v=0.27.0-52 缓存破除；
    frontend/app.js：applyPack 给 pack.extra_css 追加同一缓存破除参数；
W4  frontend/app.js：#mount-wsl-copy 一键复制接线（复用 copyText）。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0270_ux51 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux52.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _block(css: str, selector: str) -> str:
    """取某选择器规则体的第一段（到下一个 } 为止），供块内断言、不误伤媒体查询。"""
    return css.split(selector, 1)[1].split("}", 1)[0]


class TestUX52PackChatWiden(unittest.TestCase):
    """W1 两套皮肤对话框修宽。"""

    def setUp(self):
        self.packs = ("packs/sanguo/extra.css", "packs/shanhaijing/extra.css")
        self.css = {p: _read(p) for p in self.packs}

    def test_chat_stream_no_longer_capped(self):
        for p, css in self.css.items():
            self.assertNotIn("max-width", _block(css, "#chat-stream {"), p)
            self.assertNotIn("margin-left: auto", _block(css, "#chat-stream {"), p)

    def test_composer_no_longer_capped(self):
        for p, css in self.css.items():
            self.assertNotIn("max-width", _block(css, "#composer {"), p)
            self.assertNotIn("margin-left: auto", _block(css, "#composer {"), p)

    def test_widen_marked_in_comment(self):
        for p, css in self.css.items():
            self.assertIn("第 52 班修宽", css, p)   # 改动处留痕，量尺与后来人可循

    def test_user_bubble_shape_kept(self):
        for p, css in self.css.items():
            self.assertIn(".bubble-row.user { max-width: 70%; }", css, p)   # 我方气泡形状帽保留


class TestUX52MountDrawerWslFirst(unittest.TestCase):
    """W2 「映射到桌面」抽屉（第 53d 班口径改）：只留 WSL2 本地直连，rclone/WinFsp UI 整块删，
    后端 WebDAV 接口保留不动。"""

    def setUp(self):
        self.html = _read("frontend/index.html")
        self.app = _read("frontend/app.js")

    def test_wsl_path_and_copy_button(self):
        self.assertIn('id="mount-wsl-path"', self.html)
        self.assertIn("\\\\wsl.localhost\\tao\\share", self.html)
        self.assertIn('id="mount-wsl-copy"', self.html)
        self.assertIn("Tao工作文件夹", self.html)                          # 桌面快捷方式提示在册

    def test_rclone_ui_fully_gone(self):
        # 第 53d 班：抽屉里（整份 index.html）不再有 rclone/WinFsp 下载安装界面
        self.assertNotIn("rclone", self.html)
        self.assertNotIn("WinFsp", self.html)
        self.assertNotIn("安装包一键下载", self.html)
        self.assertNotIn("生成挂载脚本", self.html)
        block = self.html.split('id="mount-drawer"', 1)[1].split('</aside>', 1)[0]
        for eid in ("mount-installers", "mount-create", "mount-name", "mount-out",
                    "mount-bat-dl", "mount-url", "mount-url-copy", "mount-list", "mount-error"):
            self.assertNotIn('id="%s"' % eid, block, eid)
        self.assertNotIn("mount-adv", block)
        self.assertNotIn("mount-steps", block)

    def test_copy_wired_with_copytext(self):
        self.assertIn("mount-wsl-copy", self.app)
        self.assertIn("copyText($('mount-wsl-path').textContent || '', '已复制工作文件夹路径')", self.app)
        self.assertNotIn("loadInstallers", self.app)                       # 安装包列表拉取随 UI 删

class TestUX52CacheBusting(unittest.TestCase):
    """W3 静态资源缓存破除（升级后立刻生效，不再吃浏览器旧 JS/CSS）。"""

    def setUp(self):
        self.html = _read("frontend/index.html")
        self.app = _read("frontend/app.js")

    def test_index_html_three_assets_versioned(self):
        # 第 53a～53f 班递推：-52→-53→-53b→-53c→-53d→-53f（参数位不变，只是版本号推进）
        self.assertIn('href="/styles.css?v=0.29.3-ux20-r7-hit"', self.html)
        self.assertIn('src="/app.js?v=0.29.3-ux20-r5-seat"', self.html)   # ENG-3：app.js 升 eng3（旧 anchor1）
        self.assertNotIn('app.js?v=0.29.0-rename3', self.html)
        self.assertIn('src="/screen.js?v=0.29.3-ux4"', self.html)
        self.assertNotIn('?v=0.27.0-52"', self.html)
        self.assertNotIn('src="/app.js?"', self.html)                      # 不出现空参数写法

    def test_apply_pack_extra_css_versioned(self):
        self.assertIn("ex.href = pack.extra_css + '?v=0.29.3-uibase1';", self.app)   # 第 53f 班递推


if __name__ == "__main__":
    unittest.main()
