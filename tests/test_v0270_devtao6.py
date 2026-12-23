#!/usr/bin/env python3
"""DEV-TAO-6 单测（2026-12-15）：重启流程不许把启动命令送进活着的引擎。

背景（2026-12-15 8410 事故）：tao 引擎席位 herdr 快照不上报 agent 字段，
_exit_and_run_once 旧逻辑只看 agent 字段、把 tao 席当裸 shell，把启动命令直接
敲进活着的 tao-agent 输入行（队长 10:25 一手实测；devtao6 私用工台两轮复现：
「清输入」步的 ctrl+c 敲进活 TUI，旧引擎退没退全凭运气）。

纪律（沿 test_v0240 先例）：零真实保险箱、零网络、零真席位；hc 发送函数、
_agent_panes、_engine_fg_seen、_wait_agent、_wait_fg_engine_gone、time.sleep
全打桩。跑法：python3 tests/test_v0270_devtao6.py
（标准库 unittest；需 fastapi，宿主缺时自动跳过，容器内全跑）。
"""

from __future__ import annotations

import contextlib
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

sys_fastapi = False
try:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend import main as studio_main  # noqa: E402
    sys_fastapi = True
except Exception:  # noqa: BLE001 — 宿主缺 fastapi 等依赖时跳过（同 test_v014_api 预期）
    sys_fastapi = False


@contextlib.contextmanager
def _stubbed(panes_side, fg_side=None, wait_agent_side=None, wait_fg_side=None):
    """把 hc 发送函数、信号源、两路等待器、time.sleep 换成记录器；退出时恢复。
    信号源／等待器在 main.py 里不存在时不打桩（改前红跑法：旧代码没有这些属性）。"""
    calls = []

    def rec_send_text(pid, text):
        calls.append(("send_text", pid, text))

    def rec_send_keys(pid, key):
        calls.append(("send_keys", pid, key))

    def rec_pane_run(pid, cmd, timeout=None):
        calls.append(("pane_run", pid, tuple(cmd)))

    patches = [
        mock.patch.object(studio_main.hc, "send_text", rec_send_text),
        mock.patch.object(studio_main.hc, "send_keys", rec_send_keys),
        mock.patch.object(studio_main.hc, "pane_run", rec_pane_run),
        mock.patch.object(studio_main.time, "sleep", lambda *_: None),
        mock.patch.object(studio_main, "_agent_panes", panes_side),
    ]
    if fg_side is not None and hasattr(studio_main, "_engine_fg_seen"):
        patches.append(mock.patch.object(studio_main, "_engine_fg_seen", fg_side))
    if wait_agent_side is not None:
        patches.append(mock.patch.object(studio_main, "_wait_agent", wait_agent_side))
    if wait_fg_side is not None and hasattr(studio_main, "_wait_fg_engine_gone"):
        patches.append(mock.patch.object(studio_main, "_wait_fg_engine_gone", wait_fg_side))
    for p in patches:
        p.start()
    try:
        yield calls
    finally:
        for p in patches:
            p.stop()


def _run(panes_side, fg_side=None, wait_agent_side=None, wait_fg_side=None):
    with _stubbed(panes_side, fg_side, wait_agent_side, wait_fg_side) as calls:
        launched = studio_main._exit_and_run_once("P1", ["claude", "--run"])
    return launched, calls


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestEngineFgSeen(unittest.TestCase):
    """_engine_fg_seen：进程表可读且有引擎名＝True；可读无引擎＝False；读不到＝None。"""

    def test_1_tao_agent_seen(self):
        info = {"process_info": {"foreground_processes": [
            {"pid": 201, "name": "tao-agent", "argv": ["/usr/local/bin/tao-agent"]},
        ]}}
        with mock.patch.object(studio_main.hc, "pane_process_info", lambda pid: info):
            self.assertIs(studio_main._engine_fg_seen("P1"), True)

    def test_2_no_engine_false(self):
        info = {"process_info": {"foreground_processes": [
            {"pid": 9, "name": "bash", "argv": ["bash"]},
        ]}}
        with mock.patch.object(studio_main.hc, "pane_process_info", lambda pid: info):
            self.assertIs(studio_main._engine_fg_seen("P1"), False)

    def test_3_unavailable_none(self):
        def boom(pid):
            raise studio_main.hc.HerdrError("boom")

        with mock.patch.object(studio_main.hc, "pane_process_info", boom):
            self.assertIs(studio_main._engine_fg_seen("P1"), None)

    def test_4_missing_key_none(self):
        with mock.patch.object(studio_main.hc, "pane_process_info", lambda pid: {"unexpected": 1}):
            self.assertIs(studio_main._engine_fg_seen("P1"), None)


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestWaitFgEngineGone(unittest.TestCase):
    """_wait_fg_engine_gone：新鲜读进程表，明确 False 才算退净；True/None 都当没退。"""

    def _run_poll(self, fg_seq):
        fg_list = list(fg_seq)

        def fg_side(pid):
            if fg_list:
                return fg_list.pop(0)
            return True   # 序列耗尽按悲观默认：引擎还在

        with mock.patch.object(studio_main.time, "sleep", lambda *_: None), \
                mock.patch.object(studio_main, "_engine_fg_seen", fg_side), \
                mock.patch.object(studio_main, "EXIT_WAIT_SECONDS", 0.01):
            return studio_main._wait_fg_engine_gone("P1", studio_main.EXIT_WAIT_SECONDS)

    def test_1_engine_leaves(self):
        self.assertTrue(self._run_poll([True, False]))

    def test_2_engine_never_leaves(self):
        self.assertFalse(self._run_poll([True, True]))

    def test_3_unavailable_is_not_gone(self):
        self.assertFalse(self._run_poll([None, None]))

    def test_4_gone_on_first_read(self):
        self.assertTrue(self._run_poll([False]))


@unittest.skipUnless(sys_fastapi, "需要 fastapi（容器内全跑）")
class TestExitAndRunOnceDevtao6(unittest.TestCase):
    """DEV-TAO-6 修法钉子：引擎活着必先发 /exit；退不净不敲命令；退净才敲。"""

    CMD = ["claude", "--run"]

    def test_1_tao_live_engine_gets_exit_then_run(self):
        """tao 席（agent 集合不含本格、前台有 tao-agent）：必发 /exit；两类信号都确认
        退净后才敲启动命令（改前红：旧代码不发 /exit、直接敲）。"""
        launched, calls = _run(
            panes_side=lambda: set(),          # 快照可读，但 tao 席不在 agent 集合
            fg_side=lambda pid: True,          # 前台进程表：tao-agent 活着
            wait_fg_side=lambda pid, timeout: True,   # /exit 后前台引擎确认消失
        )
        self.assertTrue(launched)
        self.assertEqual(calls, [
            ("send_text", "P1", "/exit"),
            ("send_keys", "P1", "enter"),
            ("send_keys", "P1", "ctrl+c"),
            ("pane_run", "P1", tuple(self.CMD)),
        ])

    def test_2_tao_engine_never_exits_no_command(self):
        """tao 席引擎退不掉（前台进程表一直是 tao-agent）：回 False、永不敲命令
        （硬要求 b；改前红：旧代码照样敲）。"""
        launched, calls = _run(
            panes_side=lambda: set(),
            fg_side=lambda pid: True,
            wait_fg_side=lambda pid, timeout: False,
        )
        self.assertFalse(launched)
        self.assertNotIn("pane_run", [c[0] for c in calls])

    def test_3_claude_shape_unchanged(self):
        """claude 席（agent 含本格＋前台也是 claude）：形状与 v0.24 一致（硬要求 c）。"""
        launched, calls = _run(
            panes_side=lambda: {"P1"},
            fg_side=lambda pid: True,
            wait_agent_side=lambda pid, want, timeout: True,
            wait_fg_side=lambda pid, timeout: True,
        )
        self.assertTrue(launched)
        self.assertEqual(calls, [
            ("send_text", "P1", "/exit"),
            ("send_keys", "P1", "enter"),
            ("send_keys", "P1", "ctrl+c"),
            ("pane_run", "P1", tuple(self.CMD)),
        ])

    def test_4_unreadable_signals_refuse(self):
        """两路信号都读不到（快照 None＋进程表 None）：没法明确判定裸 shell——
        回 False、pane_run 未被调用（DEV-TAO-6 打回补做；v0.24 盲敲老办法已废，
        口径变更队长 2026-12-15 批，理由＝工单硬要求 b）。"""
        launched, calls = _run(
            panes_side=lambda: None,
            fg_side=lambda pid: None,
        )
        self.assertFalse(launched)
        self.assertNotIn("pane_run", [c[0] for c in calls])

    def test_5_true_bare_shell_direct_run(self):
        """agent 集合不含本格＋进程表可读无引擎（明确裸 shell）：不发 /exit，
        直接清输入敲命令。"""
        launched, calls = _run(
            panes_side=lambda: set(),
            fg_side=lambda pid: False,
        )
        self.assertTrue(launched)
        self.assertEqual(calls, [
            ("send_keys", "P1", "ctrl+c"),
            ("pane_run", "P1", tuple(self.CMD)),
        ])

    def test_6_tao_fg_unreadable_refuses(self):
        """tao 席本就不上报 agent（agent 集合不含本格）＋进程表这一刻读不到（None）：
        不许当裸 shell 敲命令——回 False、pane_run 未被调用（打回补做钉的洞：
        原事故路径的窄化变体）。"""
        launched, calls = _run(
            panes_side=lambda: set(),
            fg_side=lambda pid: None,
        )
        self.assertFalse(launched)
        self.assertNotIn("pane_run", [c[0] for c in calls])

    def test_7_snapshot_down_fg_read_bare_run(self):
        """快照读不到但进程表读得到且无引擎（fg=False＝正面证据）：明确裸 shell，
        直接清输入敲命令。"""
        launched, calls = _run(
            panes_side=lambda: None,
            fg_side=lambda pid: False,
        )
        self.assertTrue(launched)
        self.assertEqual(calls, [
            ("send_keys", "P1", "ctrl+c"),
            ("pane_run", "P1", tuple(self.CMD)),
        ])


if __name__ == "__main__":
    unittest.main()
