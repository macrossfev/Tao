#!/usr/bin/env python3
"""UX20-2a 首验补做（2026-12-20）：seed／main 退场实际入口与 seat_cmd 恢复调用检查。

临时 APP_DIR 夹具（VERSION／product.json／frontend／static／隔离 data，零真实 /app、
零 docker、零服务）下实导入 backend.main 与 scripts/seed_sandbox.py，跑到真实入口：
- main._exit_and_run_once 接线（薄包装 → seat_foreground 唯一实现）；
- main.api_pane_close 接线（关席与启动同一条退场路径；未知/裸 shell 不发文本仍关格）；
- main.seat_cmd 恢复调用检查（tao_seat.sh 路径、完整 UUID 才透传、旗标不掺会话号）；
- seed_sandbox.launch_into 实入口（只有共享 exit_and_run_once 返回 True 才算已拉起；
  False 只做有界重试，三次不成走既有 FAIL 语义 sys.exit(1)， pane_run 不被调）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "tests"))
from test_v0240 import _make_test_app_dir  # noqa: E402  （同一夹具形状）

os.environ["APP_DIR"] = str(_make_test_app_dir())
from backend import main as studio_main  # noqa: E402
from backend import seat_foreground as sf  # noqa: E402

UUID = "1f2e3d4c-5b6a-4478-899a-aabbccddeeff"


class _FakeHC:
    """前台进程表按给定序列回放；send_text/send_keys/pane_run 记录调用."""

    def __init__(self, fg_seq):
        self.calls = []
        self._seq = iter(fg_seq)
        self._last = fg_seq[-1] if fg_seq else []

    def pane_process_info(self, pid):
        procs = next(self._seq, self._last)
        if procs is None:
            raise RuntimeError("rpc down")
        return {"process_info": {"foreground_processes":
                                 [{"name": n, "pid": 1} for n in procs]}}

    def send_text(self, pid, text):
        self.calls.append(("send_text", pid, text))

    def send_keys(self, pid, key):
        self.calls.append(("send_keys", pid, key))

    def pane_run(self, pid, cmd, timeout=None):
        self.calls.append(("pane_run", pid, tuple(cmd)))

    def close_pane(self, pid):
        self.calls.append(("close_pane", pid))


class TestMainExitWiring(unittest.TestCase):
    """main._exit_and_run_once：薄包装实跑（强退前重判场三例）。"""

    def _run(self, fg_seq, wait_seconds=0):
        fake = _FakeHC(fg_seq)
        with mock.patch.object(studio_main, "hc", fake), \
             mock.patch.object(studio_main, "EXIT_WAIT_SECONDS", wait_seconds), \
             mock.patch("time.sleep", lambda *_: None):
            rv = studio_main._exit_and_run_once("P1", ["bash", "/app/scripts/tao_seat.sh", "m", "max"])
        return rv, fake.calls

    def test_engine_timeout_then_recheck_unknown_no_escalation(self):
        rv, calls = self._run([["tao-agent"], ["tao-agent"], None])
        self.assertFalse(rv)
        self.assertNotIn("pane_run", [c[0] for c in calls])
        self.assertNotIn("ctrl+c", [c[2] for c in calls if c[0] == "send_keys"])

    def test_engine_timeout_then_other_program_no_escalation(self):
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["vim"]])
        self.assertFalse(rv)
        self.assertNotIn("pane_run", [c[0] for c in calls])

    def test_engine_timeout_then_shell_at_recheck_starts(self):
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["bash"]])
        self.assertTrue(rv)
        self.assertEqual([c[0] for c in calls], ["send_text", "send_keys", "pane_run"])


class TestMainCloseWiring(unittest.TestCase):
    """main.api_pane_close 实入口：关席走 exit_engine_confirmed 同一条路径."""

    def _close(self, fg_seq, wait_seconds=0):
        fake = _FakeHC(fg_seq)
        meta = {"role_type": "footman", "ws_label": "w", "seat_key": "w/a",
                "label": "a", "tab_id": None}
        snap = {"panes": [{"pane_id": "P1", "ws_label": "w"},
                          {"pane_id": "P2", "ws_label": "w"}]}
        patches = [
            mock.patch.object(studio_main, "hc", fake),
            mock.patch.object(studio_main, "EXIT_WAIT_SECONDS", wait_seconds),
            mock.patch.object(studio_main, "pane_meta", lambda pid: meta),
            mock.patch.object(studio_main, "get_snapshot", lambda force=False: snap),
            mock.patch.object(studio_main, "norm_snapshot", lambda s: s),
            mock.patch.object(studio_main, "load_seats", lambda: {"w/a": {}}),
            mock.patch.object(studio_main, "save_seats", lambda seats: None),
            mock.patch.object(studio_main, "audit", lambda *a, **k: None),
            mock.patch("time.sleep", lambda *_: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        asyncio.run(studio_main.api_pane_close("P1"))
        return fake.calls

    def test_close_on_bare_shell_sends_no_text(self):
        calls = self._close([["bash"]])
        self.assertEqual([c[0] for c in calls if c[0] != "close_pane"], [],
                         "裸 shell 关席不发任何文本")
        self.assertIn(("close_pane", "P1"), calls)

    def test_close_on_unreadable_fg_sends_no_text(self):
        calls = self._close([None])
        self.assertEqual([c[0] for c in calls if c[0] != "close_pane"], [],
                         "前台读不到关席不发任何文本")
        self.assertIn(("close_pane", "P1"), calls)

    def test_close_on_live_engine_sends_exit_then_closes(self):
        calls = self._close([["tao-agent"], ["bash"]])
        self.assertIn(("send_text", "P1", "/exit"), calls)
        self.assertIn(("close_pane", "P1"), calls)


class TestSeatCmdResume(unittest.TestCase):
    """seat_cmd 恢复调用检查：tao_seat.sh 路径、完整 UUID 才透传、旗标随行."""

    def test_resume_sid_passthrough_with_flags(self):
        cmd = studio_main.seat_cmd(
            {"engine": "claude", "model": "glm-5.4[1m]", "effort": "max",
             "role_type": "captain"},
            seat_key="cap1/cap1", session_id=UUID)
        self.assertEqual(cmd[:4], ["bash", "/app/scripts/tao_seat.sh",
                                   "glm-5.4[1m]", "max"])
        self.assertIn(UUID, cmd)
        self.assertEqual(cmd[cmd.index(UUID) + 1:], ["--role", "captain",
                                                     "--seat-label", "cap1"])

    def test_short_or_flag_like_sid_not_passed(self):
        """非完整 UUID 的会话号一律不落第 4 位（旗标从第 4 位开始，不掺会话号）."""
        for bad in ("abc123", "--role", ""):
            cmd = studio_main.seat_cmd(
                {"engine": "claude", "model": "m", "effort": "high",
                 "role_type": "footman"},
                seat_key="w/footman1", session_id=bad)
            self.assertEqual(cmd[4:6], ["--role", "footman"],
                             f"sid={bad!r} 未透传，旗标应紧跟 model/effort 之后")
            self.assertNotIn(UUID, cmd)


class TestSeedLaunchInto(unittest.TestCase):
    """seed_sandbox.launch_into 实入口：只有共享 exit_and_run_once True 才算已拉起."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "ux20_2a_seed_sandbox", ROOT / "scripts" / "seed_sandbox.py")
        cls.seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.seed)

    def _launch(self, fg_seq, wait_seconds=0):
        fake = _FakeHC(fg_seq)
        cmd = ["bash", "/app/scripts/tao_seat.sh", "m", "max"]
        with mock.patch.object(self.seed, "hc", fake), \
             mock.patch.object(self.seed.sf, "exit_and_run_once") as m_once, \
             mock.patch("time.sleep", lambda *_: None):
            m_once.side_effect = [False, False, True]   # 前两轮 False，第三轮 True
            self.seed.launch_into("P1", cmd, "cap1/cap1")
        return m_once, fake.calls, cmd

    def test_false_retries_then_true_reports_launched(self):
        """三轮真实现全跑：前两轮引擎不退 False，第三轮重判已回裸 shell 才敲启动."""
        fake = _FakeHC([["tao-agent"], ["tao-agent"], ["tao-agent"],
                        ["tao-agent"], ["bash"]])
        cmd = ["bash", "/app/scripts/tao_seat.sh", "m", "max"]
        with mock.patch.object(self.seed, "hc", fake), \
             mock.patch.object(self.seed, "time", mock.MagicMock()), \
             mock.patch("time.sleep", lambda *_: None):
            self.seed.launch_into("P1", cmd, "cap1/cap1")
        self.assertIn(("send_text", "P1", "/exit"), fake.calls)
        self.assertIn(("pane_run", "P1", tuple(cmd)), fake.calls, "True 才敲启动命令")

    def test_always_false_exits_1_without_pane_run(self):
        fake = _FakeHC([["tao-agent"]])
        cmd = ["bash", "/app/scripts/tao_seat.sh", "m", "max"]
        with mock.patch.object(self.seed, "hc", fake), \
             mock.patch.object(self.seed.sf, "exit_and_run_once",
                               lambda hc, pid, c, w: False), \
             mock.patch("time.sleep", lambda *_: None):
            with self.assertRaises(SystemExit) as ctx:
                self.seed.launch_into("P1", cmd, "cap1/cap1")
        self.assertEqual(ctx.exception.code, 1, "三次不成走既有 FAIL 语义")
        self.assertNotIn("pane_run", [c[0] for c in fake.calls],
                         "没退就不启动：pane_run 不许被调")

    def test_bare_shell_no_exit_text_single_call(self):
        """裸 shell 直接敲：一次 True，无 /exit 文本（退场在共享实现内判定）."""
        fake = _FakeHC([["bash"]])
        cmd = ["bash", "/app/scripts/tao_seat.sh", "m", "max"]
        with mock.patch.object(self.seed, "hc", fake), \
             mock.patch.object(self.seed.sf, "exit_and_run_once") as m_once, \
             mock.patch("time.sleep", lambda *_: None):
            m_once.return_value = True
            self.seed.launch_into("P1", cmd, "cap1/cap1")
        self.assertEqual(m_once.call_count, 1)
        self.assertEqual([c[0] for c in fake.calls if c[0] != "pane_run"], [],
                         "seed 本体不再手抄退场序列")


if __name__ == "__main__":
    unittest.main()
