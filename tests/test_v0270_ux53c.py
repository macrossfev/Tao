#!/usr/bin/env python3
"""v0.27.0 第 53c 班单测（README 四十.35.1② 口径收口）：主页面（/）零遮罩残留。

C1  frontend/index.html：#screen-overlay 遮罩块整段删；#screen-btn 还在（专业模式顶栏入口）；
    缓存参数 ?v=0.27.0-53c ×3。
C2  frontend/screen.js：/screen 独立页专属接线（接管/释放/适应/全屏四钮）用 if (overlay) 门住——
    主页面没有这些元素，裸挂会在模块加载时 TypeError；#screen-btn 在场时只做 window.open
    （'/screen'、'_blank'、'width=1280,height=760' 三段字面），closeBtn 绑定只活在 else 分支；
    openScreen／closeScreen／接管释放逻辑（postControl acquire/release、rfb.viewOnly 切换）不动。
C3  backend/main.py：SCREEN_PAGE_HTML 独立页自足（screen-toolbar/screen-stage/screen-canvas 全套在），
    不随主页面删遮罩受影响。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0152／test_v0270_ux51 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux53c.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestUX53CMainPageNoOverlay(unittest.TestCase):
    """C1/C2 主页面零遮罩残留＋screen.js 双形态加载。"""

    def setUp(self):
        self.html = _read("frontend/index.html")
        self.js = _read("frontend/screen.js")
        self.app = _read("frontend/app.js")

    def test_main_page_overlay_block_gone(self):
        # 遮罩块整段删（元素与内部 toolbar/hint/stage/canvas 都不在主页面）
        self.assertNotIn('<div id="screen-overlay"', self.html)
        self.assertNotIn('id="screen-toolbar"', self.html)
        self.assertNotIn('id="screen-stage"', self.html)
        self.assertNotIn('id="screen-canvas"', self.html)
        self.assertIn('id="screen-btn"', self.html)   # 入口按钮保留

    def test_screen_js_guards_standalone_wiring(self):
        # 四个独立页专属绑定被 if (overlay) 门住；主页面模块加载零空引用
        self.assertIn("if (overlay) {", self.js)
        for name in ("takeBtn", "releaseBtn", "fitBtn", "fullBtn"):
            self.assertIn(name + ".addEventListener", self.js)
        self.assertNotIn("closeBtn.addEventListener('click', closeScreen);", self.js)   # 旧的双挂点删
        # 主页面形态：#screen-btn 在场 → 只开新窗，不碰遮罩
        btn_start = self.js.index("const screenBtn")
        btn_end = self.js.index("} else {", btn_start)
        main_body = self.js[btn_start:btn_end]
        self.assertIn("window.open('/screen', '_blank', 'width=1280,height=760')", main_body)
        self.assertNotIn("openScreen()", main_body)
        # 独立页形态：无 #screen-btn → openScreen 自动连接
        self.assertIn("else {\n  openScreen();", self.js)
        # 接管/释放逻辑保留（只读观看↔接管操作）
        self.assertIn("postControl('acquire')", self.js)
        self.assertIn("postControl('release')", self.js)
        self.assertIn("rfb.viewOnly = false", self.js)

    def test_cache_bust_53c(self):
        self.assertEqual(self.html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(self.html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做再升）
        self.assertEqual(self.html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(self.html.count("?v=0.29.3-ux4"), 1)   # screen.js 未动，仍在 ux4
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", self.app)


class TestUX53CScreenPageIntact(unittest.TestCase):
    """C3 /screen 独立页（后端 SCREEN_PAGE_HTML）不受主页面删遮罩影响。"""

    def setUp(self):
        self.py = _read("backend/main.py")

    def test_screen_page_html_self_contained(self):
        block = self.py.split("SCREEN_PAGE_HTML = ", 1)[1]
        for eid in ("screen-overlay", "screen-toolbar", "screen-badge", "screen-viewers",
                    "screen-take-btn", "screen-release-btn", "screen-fit-btn", "screen-full-btn",
                    "screen-close-btn", "screen-hint", "screen-stage", "screen-canvas", "toast"):
            self.assertIn('id="%s"' % eid, block)
        self.assertIn('src="/screen.js"', block)


if __name__ == "__main__":
    unittest.main()
