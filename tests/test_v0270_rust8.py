#!/usr/bin/env python3
"""v0.27.0 单测：T-RUST-8 四件能力接线钉（2026-12-13）.

① herdr 通道投递优先＋文件队列回退（msg.rs）；
② 派单登记簿 dispatch register/list/validate/requeue/close（dispatch.rs，
   默认 /app/data/tao-dispatch.json），captain／footman 两技能引用；
③ Wiki 三工具默认目录钉死 /share/llmwiki＋wiki-triage 分拣技能；
④ 断点存取 /save、/load（save.rs，默认 /app/data/tao-saves）。

跑法（容器内或宿主）：python3 -I -B tests/test_v0270_rust8.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MSG_RS = (ROOT / "tao-agent" / "src" / "msg.rs").read_text(encoding="utf-8")
DISPATCH_RS = (ROOT / "tao-agent" / "src" / "dispatch.rs").read_text(encoding="utf-8")
SAVE_RS = (ROOT / "tao-agent" / "src" / "save.rs").read_text(encoding="utf-8")
WIKI_RS = (ROOT / "tao-agent" / "src" / "wiki.rs").read_text(encoding="utf-8")
MAIN_RS = (ROOT / "tao-agent" / "src" / "main.rs").read_text(encoding="utf-8")
CLI_RS = (ROOT / "tao-agent" / "src" / "cli.rs").read_text(encoding="utf-8")
SKILL_CAPTAIN = (ROOT / "tao-skills" / "captain" / "SKILL.md").read_text(encoding="utf-8")
SKILL_FOOTMAN = (ROOT / "tao-skills" / "footman" / "SKILL.md").read_text(encoding="utf-8")
# DEV-TAO-4（五）：wiki-triage 是 wiki 专属技能，移入人格容器 persona/wiki/ 下
SKILL_TRIAGE = ROOT / "tao-skills" / "persona" / "wiki" / "wiki-triage" / "SKILL.md"


class HerdrChannelPins(unittest.TestCase):
    """① msg 发送端：herdr 通道优先、文件队列仅回退。"""

    def test_deliver_via_herdr_exists_and_two_level(self):
        self.assertIn("pub fn deliver_via_herdr_bin", MSG_RS)
        self.assertIn('"agent", "prompt"', MSG_RS.replace("'agent', 'prompt'", '"agent", "prompt"'))
        self.assertIn('"pane", "send-text"', MSG_RS)
        self.assertIn('"pane", "send-keys"', MSG_RS)
        # 通道顺序：agent prompt 失败才走 pane send-text + send-keys enter
        self.assertLess(MSG_RS.index('"agent", "prompt"'), MSG_RS.index('"pane", "send-text"'))

    def test_fallback_wording_in_send_path(self):
        self.assertIn("deliver_via_herdr(&to, &wrapped)", MSG_RS)
        self.assertIn("回退本地文件队列", MSG_RS)
        # socket 解析：env 优先＋沙箱标准路径
        self.assertIn("HERDR_SOCKET_PATH", MSG_RS)
        self.assertIn("/tmp/herdr-sandbox-home/herdr.sock", MSG_RS)
        # 席位→pane 匹配：label 精确 → 忽略大小写 → cwd 尾段
        self.assertIn("pub fn pick_pane_id", MSG_RS)
        self.assertIn("eq_ignore_ascii_case", MSG_RS)

    def test_usage_mentions_herdr_first(self):
        self.assertIn("herdr 通道优先", CLI_RS)
        self.assertIn("回退本地文件队列", CLI_RS)


class DispatchRegistryPins(unittest.TestCase):
    """② 派单登记簿：默认文件、五子命令、技能引用。"""

    def test_default_file_and_states(self):
        self.assertIn('"/app/data/tao-dispatch.json"', DISPATCH_RS)
        for state in ('"start"', '"receipt"', '"timeout"'):
            self.assertIn(state, DISPATCH_RS)

    def test_five_subcommands(self):
        self.assertIn("mod dispatch;", MAIN_RS)
        self.assertIn('Some("dispatch")', MAIN_RS)
        for cmd in ("register", "list", "validate", "requeue", "close"):
            self.assertIn(f'"{cmd}"', DISPATCH_RS)
        self.assertIn("scan_timeouts", DISPATCH_RS)

    def test_skills_reference_dispatch(self):
        self.assertIn("tao-agent dispatch register", SKILL_CAPTAIN)
        self.assertIn("dispatch close", SKILL_CAPTAIN)
        self.assertIn("dispatch validate", SKILL_CAPTAIN)
        self.assertIn("dispatch requeue", SKILL_CAPTAIN)
        self.assertIn("单号", SKILL_FOOTMAN)
        self.assertIn("dispatch close", SKILL_FOOTMAN)


class WikiTriagePins(unittest.TestCase):
    """③ Wiki 默认目录钉死＋分拣技能。"""

    def test_wiki_dir_pinned(self):
        self.assertIn('"/share/llmwiki"', WIKI_RS)
        self.assertIn("test_default_wiki_dir_pinned_to_share_llmwiki", WIKI_RS)

    def test_triage_skill_exists_and_covers_flow(self):
        text = SKILL_TRIAGE.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("name: wiki-triage", text)
        self.assertIn("_meta/commit.sh", text)
        self.assertIn("raw/done/", text)
        self.assertIn("notes/", text)
        self.assertIn("wiki 席", text)


class BreakpointPins(unittest.TestCase):
    """④ 断点存取：默认目录、四节模板、斜杠命令接线。"""

    def test_save_defaults_and_sections(self):
        self.assertIn('"/app/data/tao-saves"', SAVE_RS)
        for sec in ("## 目标", "## 进度", "## 现场", "## 待办"):
            self.assertIn(sec, SAVE_RS)
        self.assertIn("pub fn parse_markdown", SAVE_RS)
        self.assertIn("pub fn wrap_load", SAVE_RS)
        self.assertIn("fallback_content", SAVE_RS)

    def test_slash_commands_wired(self):
        self.assertIn('starts_with("/save ")', MAIN_RS)
        self.assertIn('starts_with("/load ")', MAIN_RS)
        self.assertIn("pending_bp", MAIN_RS)
        self.assertIn("save::handle_save", MAIN_RS)
        self.assertIn("save::handle_load", MAIN_RS)
        self.assertIn("/save 存断点, /load 载断点", CLI_RS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
