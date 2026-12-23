#!/usr/bin/env python3
"""v0.26.0 单测·第 48a 班：独立终端窗口（README 四十.29.3）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——APP_DIR 指到临时目录，直接调路由函数与钉源码。

U1  GET /terminal 回 200、正文与 GET / 相同（同一份 index.html）。
U2  钉源码四处：index.html 顶栏新按钮在「设置」左边且文案对、窄栏四件在；
    app.js 有独立模式入口与 window.open(；styles.css 简洁模式藏的列表里没有 #mount-btn、
    专业模式藏的列表里有 #term-window-btn；backend/main.py 白名单里有 "/terminal"。

跑法（容器内）：python3 tests/test_v0260_term_window.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
FRONTEND = BACKEND.parent / "frontend"
sys.path.insert(0, str(BACKEND.parent))

from backend import main as studio_main  # noqa: E402


class TestTerminalRoute(unittest.TestCase):
    """U1：/terminal 与 / 回同一份页面（直接调路由函数，不发 HTTP）。"""

    def setUp(self):
        self._old = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()

    def test_1_terminal_same_page_as_index(self):
        r_term = studio_main.terminal_page()
        r_index = studio_main.index()
        self.assertEqual(r_term.status_code, 200)
        self.assertEqual(r_index.status_code, 200)
        self.assertEqual(Path(r_term.path).read_bytes(), Path(r_index.path).read_bytes(),
                         "/terminal 与 / 应回同一份 index.html")

    def test_2_terminal_in_auth_whitelist(self):
        self.assertIn("/terminal", studio_main.AUTH_WHITELIST)


class TestSourcePins(unittest.TestCase):
    """U2：钉源码四处（页面上看得见的结果都钉在源码上）。"""

    def setUp(self):
        self.html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        self.js = (FRONTEND / "app.js").read_text(encoding="utf-8")
        self.css = (FRONTEND / "styles.css").read_text(encoding="utf-8")
        self.py = (BACKEND / "main.py").read_text(encoding="utf-8")

    def test_1_top_bar_buttons(self):
        # 新按钮在「设置」左边（DOM 顺序）；全称在无障碍名，可见文字双 span（补充单 3：≤760px 收短）
        # 第 53b 班：该按钮文案改「查看屏幕」（点开 /screen 独立窗），id 留作选择器兼容
        self.assertIn('id="term-window-btn"', self.html)
        self.assertIn('>🖥 查看屏幕</span><span class="ui-short">🖥 屏幕</span></button>', self.html)
        self.assertLess(self.html.index('id="term-window-btn"'), self.html.index('id="ui-settings-btn"'),
                        "#term-window-btn 应排在 #ui-settings-btn 之前")
        self.assertIn('>📂 映射到桌面</span><span class="ui-short">📂 映射</span></button>', self.html)  # 旧：assertIn('>📂 映射到桌面</button>')
        self.assertNotIn('挂载到桌面</button>', self.html)
        self.assertIn('id="mount-btn" title="打开工作文件夹（WSL2 直连）"', self.html)  # 第 53d 班：title 去 rclone 提法
        self.assertIn('aria-label="📂 映射到桌面"', self.html)
        self.assertIn('aria-label="在新窗口查看沙箱桌面屏幕"', self.html)
        self.assertNotIn('查看终端</span>', self.html)   # 顶栏不再出现「查看终端」

    def test_7_css_narrow_header(self):
        # 补充单 3（队长 13:06）：≤760px 简洁模式顶栏收紧成一行——产品名只留图标、胶囊折两行
        self.assertIn('body[data-mode="simple"] > header .brand-text { display: none; }', self.css)
        self.assertIn('body[data-mode="simple"] > header #ui-ai-pill.ui-pill { white-space: normal;', self.css)

    def test_2_term_win_bar_four_items(self):
        self.assertIn('id="term-win-bar"', self.html)
        self.assertIn('<div id="term-win-bar" hidden>', self.html)  # 静态写好、默认藏
        for item in ("#term-win-name", "#term-win-status", "#term-win-home", "#term-win-switch"):
            self.assertIn(f'id="{item.lstrip("#")}"', self.html, f"窄栏四件缺 {item}")
        self.assertIn('id="term-win-home" href="/"', self.html)  # 回到主页是链接

    def test_3_app_js_entry_and_window_open(self):
        self.assertIn("location.pathname === '/terminal'", self.js)  # 独立模式入口
        self.assertIn("window.open(", self.js)
        self.assertIn("url += '?pane=' + encodeURIComponent(S.paneId)", self.js)  # 开窗地址带格号（S.paneId 为空就不带）
        self.assertIn("width=980,height=680", self.js)  # 窗口尺寸参数
        self.assertIn("浏览器拦住了新窗口", self.js)  # 被拦给提示

    def test_4_css_mode_lists(self):
        self.assertNotIn('body[data-mode="simple"] > header #mount-btn', self.css,
                         "#mount-btn 应已从简洁模式藏的列表里拿掉（简洁模式常显）")
        self.assertIn('body[data-mode="pro"] > header #term-window-btn', self.css,
                      "专业模式藏的列表里应有 #term-window-btn")

    def test_5_backend_whitelist(self):
        self.assertIn('"/terminal"', self.py)

    def test_6_app_js_push_and_switch_filter(self):
        # 补充单 1（队长 11:32）：独立模式连 /ws/live 推送、没连上才轮询；下拉不列 footman。
        # 只钉 app.js 独立模式那一段（从 termWinFillBar 到文件尾的入口分支）——别处（主页树过滤）也有同名写法，不算数
        start = self.js.index("function termWinFillBar")
        end = self.js.index("if (location.pathname === '/terminal') bootTermWindow();")
        seg = self.js[start:end]
        self.assertIn("'/ws/live'", seg)
        self.assertIn("'watch'", seg)          # 连上就发 watch
        self.assertIn("renderPaneContent(msg", seg)   # pane 消息直接走现行渲染
        self.assertIn("if (twWsOk) return;", seg)     # 定时取画面那处带「没连上才取」的判断
        self.assertIn("role_type !== 'footman'", seg)  # 「换一位伙伴」不列 footman 席


if __name__ == "__main__":
    unittest.main()
