#!/usr/bin/env python3
"""v0.26.0 单测·第 48c 班：两卡入口改开终端窗口＋工作提示条守底线（README 四十.31.4）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——只钉三件前端源码。

U1  钉 app.js／index.html／styles.css——openTermWindow 的入口（第 53b 班口径改：顶栏按钮改「查看屏幕」
    开 /screen，两卡入口 #ui-ask-tui、#ui-perm-go 照旧）的绑定都调 openTermWindow(；该函数体内有
    window.open(、'/terminal'、'?pane=' 三段字面；
    uiPermReturn／ui-return-simple／.ui-return-simple 在三件里零出现；四个旧文案
    （打开右侧 TUI 自己答／去专业模式处理／回到简洁模式／处理完点右下角）零出现；
    「打开终端窗口自己答」「打开终端去处理」各至少一处。
U2  钉 styles.css——.live-strip button 规则块（去空白后比对）含 font-size:12px、min-height:44px、
    display:inline-flex，不含 font-size:11px、color:var(--accent)；.live-strip 上下 padding 为 0。

跑法（容器内）：python3 tests/test_v0260_term_entries.py   （标准库 unittest，无需 fastapi）
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

OLD_COPY = ("打开右侧 TUI 自己答", "去专业模式处理", "回到简洁模式", "处理完点右下角")
NEW_COPY_MIN = ("打开终端窗口自己答", "打开终端去处理")


def css_block(css: str, header: str) -> str:
    """取某个规则块的正文（header 起到配对大括号止），比对前去空白（31.6 第 2 条：冒号后的空格会让字面钉变空钉）。"""
    i = css.index(header)
    j = css.index("{", i)
    depth = 0
    k = j
    while k < len(css):
        if css[k] == "{":
            depth += 1
        elif css[k] == "}":
            depth -= 1
            if depth == 0:
                break
        k += 1
    body = re.sub(r"\s+", " ", css[j + 1:k])   # 折行与缩进先折成单空格
    return re.sub(r"\s*([:;])\s*", r"\1", body)  # 冒号／分号旁的空白去掉（31.6 第 2 条的空钉坑）；数字与单位之间的空格保留


class TestSourcePins(unittest.TestCase):
    """U1＋U2：三件前端源码钉牢。"""

    def setUp(self):
        self.js = (FRONTEND / "app.js").read_text(encoding="utf-8")
        self.html = (FRONTEND / "index.html").read_text(encoding="utf-8")
        self.css = (FRONTEND / "styles.css").read_text(encoding="utf-8")

    # ---- U1 ----
    def test_1_open_term_window_body(self):
        # 抽出的函数体里有开窗三段字面（31.6 第 1 条：两段拼的地址，函数体里没有整串 /terminal?pane=）
        start = self.js.index("function openTermWindow()")
        end = self.js.index("function bindStatic()")
        body = self.js[start:end]
        self.assertIn("window.open(", body)
        self.assertIn("'/terminal'", body)
        self.assertIn("'?pane='", body)
        self.assertIn("width=980,height=680", body)
        self.assertIn("浏览器拦住了新窗口", body)

    def test_2_three_entries_call_it(self):
        # 第 53b 班口径改：顶栏按钮改「查看屏幕」（开 /screen 独立窗），openTermWindow 只剩两卡入口
        btn_start = self.js.index("$('term-window-btn').onclick")
        btn_end = self.js.index("};", btn_start)
        btn_body = self.js[btn_start:btn_end]
        self.assertNotIn("openTermWindow", btn_body)   # 顶栏按钮不再开终端窗
        self.assertIn("window.open('/screen', '_blank', 'width=1280,height=760')", btn_body)
        self.assertIn("浏览器拦下了新窗口", btn_body)
        self.assertNotIn("var url = '/terminal';\n      if (S.paneId) url += '?pane='", self.js,
                         "内联四行应已搬进 openTermWindow()，绑定处不再有")
        # 提问卡兜底按钮的共用绑定
        self.assertIn("var tui = $('ui-ask-tui');", self.js)
        tui_line = [ln for ln in self.js.splitlines() if "tui.onclick" in ln]
        self.assertEqual(len(tui_line), 1, "#ui-ask-tui 的绑定应恰一处")
        self.assertIn("openTermWindow(", tui_line[0])
        # 「等您处理」卡的绑定：onclick 块里只调 openTermWindow()
        go_start = self.js.index("card.querySelector('#ui-perm-go').onclick = function () {")
        go_end = self.js.index("};", go_start)
        go_body = self.js[go_start:go_end]
        self.assertIn("openTermWindow(", go_body)
        self.assertNotIn("S.ui.mode", go_body, "不再切专业模式")
        self.assertNotIn("uiSave()", go_body, "不再保存界面配置")
        self.assertNotIn("setView(", go_body, "不再切视图")

    def test_3_old_copy_and_marks_zero(self):
        for f, text in (("app.js", self.js), ("index.html", self.html), ("styles.css", self.css)):
            for old in OLD_COPY:
                self.assertNotIn(old, text, f"{f} 里旧文案「{old}」应零出现")
            for mark in ("uiPermReturn", "ui-return-simple"):
                self.assertNotIn(mark, text, f"{f} 里「{mark}」应零出现")

    def test_4_new_copy_present(self):
        for new in NEW_COPY_MIN:
            self.assertGreaterEqual(self.js.count(new), 1, f"新文案「{new}」至少一处")
        self.assertIn("在终端窗口里按提示处理；处理完这张卡会自己消失", self.js)  # 卡内提示与 toast 同句

    def test_5_perm_card_still_gated(self):
        # perm-hold 闸与出卡条件照旧（第 48c 班不动这两段；test_v0260_perm_hold.py 八条另钉）
        self.assertIn("permJustAnswered()", self.js)
        self.assertIn("agent_status === 'blocked' && !askInfo() && !hold", self.js)

    # ---- U2 ----
    def test_6_live_strip_button_floor(self):
        block = css_block(self.css, ".live-strip button {")
        for want in ("font-size:var(--t-fs-12)", "min-height:44px", "display:inline-flex", "color:var(--text)", "padding:0 12px"):   # UI-BASE-1：字号走令牌（旧字面 12px）
            self.assertIn(want, block, f".live-strip button 规则块应含 {want}")
        for ban in ("font-size:11px", "color:var(--accent)"):
            self.assertNotIn(ban, block, f".live-strip button 规则块不应再有 {ban}")

    def test_7_live_strip_padding_zero(self):
        block = css_block(self.css, ".live-strip {")
        self.assertIn("padding:0 12px", block, ".live-strip 上下 padding 应为 0、左右不动")
        self.assertNotIn("padding:5px", block)


if __name__ == "__main__":
    unittest.main()
