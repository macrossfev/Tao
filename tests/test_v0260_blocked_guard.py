#!/usr/bin/env python3
"""v0.26.0 单测·补缺口班 G1：blocked 就拦的后端闸（README 四十.18.5）.

纪律（同 test_v0250_asks）：不发 HTTP、不碰真实数据目录——APP_DIR／SEATS_PATH 指临时目录、
pane_meta／hc 的发字发键／uploads.take／_ensure_awake 全打桩，直接调路由函数。
断言三件事：①blocked＋有待答提问＝两句原文一字不动；②blocked＋无提问＝两句新人话、
且发字／发键／取附件一个都没被调；③不是 blocked＝照旧放行。

跑法（容器内）：python3 tests/test_v0260_blocked_guard.py   （标准库 unittest；要装 fastapi）
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402

META = {"pane_id": "P1", "label": "cap1", "engine": "claude",
        "agent_session_value": "11111111-1111-1111-1111-111111111111", "agent_status": "idle"}
PENDING = {"tool_use_id": "toolu_1", "questions": [{"question": "今天吃什么？", "options": []}]}
PROMPT_OLD = "这位伙伴在等您回答，先答了再发话"
CLEAR_OLD = "这位伙伴在等您回答，先答了再新开对话"
PROMPT_NEW = ("这位伙伴停下了，正在等您处理。到专业模式的终端里看它写了什么、按提示处理，"
              "处理完再发话")
CLEAR_NEW = ("这位伙伴停下了，正在等您处理。到专业模式的终端里看它写了什么、按提示处理，"
             "处理完再新开对话")


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_app = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        self._old_seats_path = studio_main.SEATS_PATH
        studio_main.SEATS_PATH = Path(self._tmp.name) / "data" / "seats.json"
        studio_main.save_seats({"cap1/cap1": {"role_type": "captain", "engine": "claude",
                                                  "model": "m", "effort": "high",
                                                  "permission_mode": "acceptEdits",
                                                  "cwd": "/share/cap1"}})
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}], "features": []}, [])
        self.sent: list[tuple] = []
        self.taken: list[str] = []
        self.patches = [
            mock.patch.object(studio_main, "pane_meta", lambda pid: dict(META)),
            mock.patch.object(studio_main.hc, "send_text",
                              lambda pid, t: self.sent.append(("text", pid, t))),
            mock.patch.object(studio_main.hc, "send_keys",
                              lambda pid, *keys: self.sent.append(("keys", pid, keys))),
            mock.patch.object(studio_main.uploads, "take",
                              lambda pid, ids: (self.taken.append(pid), [])[1]),
            mock.patch.object(studio_main, "_ensure_awake",
                              mock.AsyncMock(return_value={"awoke": False})),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def set_status(self, status, pending=None):
        META["agent_status"] = status
        return mock.patch.object(studio_main.asks, "pending_question",
                                 lambda pid: pending)

    def run_prompt(self, text="在吗", pending=None, status="blocked"):
        ctx = self.set_status(status, pending)
        with ctx:
            return asyncio.run(studio_main.api_pane_prompt("P1", studio_main.PromptBody(text=text)))

    def run_clear(self, pending=None, status="blocked"):
        ctx = self.set_status(status, pending)
        with ctx:
            return asyncio.run(studio_main.api_pane_clear("P1"))


class TestPromptGate(_Base):
    """发话闸：blocked 就拦；有待答提问两句原文不动；无提问新人话；非 blocked 放行."""

    def test_blocked_with_question_keeps_original(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            self.run_prompt(pending=PENDING)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail, PROMPT_OLD)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.taken, [])

    def test_blocked_without_question_new_wording(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            self.run_prompt(pending=None)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail, PROMPT_NEW)
        self.assertEqual(self.sent, [])        # 一个键没发
        self.assertEqual(self.taken, [])       # 一个附件没挪

    def test_idle_passes_through(self):
        out = self.run_prompt(status="idle")
        self.assertTrue(out.get("ok", True))
        self.assertEqual(self.sent, [("text", "P1", "在吗"), ("keys", "P1", ("enter",))])


class TestClearGate(_Base):
    """清场闸：同口径。"""

    def test_blocked_with_question_keeps_original(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            self.run_clear(pending=PENDING)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail, CLEAR_OLD)
        self.assertEqual(self.sent, [])

    def test_blocked_without_question_new_wording(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            self.run_clear(pending=None)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail, CLEAR_NEW)
        self.assertEqual(self.sent, [])

    def test_idle_passes_through(self):
        out = self.run_clear(status="idle")
        self.assertEqual(out.get("engine"), "claude")
        self.assertEqual(self.sent, [("text", "P1", "/clear"), ("keys", "P1", ("enter",))])


if __name__ == "__main__":
    unittest.main(verbosity=2)
