#!/usr/bin/env python3
"""v0.27.0 第 51 班单测（README 四十.35）：放宽对话框＋「看屏幕」独立新窗与 1920x1080＋
左栏树只展近 5 对话（U5/U6 组员条部分第 53a 班口径改：组员条整件删、左栏树两层化）。

U1  styles.css：左栏 280→230（专业）/240→220（简洁）、.bubble-row 85→92%、
    #prompt-input 撑满整行（order:-1＋flex:1 1 100%）＋min-height 56px、
    .input-row 允许换行、#stage-helpers-bar／.ui-hb-cap／.ui-conv-more 样式在册；
U2  scripts/entrypoint.sh：Xvnc 默认 -geometry 1920x1080（STUDIO_DESKTOP_GEOMETRY 仍可覆盖）；
U3  backend/main.py：/screen 独立页路由（HTMLResponse）＋门禁白名单＋页面带 screen.js 全套元素；
U4  frontend/screen.js：#screen-btn 改 window.open('/screen','_blank','width=1280,height=760')，
    被拦给中文提示；无按钮环境（/screen 独立页）自动连接；
U5  frontend/index.html：#stage-views 直接跟在 #stage-bar 后（第 53a 班：组员条 #stage-helpers-bar 删）；
U6  frontend/app.js：席位对话 .slice(0, 5)＋「更多历史对话」入口 data-ui-more；.ui-tree-helpers 不在 app.js；
    第 53a 班：wsTreeLead 两层树（卡行首「＋」直展队长/单席近 5 对话）、席位行整层删、
    组员入口＝#ws-tabs 🛠️ footman 网格卡「单席放大」（viaFootmanGrid 豁免）。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0152／test_v0270_wsl_pack 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux51.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestUX51WidenComposer(unittest.TestCase):
    """U1 放宽对话框与输入区（styles.css）。"""

    def setUp(self):
        self.css = _read("frontend/styles.css")

    def test_rail_widths_narrowed(self):
        self.assertIn("grid-template-columns: 230px 1fr", self.css)      # 专业模式 280→230
        self.assertNotIn("grid-template-columns: 280px 1fr", self.css)
        self.assertIn('body[data-mode="simple"] main { grid-template-columns: 220px 1fr; }', self.css)
        self.assertNotIn("grid-template-columns: 240px 1fr", self.css)

    def test_bubble_row_widened(self):
        self.assertIn("max-width: 92%", self.css)
        self.assertNotIn("max-width: 85%", self.css)

    def test_prompt_input_full_row_and_tall(self):
        self.assertIn("order: -1; flex: 1 1 100%; min-width: 0;", self.css)   # 1048 那个块（composer 输入区）
        self.assertIn("min-height: 56px", self.css)
        self.assertIn('body[data-mode="simple"] #prompt-input { min-height: 56px', self.css)
        block = self.css.split("order: -1", 1)[1].split("}", 1)[0]           # 圈定 #prompt-input 本块，不误伤 #feed-input
        self.assertNotIn("min-height: 36px", block)

    def test_input_row_wraps(self):
        self.assertRegex(self.css, r"\.input-row \{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; \}")


class TestUX51ScreenWindow(unittest.TestCase):
    """U2/U3/U4 「看屏幕」独立新窗与 1920x1080。"""

    def setUp(self):
        self.entry = _read("scripts/entrypoint.sh")
        self.main = _read("backend/main.py")
        self.screen = _read("frontend/screen.js")
        self.html = _read("frontend/index.html")

    def test_xvnc_default_1920x1080(self):
        self.assertIn('STUDIO_DESKTOP_GEOMETRY:-1920x1080', self.entry)
        self.assertNotIn('STUDIO_DESKTOP_GEOMETRY:-1280x800', self.entry)
        self.assertIn('STUDIO_DESKTOP_GEOMETRY', self.entry)   # env 覆盖口仍在

    def test_backend_screen_route(self):
        self.assertIn('@app.get("/screen"', self.main)
        self.assertIn("def screen_page", self.main)
        self.assertIn("HTMLResponse", self.main)
        self.assertIn('"/screen"', self.main)   # 门禁白名单放行

    def test_screen_page_has_all_screen_js_elements(self):
        block = self.main.split("SCREEN_PAGE_HTML = ", 1)[1]
        for eid in ("screen-overlay", "screen-toolbar", "screen-badge", "screen-viewers",
                    "screen-take-btn", "screen-release-btn", "screen-fit-btn", "screen-full-btn",
                    "screen-close-btn", "screen-hint", "screen-stage", "screen-canvas", "toast"):
            self.assertIn('id="%s"' % eid, block)
        self.assertIn('src="/screen.js"', block)

    def test_screen_btn_opens_new_window(self):
        self.assertIn("window.open('/screen', '_blank', 'width=1280,height=760')", self.screen)
        self.assertIn("拦下了新窗口", self.screen)            # 被拦给中文提示
        self.assertIn("screenToast", self.screen)
        # 独立页（无 #screen-btn）自动连接；主界面按钮不再本页开遮罩
        self.assertIn("else {\n  openScreen();", self.screen)

    def test_main_app_keeps_screen_btn(self):
        self.assertIn('id="screen-btn"', self.html)


class TestUX51TreeAndHelpersBar(unittest.TestCase):
    """U5/U6（第 53a 班口径改）：组员条整件删；左栏树两层化只展队长（或单席）近 5 条。"""

    def setUp(self):
        self.html = _read("frontend/index.html")
        self.app = _read("frontend/app.js")
        self.css = _read("frontend/styles.css")

    def test_helpers_bar_fully_removed(self):
        # 组员条三件套全删（第 53a 班：footman 只从 #ws-tabs 的 🛠️ footman 网格进入）
        self.assertNotIn('stage-helpers-bar', self.html)
        self.assertNotIn('stage-helpers-bar', self.app)
        self.assertNotIn('stage-helpers-bar', self.css)
        self.assertNotIn("renderStageHelpersBar", self.app)
        self.assertNotIn("data-ui-hb", self.app)
        self.assertNotIn("ui-hb-cap", self.css)

    def test_helpers_bar_container_gone_from_dom(self):
        # index.html 里组员条元素没了，#stage-views 直接跟在 stage-bar 后
        self.assertNotIn('id="stage-helpers-bar"', self.html)
        self.assertIn('<div id="stage-views">', self.html)

    def test_tree_two_layers_no_seat_rows(self):
        # 中间席位行整层删：seatRowHtml／.ui-tree-seat／.ui-partner 行都不再由 app.js 产出
        self.assertNotIn("function seatRowHtml", self.app)
        self.assertNotIn("ui-tree-seat", self.app)
        self.assertNotIn("ui-tree-helpers", self.app)
        self.assertIn("function wsTreeLead", self.app)              # 队长（或单席）＝树的对话席位
        self.assertIn("data-ui-tw=\"ws:", self.app)                 # 卡片行首「＋」直接展该队近 5 对话
        self.assertIn("ui-ws-cur", self.app)                        # 窄屏只出当前队的对话横条

    def test_helpers_entry_only_via_ws_tabs(self):
        # 简洁模式点 footman 的正式入口＝footman 网格卡上的「单席放大」（A6 兜底豁免它）
        self.assertIn("viaFootmanGrid", self.app)
        self.assertIn("selectPane(pid, null, true)", self.app)
        self.assertNotIn("fromHelpersBar", self.app)

    def test_tree_no_longer_renders_helpers(self):
        self.assertNotIn("data-ui-helpers", self.app)                   # .ui-tree-helpers 整块删（渲染属性）
        self.assertNotIn("ui-tree-ht", self.app)                        # 「帮手 · N 位」标签不再出
        self.assertNotIn("kind === 'helpers'", self.app)                # railClick 死分支删

    def test_seat_convs_capped_at_five_with_more_entry(self):
        self.assertIn("rows.slice(0, 5)", self.app)
        self.assertIn("更多历史对话（共 ", self.app)
        self.assertIn("data-ui-more=", self.app)
        self.assertIn("t.closest('[data-ui-more]')", self.app)          # 点击展开全量
        self.assertIn("ui-conv-more", self.css)

    def test_tree_no_longer_renders_helpers(self):
        self.assertNotIn("data-ui-helpers", self.app)                   # .ui-tree-helpers 整块删（渲染属性）
        self.assertNotIn("ui-tree-ht", self.app)                        # 「帮手 · N 位」标签不再出
        self.assertNotIn("kind === 'helpers'", self.app)                # railClick 死分支删

    def test_seat_convs_capped_at_five_with_more_entry(self):
        self.assertIn("rows.slice(0, 5)", self.app)
        self.assertIn("更多历史对话（共 ", self.app)
        self.assertIn("data-ui-more=", self.app)
        self.assertIn("t.closest('[data-ui-more]')", self.app)          # 点击展开全量
        self.assertIn("ui-conv-more", self.css)


if __name__ == "__main__":
    unittest.main()
