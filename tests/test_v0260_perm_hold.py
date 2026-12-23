#!/usr/bin/env python3
"""热修 H2 单测：「刚答过提问」的闸（README 四十.22.3；答完提问后提醒卡闪现的修复）.

静态断言八条，钉住 frontend/app.js 里的闸原文（少一句就红）：
①兜底时限常量；②permJustAnswered 定义与找最后一条提问卡；③换键清零；④刚答开闸；
⑤到期返回；⑥renderPermCard 接闸两行；⑦出卡条件末尾的闸（旧句不许还在）；
⑧接闸与出卡条件都在 renderPermCard 函数体里、permJustAnswered 全文件只调用一次。

纪律（同 test_v0260_helper_partners 的 TestFrontendSource）：只读 frontend/app.js 源码，
不 import 后端、不发 HTTP、不碰数据目录。

跑法（容器内）：python3 tests/test_v0260_perm_hold.py   （标准库 unittest）
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))


def _js():
    return (BACKEND.parent / "frontend" / "app.js").read_text(encoding="utf-8")


class TestPermHold(unittest.TestCase):
    """热修 H2 的八条静态断言（README 四十.22.3；少一句就红）。"""

    def setUp(self):
        self.js = _js()

    def test_1_hold_ms_constant(self):
        self.assertIn("  var PERM_HOLD_MS = 5000;", self.js)   # ①

    def test_2_finder_function(self):
        self.assertIn("  function permJustAnswered() {", self.js)   # ②
        self.assertIn("      if (m && m.role === 'tool' && m.ask && m.ask.kind) { last = m.ask; break; }", self.js)

    def test_3_key_reset(self):
        self.assertIn("    if (permHold.key !== key) { permHold.key = key; permHold.open = false; permHold.until = 0; }", self.js)   # ③

    def test_4_open_on_just_answered(self):
        self.assertIn("    else if (permHold.open) { permHold.open = false; permHold.until = now + PERM_HOLD_MS; }", self.js)   # ④

    def test_5_expiry_return(self):
        self.assertIn("    return now < permHold.until;", self.js)   # ⑤

    def test_6_hook_in_render_perm_card(self):
        self.assertIn("    var hold = permJustAnswered();", self.js)   # ⑥
        self.assertIn("    if (hold && p && p.agent_status !== 'blocked') { permHold.until = 0; hold = false; }", self.js)

    def test_7_condition_ends_with_hold(self):
        self.assertIn("      !!p && p.agent_status === 'blocked' && !askInfo() && !hold;", self.js)   # ⑦
        # 旧的那句不许还在（⑦ 的后半）
        self.assertNotIn("p.agent_status === 'blocked' && !askInfo();", self.js)

    def test_8_scope_and_single_call(self):
        # ⑧ 接闸两行与出卡条件都在 renderPermCard 的函数体里（从定义到下一个 "\n  function " 之间）
        start = self.js.index("  function renderPermCard() {")
        rest = self.js[start:]
        body = rest[:rest.index("\n  function ")]
        self.assertIn("    var hold = permJustAnswered();", body)
        self.assertIn("    if (hold && p && p.agent_status !== 'blocked') { permHold.until = 0; hold = false; }", body)
        self.assertIn("      !!p && p.agent_status === 'blocked' && !askInfo() && !hold;", body)
        self.assertEqual(self.js.replace("  function permJustAnswered() {", "").count("permJustAnswered()"), 1,
                         "permJustAnswered 全文件只调用一次（定义行不算）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
