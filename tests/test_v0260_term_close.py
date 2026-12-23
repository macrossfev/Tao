#!/usr/bin/env python3
"""v0.26.0 第 48b 班单测：分屏终端栏「✕ 关闭」＋终端没内容时写一句原因（README 四十.30.4）.

全是静态检查（读源码文件、不跑浏览器）：行为实测由队长量尺 e2e_ui_term_close.py 在产品测试实例上做。
V1 renderTermBar 里有 #tb-close「✕ 关闭」、onclick 是 setView('chat')、原四条 onclick 原文仍在；
   styles.css 钉最右定位＋简洁模式 44 高＋独立终端窗口里这颗钮不出。
V2 终端区没内容时的四句原因文案各与它的触发条件成对出现在 termEmpty 源码里（顺序不乱）。
V3 关席那一处置空 S.paneId 的同一处理里清了 S.current 并重画，不留旧内容。

跑法（容器内或宿主）：python3 -I -B tests/test_v0260_term_close.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
STYLES_CSS = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")


def body(src, start, stop):
    """从 start 这一行起到 stop 这一行之前的一段源码（stop 是下一个定义的行首）。"""
    i = src.index(start)
    return src[i:src.index(stop, i)]


class TestTermCloseButton(unittest.TestCase):
    """V1 「✕ 关闭」按钮与独立终端窗口的隐藏."""

    def test_close_button_in_render_term_bar(self):
        f = body(APP_JS, "  function renderTermBar() {", "\n  var KEYMAP = {")
        self.assertIn('\'<button id="tb-close">✕ 关闭</button>\' +', f)
        self.assertIn("$('tb-close').onclick = function () { setView('chat'); };", f)
        # 原四条 onclick 原文仍在（test_v0241 同款要求）
        for line in (
            "$('tb-visible').onclick = function () { S.termSource = 'visible'; fetchPane(true); };",
            "$('tb-recent').onclick = function () { S.termSource = 'recent'; fetchPane(true); };",
            "$('tb-blank').onclick = function () { S.collapseBlank = true; renderTerm(true); };",
            "$('tb-raw').onclick = function () { S.collapseBlank = false; renderTerm(true); };",
        ):
            self.assertIn(line, f)

    def test_styles_close_rules(self):
        self.assertIn("#tb-close { margin-left: auto; }", STYLES_CSS)
        self.assertIn('body[data-mode="simple"] #tb-close { min-height: 44px; }', STYLES_CSS)
        # 独立终端窗口里这颗钮不出（原文一字不差）
        self.assertIn("body[data-term-win] #tb-close { display: none !important; }", STYLES_CSS)


class TestTermEmptyReasons(unittest.TestCase):
    """V2 没内容时的四句原因，各与触发条件成对（termEmpty 内顺序不乱）."""

    def test_four_reasons_paired(self):
        f = body(APP_JS, "  function termEmpty(pre) {", "\n  function renderTermBar() {")
        self.assertIn("class=\"term-empty\"", f)
        pairs = [
            ("if (!S.paneId) {", "还没选伙伴——在左栏选一位，再看终端"),
            ("S.termErr || (!S.current && Date.now() - (S.termSelectAt || 0) > 8000)",
             "终端内容没取到——点这里重试"),
            ("} else if (!S.current) {", "正在取终端内容…"),
            ("} else {", "终端里还没有内容 · "),
        ]
        last = -1
        for cond, text in pairs:
            i = f.index(cond)
            j = f.index(text)
            self.assertLess(i, j, "文案要在触发条件之后：" + cond)
            self.assertGreater(j, last, "四句原因的顺序不能乱：" + text)
            last = j
        # 重试钮点了重新取数
        self.assertIn("id=\"term-empty-retry\"", f)
        self.assertIn("S.termErr = false; S.termAutoRetried = false; fetchPane(true);", f)

    def test_render_term_empty_path_draws_bar(self):
        # 终端区没内容时这个钮也要在：renderTerm 先画栏再写原因（不再 S.current 为空直接返回）
        f = body(APP_JS, "  function renderTerm(force) {", "\n  function termEmpty(pre) {")
        self.assertIn("if (!S.current) { $('scroll-bottom').hidden = true; termEmpty(pre); renderTermBar(); return; }", f)
        # 取到了、去掉空白后没有内容（含全是空行）→ 也写原因
        self.assertIn("window.TAO_ANSI.strip(raw).replace(/\\r/g, '').trim() === ''", f)
        # test_v0241 钉的两行原文仍各自在切片里
        self.assertIn("if (!force && !isPinned(pre)) { $('scroll-bottom').hidden = false; return; }", f)
        self.assertIn("pre.scrollTop = pre.scrollHeight;", f)

    def test_error_marker_and_retry_arm(self):
        # fetchPane 静默改记出错标记再重画；取到了就清掉
        self.assertIn(".catch(function () { S.termErr = true; renderTerm(true); });", APP_JS)
        self.assertIn("S.termErr = false;   // 第 48b 班：取到了就清掉出错标记", APP_JS)
        # 超过 8 秒没收到这一格的新内容 → 自动走一次 HTTP 取数（只补一次，不循环）
        f = body(APP_JS, "  function armTermRetry() {", "\n  function fetchPane(forceTerm) {")
        self.assertIn("}, 8000);", f)
        self.assertIn("!S.termAutoRetried", f)
        self.assertIn("S.termAutoRetried = true;", f)


class TestCloseSeatClearsCurrent(unittest.TestCase):
    """V3 关席那一处置空 S.paneId 的同一处理里清了 S.current 并重画."""

    def test_close_seat_same_handler_clears_current(self):
        line = (".then(function () { toast('席位已关闭'); S.paneId = null; S.current = null; "
                "renderTerm(true); api('/api/snapshot').then(setSnapshot); })")
        self.assertIn(line, APP_JS)
        # 确认这一行就在 close-btn 的处理里
        f = body(APP_JS, "    $('close-btn').onclick = function () {", "\n    $('model-select')")
        self.assertIn(line, f)


class TestSelectPaneRedraw(unittest.TestCase):
    """V4 补充单 1：selectPane 停在终端/分屏时换选格，终端区立刻重画（不再清空后没人管）."""

    def test_select_pane_redraws_in_term_views(self):
        f = body(APP_JS, "  function selectPane(pid, tabOverride) {", "\n  /* v0.3.1/v0.4 进入网格总览")
        self.assertIn("if (S.view === 'term' || S.view === 'split') renderTerm(true); else $('term-screen').innerHTML = '';", f)


if __name__ == "__main__":
    unittest.main()
