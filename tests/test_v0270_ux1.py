#!/usr/bin/env python3
"""v0.27.0 T-UX-1 班单测（J 真机反馈第 1 件）：简洁模式左栏点队卡切席位后 #ws-tabs 跟随当前席位（与专业模式一致）。

V1  frontend/app.js：railClick 卡体分支的「只展开不选席」收窄回窄屏——不再有 `uiSimple() || window.innerWidth <= 760`
    （原条件把窄屏规则扩大到简洁模式所有宽度，宽屏点卡只展开、席位不切、#ws-tabs 锁死在原队）；
    窄屏分支保留（两个模式窄屏行为不变）；宽屏分支（队长/第一位 selectPane）保留。
V2  frontend/index.html：缓存参数递推 ?v=0.27.0-ux4 ×3；app.js 的 pack.extra_css 链接参数同版。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0270_ux53 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux1.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _card_branch(src: str) -> str:
    """railClick 里 .team-card 分支的源码段（从 'var card = t.closest' 到分支收口）。"""
    i = src.index("var card = t.closest('.team-card');")
    j = src.index("var act = t.closest('[data-ui-act]');", i)
    return src[i:j]


class TestUX1CacheVersion(unittest.TestCase):
    def test_index_cache_params_ux1(self):
        html = _read("frontend/index.html")
        self.assertEqual(html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做再升；旧 devtao7）
        self.assertEqual(html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(html.count("?v=0.29.3-ux4"), 1)   # screen.js 本班未动，仍在 ux4
        app = _read("frontend/app.js")
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", app)   # UI-BASE-1：extra.css 链接参数随版（旧 '0.28.0-ux4'）


class TestUX1CardClickFollowsSeat(unittest.TestCase):
    """V1：宽屏简洁模式点队卡＝选席（与专业模式一致）；窄屏只展开的旧口径保留。"""

    def setUp(self):
        self.app = _read("frontend/app.js")
        self.branch = _card_branch(self.app)

    def test_simple_no_longer_lumped_into_narrow(self):
        self.assertNotIn("uiSimple() || window.innerWidth", self.branch)
        self.assertNotIn("uiSimple()||window.innerWidth", self.branch)

    def test_narrow_toggle_branch_kept(self):
        # 窄屏（两模式）点卡体只切换展开、当前席位不变（26.4 原口径只归窄屏）
        self.assertIn("window.innerWidth <= 760", self.branch)
        self.assertIn("return renderRail();", self.branch)

    def test_wide_select_branch_kept(self):
        # 宽屏（两模式一致）：队长优先、没有队长选第一位，走 selectPane（#ws-tabs 在 selectPane 里统一重画）
        self.assertIn("data-hascap", self.branch)
        self.assertIn("return selectPane(cap.pane_id);", self.branch)
        self.assertIn("return selectPane(only.pane_id);", self.branch)


if __name__ == "__main__":
    unittest.main()
