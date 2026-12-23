#!/usr/bin/env python3
"""test_parser_role_prompt.py — 终端回显解析里「席位提示符那一行」判法的哨兵（SEAT-2b 班立）。

ROLE_PROMPT_RE 原来写死五个演示席的名字；SEAT-2b 班改成通用写法（方括号里是不带空白与
方括号的名字、紧跟 `>`）。这里钉四件事：
① `[<名字]> 文本` 一律解析成用户气泡，名字不限（出厂七席的名字、别的名字都一样）；
② `[AGENT]`／`[DEMO]`／`[ASK]`／`[SYS]` 四种标记行照旧各归各类；
③ 形状不对的行不进对话流（方括号里带空白、`]>` 后面没有内容、普通 shell 提示符、方括号后不是 `>`）；
④ ROLE_PROMPT_RE 那一行源码里不再写死任何角色名。

只用标准库；不在容器外起服务。
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_parser():
    """按文件路径加载 backend/parser.py（它只依赖标准库）。"""
    spec = importlib.util.spec_from_file_location("tao_parser_role_prompt", ROOT / "backend" / "parser.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRolePromptLine(unittest.TestCase):
    def setUp(self):
        self.p = _load_parser()

    def test_any_role_name_is_user_bubble(self):
        for name in ("cap1", "footman1", "solo1", "wiki", "vnc", "mechanics", "Resident", "cap2", "some-seat_1"):
            with self.subTest(name=name):
                msgs = self.p.parse("[%s]> 你好，帮我看看\n" % name)[2]
                self.assertEqual(msgs, [{"role": "user", "text": "你好，帮我看看"}])

    def test_marker_lines_unchanged(self):
        raw = "[AGENT] 干完了\n[DEMO] 第一步\n[ASK] 要继续吗\n[SYS] 已连接\n"
        msgs = self.p.parse(raw)[2]
        self.assertEqual([m["role"] for m in msgs], ["agent", "agent", "ask", "system"])
        self.assertEqual([m["text"] for m in msgs], ["干完了", "第一步", "要继续吗", "已连接"])

    def test_malformed_lines_not_captured(self):
        raw = "[foo bar]> 带空格的不算\n[cap1]>\nuser@host:~$ ls\n[cap1] 不是提示符\n[x]]> 多一个方括号\n"
        self.assertEqual(self.p.parse(raw)[2], [])

    def test_regex_has_no_hardcoded_role_names(self):
        line = next(ln for ln in (ROOT / "backend" / "parser.py").read_text(encoding="utf-8").splitlines()
                    if ln.startswith("ROLE_PROMPT_RE"))
        self.assertIn('r"^\\[', line, "ROLE_PROMPT_RE 应仍从行首的方括号起匹配")
        for name in ("cap1", "Nina", "Relena", "Veda", "Shell-Lab", "footman", "solo1"):
            self.assertNotIn(name, line, "ROLE_PROMPT_RE 不该再写死角色名：" + name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
