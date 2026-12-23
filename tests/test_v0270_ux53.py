#!/usr/bin/env python3
"""v0.27.0 第 53a 班单测（README 四十.35.1③ 口径改）：左栏树彻底两层化＋删组员条＋两模式统一 #ws-tabs。

V1  frontend/index.html：#stage-helpers-bar 整件删；#ws-tabs 在 #stage-views 之前（两个模式的 footman 唯一入口）；
    静态资源缓存参数递推到 ?v=0.27.0-53。
V2  frontend/styles.css：简洁模式不再隐藏 #ws-tabs；席位行／组员条样式整段删；
    窄屏只出当前队（.ui-ws-cur）的对话横条。
V3  frontend/app.js：两层树 wsTreeLead（队长或第一个可对话席位）＋卡行首「＋」直展该席近 5 对话
    （seatConvRowsHtml 的 slice(0, 5)＋「更多历史对话」复用）；railClick 的「＋」只开 ws 一层并给
    非伙伴席位取数；footman 网格卡「单席放大」带 viaFootmanGrid 豁免 A6；中间席位行整层删。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0152／test_v0270_ux51 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux53.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestUX53HelpersBarGone(unittest.TestCase):
    """V1/V2 组员条整件删＋两模式统一 #ws-tabs。"""

    def setUp(self):
        self.html = _read("frontend/index.html")
        self.app = _read("frontend/app.js")
        self.css = _read("frontend/styles.css")

    def test_helpers_bar_gone_everywhere(self):
        for src in (self.html, self.app, self.css):
            self.assertNotIn("stage-helpers-bar", src)
            self.assertNotIn("renderStageHelpersBar", src)
            self.assertNotIn("ui-hb-cap", src)

    def test_ws_tabs_above_stage_views(self):
        self.assertIn('id="ws-tabs"', self.html)
        self.assertLess(self.html.index('id="ws-tabs"'),
                        self.html.index('id="stage-views"'))

    def test_simple_mode_no_longer_hides_ws_tabs(self):
        # 第 53f 班：#ws-tabs button 有了底线补齐规则（44 高／12.5px／激活态配色），先把这条前缀的 button 级规则摘走再查，
        # 藏 Tab 栏的选择器（body[data-mode="simple"] #ws-tabs 裸缀或选择器组行）仍然不许出现
        _css = self.css.replace('body[data-mode="simple"] #ws-tabs button', '')
        self.assertNotIn('body[data-mode="simple"] #ws-tabs', _css)   # 简洁模式不再藏 Tab 栏
        self.assertIn("#footman-subbar", self.css)                        # 子导航条照旧

    def test_cache_bust_param_bumped(self):
        self.assertEqual(self.html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(self.html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做再升）
        self.assertEqual(self.html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(self.html.count("?v=0.29.3-ux4"), 1)   # screen.js 未动，仍在 ux4
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", self.app)

    def test_footman_entry_via_grid_focus(self):
        self.assertIn("viaFootmanGrid", self.app)                       # A6 兜底豁免标记
        self.assertIn("selectPane(pid, null, true)", self.app)          # 网格卡「单席放大」直达
        self.assertNotIn("fromHelpersBar", self.app)


class TestUX53TwoLayerTree(unittest.TestCase):
    """V3 左栏树彻底两层化。"""

    def setUp(self):
        self.app = _read("frontend/app.js")
        self.css = _read("frontend/styles.css")

    def test_lead_seat_picker(self):
        self.assertIn("function wsTreeLead", self.app)
        block = self.app.split("function wsTreeLead", 1)[1].split("\n  }", 1)[0]
        self.assertIn("role_type === 'captain'", block)      # 战队取队长
        self.assertIn("p.role_type !== 'footman'", block)    # 组员不进树
        self.assertIn("p.role_type !== 'shell'", block)      # 终端席不挂对话

    def test_ws_card_toggle_expands_lead_convs(self):
        self.assertIn('data-ui-tw="ws:', self.app)            # 卡行首「＋」＝唯一展开钮
        self.assertNotIn("data-ui-tw=\"seat:", self.app)      # 席位级展开钮不再有
        self.assertIn("seatConvRowsHtml(lead)", self.app)     # 展开区直接挂该席对话（slice 0,5＋更多入口复用）
        self.assertIn("ui-ws-cur", self.app)                  # 当前队标记（窄屏横条口径）

    def test_seat_rows_layer_gone(self):
        self.assertNotIn("function seatRowHtml", self.app)
        self.assertNotIn("ui-tree-seat", self.app)
        self.assertNotIn("ui-tree-helpers", self.app)
        self.assertNotIn(".ui-tree-seat", self.css)
        self.assertNotIn(".ui-tree-helpers", self.css)

    def test_toggle_loads_non_partner_lead(self):
        # T-UX-2 班：常驻坞（wsIsResident）展开的是席位清单，不取对话——取数只限非伙伴且非常驻坞
        self.assertIn("if (op) { var lp = wsTreeLead(kk); if (lp && seatKindOf(lp) !== 'partner' && !wsIsResident(kk)) loadSeatConvs(lp.pane_id); }", self.app)
        self.assertIn("if (lp && seatKindOf(lp) !== 'partner' && !wsIsResident(w.label) && treeOpenOf(S.tree.ws", self.app)   # 可见展开条自动取数

    def test_tree_state_map_two_layer(self):
        self.assertIn("S.tree = { ws: {} }", self.app)
        self.assertNotIn("S.tree.seat", self.app)
        self.assertNotIn("S.tree.helpers", self.app)

    def test_narrow_current_ws_strip_only(self):
        self.assertIn(".ui-tree-ws:not(.ui-ws-cur) .ui-tree-convs", self.css)
        self.assertNotIn('.ui-tree-seat:not([aria-current="true"])', self.css)


if __name__ == "__main__":
    unittest.main()
