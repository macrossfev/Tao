#!/usr/bin/env python3
"""v0.24.1 单测：网页「跟随底部」规则统一——人在上面看时不被拉回底部（README 三十九.2；ZT 2026-12-07 试装反馈；工单第 40 班）.

全是静态检查（读源码文件、不跑浏览器）：行为实测由队长量尺 e2e_scroll.py／e2e_follow_paths.py 在产品镜像上做。
查的几件事：
① 判据统一：有 isPinned（离底 ≤ 8 像素），旧的 S.locked、smartScroll、「离底不到 80」「离底不到 60」判据都不在了；
② 对话视图 renderChat：不贴底只显示按钮就返回；进出历史回看传 force；选中文字不重画；
③ 终端视图 renderTerm：同一条规则；四个按钮点了强制重画（fetchPane(true)／renderTerm(true)）；
④ 人自己发话或下命令直接回到底部（backToLatest）；发消息（thinking）照旧直接贴底；
⑤ 对话栏「回到底部」按钮：index.html 里有、在对话栏容器里；样式对两个按钮都生效、新按钮靠右不拉伸；
⑥ 群聊流 renderFeed 也用 isPinned；
⑦ 版本号四处相等且为 0.27.0。

跑法（容器内或宿主）：python3 -I -B tests/test_v0241.py   （标准库 unittest）
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
INDEX_HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
STYLES_CSS = (ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
MAIN_PY = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")


def body(src, start, stop):
    """从 start 这一行起到 stop 这一行之前的一段源码（stop 是下一个定义的行首）。"""
    i = src.index(start)
    return src[i:src.index(stop, i)]


class TestPinnedRule(unittest.TestCase):
    """① 判据统一."""

    def test_is_pinned_exists_and_old_rules_gone(self):
        self.assertIn("function isPinned(el) {\n"
                      "    return el.scrollHeight - el.scrollTop - el.clientHeight <= 8;\n"
                      "  }", APP_JS)
        for old in ("S.locked", "smartScroll", "clientHeight < 80", "clientHeight < 60"):
            self.assertNotIn(old, APP_JS, old)


class TestChatGate(unittest.TestCase):
    """② 对话视图."""

    def setUp(self):
        self.f = body(APP_JS, "  function renderChat(force) {", "\n  function bindAskButtons() {")

    def test_not_pinned_only_shows_button(self):
        self.assertIn("if (!isPinned(stream)) { $('chat-scroll-bottom').hidden = false; return; }", self.f)

    def test_selection_guard_and_history_forced(self):
        self.assertIn("if (window.getSelection && String(window.getSelection().toString()) !== '') return;", self.f)
        self.assertIn("if (bl) bl.onclick = function () { S.historyMode = null; S.historyList = null; renderChat(true); };", self.f)
        self.assertIn("if (force) stream.scrollTop = stream.scrollHeight;", self.f)
        self.assertRegex(self.f.rstrip(), r"renderStageBar\(\);\n    stream\.scrollTop = stream\.scrollHeight;\n  \}$", "重画后要贴底")

    def test_history_entry_forced(self):
        self.assertRegex(APP_JS, r"setView\('chat'\);\n\s*renderChat\(true\);")


class TestTermGate(unittest.TestCase):
    """③ 终端视图."""

    def test_not_pinned_only_shows_button(self):
        f = body(APP_JS, "  function renderTerm(force) {", "\n  function renderTermBar() {")
        self.assertIn("if (!force && !isPinned(pre)) { $('scroll-bottom').hidden = false; return; }", f)
        self.assertIn("pre.scrollTop = pre.scrollHeight;", f)

    def test_four_buttons_force(self):
        f = body(APP_JS, "  function renderTermBar() {", "\n  var KEYMAP = {")
        for line in (
            "$('tb-visible').onclick = function () { S.termSource = 'visible'; fetchPane(true); };",
            "$('tb-recent').onclick = function () { S.termSource = 'recent'; fetchPane(true); };",
            "$('tb-blank').onclick = function () { S.collapseBlank = true; renderTerm(true); };",
            "$('tb-raw').onclick = function () { S.collapseBlank = false; renderTerm(true); };",
        ):
            self.assertIn(line, f)

    def test_force_reaches_render_term(self):
        self.assertIn("function fetchPane(forceTerm) {", APP_JS)
        self.assertIn(".then(function (p) { renderPaneContent(p, forceTerm); })", APP_JS)
        f = body(APP_JS, "  function renderPaneContent(payload, forceTerm) {", "\n  /* ---------------- 发送")
        self.assertIn("else if (S.view === 'split') { renderChat(); renderTerm(forceTerm); }", f)
        self.assertIn("else renderTerm(forceTerm);", f)


class TestUserActions(unittest.TestCase):
    """④ 人自己发话或下命令直接回到底部."""

    def test_back_to_latest(self):
        self.assertIn("function backToLatest() {\n"
                      "    renderChat(true);\n"
                      "    if (S.view === 'term' || S.view === 'split') renderTerm(true);\n"
                      "  }", APP_JS)
        self.assertEqual(APP_JS.count("backToLatest();"), 4, "确认／拒绝、/clear、重启、启动引擎四处")
        self.assertIn("backToLatest();", body(APP_JS, "  function sendKey(key) {", "\n  function sendInput() {"))
        # DEV-TAO-7（队长批的旧测试口径变更；理由＝本班硬要求：被拒时不许报成功）：重启／启动引擎
        # 改为读返回体——launched:false 时弹实话、不切回、不弹成功；盲切回＋成功提示只剩 /clear 一处
        self.assertEqual(APP_JS.count(".then(function () { backToLatest(); toast("), 1, "只剩 /clear 一处（重启／启动引擎 DEV-TAO-7 改读返回体）")
        for needle, guard in (("'/clear', {}", None), ("'/launch-tao', {}", "launched === false"), ("'/restart', {}", "launched === false")):
            i = APP_JS.index("encodeURIComponent(S.paneId) + " + needle)
            lines = APP_JS[i:].split("\n")
            if guard is None:
                self.assertIn(".then(function () { backToLatest(); toast(", lines[1], needle)
            else:
                self.assertIn(".then(function (r) {", lines[1], needle)   # DEV-TAO-7：post 下一行先读返回体
                self.assertIn(guard, lines[2], needle)                     # 守卫行认 launched === false

    def test_send_message_still_jumps_to_bottom(self):
        f = body(APP_JS, "  function thinking(on) {", "\n  function sendPrompt(")
        self.assertIn("stream.scrollTop = stream.scrollHeight;", f)

    def test_scroll_listeners_and_buttons(self):
        self.assertIn("$('scroll-bottom').onclick = function () {", APP_JS)
        self.assertIn("$('chat-scroll-bottom').onclick = function () {", APP_JS)
        self.assertIn("$('chat-stream').addEventListener('scroll', function () {", APP_JS)
        self.assertIn("onScrollFollow(pre, $('scroll-bottom'), function () { renderTerm(true); });", APP_JS)


class TestButtonAndCss(unittest.TestCase):
    """⑤ 对话栏「回到底部」按钮."""

    def test_button_in_chat_view(self):
        line = '<button id="chat-scroll-bottom" hidden title="回到底部">↓ 回到底部</button>'
        self.assertEqual(INDEX_HTML.count(line), 1)
        a, b, c = INDEX_HTML.index('id="chat-view"'), INDEX_HTML.index(line), INDEX_HTML.index('id="term-view"')
        self.assertTrue(a < b < c, "按钮要放在对话栏容器里（chat-view 与 term-view 之间）")

    def test_css_shared_and_right_aligned(self):
        self.assertIn("#scroll-bottom, #chat-scroll-bottom {", STYLES_CSS)
        self.assertIn("#chat-scroll-bottom { align-self: flex-end; margin: 0 24px 8px 0; }", STYLES_CSS)
        self.assertIsNone(re.search(r"^#scroll-bottom \{", STYLES_CSS, re.M), "旧的单选择器规则头不应再单独出现")


class TestFeed(unittest.TestCase):
    """⑥ 群聊流."""

    def test_feed_uses_is_pinned(self):
        f = body(APP_JS, "  function renderFeed() {", "\n  /* 群聊发话")
        self.assertIn("var nearBottom = isPinned(stream);", f)
        self.assertIn("if (nearBottom) stream.scrollTop = stream.scrollHeight;", f)


class TestVersions(unittest.TestCase):
    """⑦ 版本号四处相等且为 0.27.0（VERSION／main.py 两处／前端徽标）."""

    def test_four_places(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        places = {
            "VERSION": version,
            # RENAME-2a：接口自述版本走 APP_VERSION＝VERSION
            "FastAPI(version=…)": version if re.search(r'FastAPI\([^)]*version=APP_VERSION', MAIN_PY) else None,
            "health app_version": re.search(r'"app_version":\s*"([^"]+)"', MAIN_PY).group(1),
            "前端徽标": re.search(r"沙箱隔离 v([\d.]+)", INDEX_HTML).group(1),
        }
        self.assertEqual(set(places.values()), {"0.29.3"}, places)


if __name__ == "__main__":
    unittest.main(verbosity=2)
