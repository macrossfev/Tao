#!/usr/bin/env python3
"""v0.27.0 T-UX-2 班单测（J 真机反馈第 2 件）：常驻坞卡「＋」的二级菜单＝具体常驻席位（点谁切到谁），不出历史对话。

V1  frontend/app.js：wsTreeHtml 常驻坞（wsTypeOf==='resident'）特例分支——展开区渲染 residentAgentHtml 席位行
    （data-respid，不带 ui-tree-convs／对话行）；业务战队/单席照旧 seatConvRowsHtml 近 5 对话。
    railClick：[data-respid] 点了直接 selectPane；「＋」取数与可见展开条自动取数都跳过常驻坞（wsIsResident）。
V2  frontend/styles.css：.ui-res-agent 行样式（宽屏列、窄屏当前坞横条同口径）。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0270_ux53 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux2.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _ws_tree_block(src: str) -> str:
    """wsTreeHtml 函数整段（到下一个 function 行为止）。"""
    i = src.index("function wsTreeHtml(w)")
    j = src.index("\n  function ", i + 10)
    return src[i:j]


class TestUX2ResidentAgentsMenu(unittest.TestCase):
    """V1：常驻坞「＋」二级菜单＝常驻席位清单、0 条历史对话；业务战队照旧。"""

    def setUp(self):
        self.app = _read("frontend/app.js")
        self.tree = _ws_tree_block(self.app)

    def test_resident_branch_renders_seat_rows(self):
        self.assertIn("wsTypeOf(w) === 'resident'", self.tree)
        self.assertIn("seats.map(residentAgentHtml)", self.tree)
        self.assertIn("ui-res-agents", self.tree)

    def test_resident_branch_has_no_conversations(self):
        # 特例分支整段 return 里不带 seatConvRowsHtml／ui-tree-convs（历史对话只在非常驻坞的后续代码里）
        ret = self.tree[self.tree.index("if (isRes) {"):self.tree.index("var rows = lead ? seatConvRowsHtml(lead)")]
        self.assertNotIn("seatConvRowsHtml", ret)
        self.assertNotIn("ui-tree-convs", ret)

    def test_core_teams_keep_conversation_rows(self):
        # 业务战队/单席照旧：seatConvRowsHtml（近 5 对话）仍在非特例路径
        self.assertIn("var rows = lead ? seatConvRowsHtml(lead) : '';", self.tree)
        self.assertIn("ui-tree-convs", self.tree)

    def test_resident_agent_row_click_switches(self):
        self.assertIn("function residentAgentHtml", self.app)
        self.assertIn('data-respid="', self.app)
        self.assertIn("if (res) return selectPane(res.getAttribute('data-respid'));", self.app)

    def test_conversation_fetch_skips_resident(self):
        # 「＋」展开取数与可见展开条自动取数都跳过常驻坞
        self.assertIn("function wsIsResident", self.app)
        self.assertEqual(self.app.count("!wsIsResident("), 2)


class TestUX2Styles(unittest.TestCase):
    def test_resident_agent_styles_present(self):
        css = _read("frontend/styles.css")
        self.assertIn(".ui-res-agent", css)
        self.assertIn(".ui-res-agent.active", css)
        self.assertIn(".ui-tree-ws:not(.ui-ws-cur) .ui-res-agents", css)   # 窄屏只出当前坞的席位横条


class TestUX2CacheVersion(unittest.TestCase):
    def test_index_cache_params_ux2(self):
        html = _read("frontend/index.html")
        self.assertEqual(html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做改 app.js 渲染点，再升缓存参数；旧 devtao7）
        self.assertEqual(html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(html.count("?v=0.29.3-ux4"), 1)   # screen.js 本班未动，仍在 ux4
        app = _read("frontend/app.js")
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", app)


if __name__ == "__main__":
    unittest.main()
