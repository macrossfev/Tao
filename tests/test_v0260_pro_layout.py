#!/usr/bin/env python3
"""v0.26.0 单测·第 49 班：专业模式顶栏两行三组＋席位条「⋯」收纳＋pro@390 溢出收紧（README 四十.32.2）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——只钉三件前端源码。

U1  钉 index.html／styles.css——顶栏分两行：.header-row-1 恰一个（brand/badge/view-switch/conn/
    ui-ai-pill/ui-tools-btn/ui-tools-menu/term-window-btn/ui-settings-btn 九件齐全）、.pro-toolbar 恰一个、
    .toolbar-group 恰三个（组名 AI 与密钥／文件与电脑／团队与工具，各组成员齐全）；
    全部专业控件 id 在 index.html 各恰一次；旧 .controls 壳零出现；styles.css 有 .header-row-1／
    .pro-toolbar／.toolbar-group-label 规则、简洁模式 display:contents 退场行。
U2  钉 index.html／app.js——#pro-more-menu 收纳 #launch-btn/#restart-btn/#close-btn（三钮在菜单块内、
    各恰一次）；app.js 三钮 onclick 绑定仍在、#pro-more-btn 有开合绑定、closeUiMenus 收 pro-more-menu；
    styles.css 简洁模式藏 #pro-more-btn/#pro-more-menu。

跑法（容器内）：python3 tests/test_v0260_pro_layout.py   （标准库 unittest，无需 fastapi）
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

ROW1_ITEMS = ["view-switch", "conn", "ui-ai-pill", "ui-tools-btn", "ui-tools-menu", "term-window-btn", "ui-settings-btn"]
GROUP_MEMBERS = {
    "AI 与密钥": ["llm-capsule", "llm-panel", "quota-capsule", "quota-panel", "feishu-btn", "vault-setup-btn"],
    "文件与电脑": ["mount-btn", "git-commit-btn", "git-log-btn", "screen-btn"],
    "团队与工具": ["wo-btn", "skills-btn", "palette-btn", "pack-select"],   # pack-label 以 class 计（test_u1_two_rows_and_groups）
}
ALL_IDS = (ROW1_ITEMS + [i for g in GROUP_MEMBERS.values() for i in g]
           + ["hist-btn", "clear-btn", "launch-btn", "restart-btn", "close-btn", "pro-more-btn", "pro-more-menu"])


def block(html: str, start_marker: str, end_marker: str) -> str:
    """取 start_marker 首现处到 end_marker 首现处（含）之间的文本；取不到就断言失败。"""
    i = html.index(start_marker)
    j = html.index(end_marker, i)
    return html[i:j + len(end_marker)]


class ProLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        cls.css = (FRONTEND / "styles.css").read_text(encoding="utf-8")
        cls.js = (FRONTEND / "app.js").read_text(encoding="utf-8")
        cls.row1 = block(cls.html, '<div class="header-row-1">', "</header>")
        cls.toolbar = block(cls.html, '<div class="pro-toolbar">', "</header>")

    def test_u1_two_rows_and_groups(self):
        # 行一、行二各恰一个；组恰三个；旧 .controls 壳零出现
        self.assertEqual(self.html.count('class="header-row-1"'), 1, "行一 .header-row-1 应恰一个")
        self.assertEqual(self.html.count('class="pro-toolbar"'), 1, "行二 .pro-toolbar 应恰一个")
        self.assertEqual(self.html.count('class="toolbar-group"'), 3, "组 .toolbar-group 应恰三个")
        self.assertNotIn(".controls", self.html, "旧 .controls 壳应已从 index.html 移除")
        self.assertNotIn(".controls {", self.css, "旧 .controls 规则应已从 styles.css 移除")
        # 行一九件（brand/badge 以 class 计，其余以 id 计）
        self.assertIn('class="brand"', self.row1, "行一应有品牌区")
        self.assertIn('class="badge"', self.row1, "行一应有版本徽章")
        for i in ROW1_ITEMS:
            self.assertIn('id="%s"' % i, self.row1, "行一应含 #%s" % i)
        # 行二三组：组名与成员
        for label, members in GROUP_MEMBERS.items():
            self.assertIn(">%s</span>" % label, self.toolbar, "行二应有组名「%s」" % label)
        for members in GROUP_MEMBERS.values():
            for i in members:
                if i == "pack-label":
                    self.assertIn('class="pack-label"', self.toolbar)
                else:
                    self.assertIn('id="%s"' % i, self.toolbar, "行二应含 #%s" % i)
        # 组间分隔线与组名样式在 styles.css
        self.assertIn(".header-row-1 {", self.css)
        self.assertIn(".pro-toolbar {", self.css)
        self.assertIn(".toolbar-group-label", self.css)
        self.assertIn(".toolbar-group + .toolbar-group { border-left", self.css)
        # 简洁模式退场：display:contents＋组名隐藏
        self.assertIn('body[data-mode="simple"] .pro-toolbar,\nbody[data-mode="simple"] .toolbar-group { display: contents; }', self.css)
        self.assertIn('body[data-mode="simple"] .toolbar-group-label { display: none !important; }', self.css)

    def test_u1_all_ids_once(self):
        for i in ALL_IDS:
            pat = 'id="%s"' % i
            self.assertEqual(self.html.count(pat), 1, "#%s 应在 index.html 恰出现一次（现 %d）" % (i, self.html.count(pat)))

    def test_u2_pro_more_menu(self):
        menu = block(self.html, 'id="pro-more-menu"', "</div>")
        self.assertIn('id="launch-btn"', menu, "#launch-btn 应在 #pro-more-menu 块内")
        self.assertIn('id="restart-btn"', menu, "#restart-btn 应在 #pro-more-menu 块内")
        self.assertIn('id="close-btn"', menu, "#close-btn 应在 #pro-more-menu 块内")
        self.assertNotIn('id="hist-btn"', menu, "#hist-btn 应仍常显在 .stage-actions、不进菜单")
        self.assertNotIn('id="clear-btn"', menu, "#clear-btn 应仍常显在 .stage-actions、不进菜单")
        # 三钮 onclick 绑定不变；开合与共收在 app.js
        for i in ("launch-btn", "restart-btn", "close-btn"):
            self.assertIn("$('%s').onclick" % i, self.js)
        self.assertIn("$('pro-more-btn').onclick", self.js)
        self.assertIn("$('pro-more-menu').hidden = true", self.js)
        # 简洁模式藏这两件
        self.assertIn('body[data-mode="simple"] #pro-more-btn,', self.css)
        self.assertIn('body[data-mode="simple"] #pro-more-menu { display: none !important; }', self.css)


if __name__ == "__main__":
    unittest.main()
