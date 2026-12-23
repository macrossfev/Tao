#!/usr/bin/env python3
"""MATCH-3 钉桩（2026-12-16，测装一致·产品·自研席位状态；方案见项目 README 四十三）。

走真函数 norm_snapshot（快照每格在这里并上席位遥测），把 load_seats、pane_fg_processes、
心跳目录换成桩，钉八条：
①自研席位：前台有 tao-agent、本轮心跳在（标记就是它写的）→ agent_status=working；
②前台有 tao-agent、没有心跳 → idle；
③配置是自研席位、前台已退回 shell（没有 tao-agent）→ 不补，保留 herdr 给的值；
④herdr 给了别的值（stopped）→ 不动；
⑤claude 席位 → 不动（哪怕 herdr 给的是 unknown）；
⑥残留标记：心跳在、但标记不是前台这个 tao-agent 写的 → idle（停下按钮的 turn_active 口径不变，仍是 True）；
⑦心跳文件坏了（读不出进程号）→ idle；
⑧只动这一格、读的是同一个心跳文件：标签页级与空间级 agent_status 不动；座位名带冒号时与 _tao_turn_active 定位一致。

跑法（容器内，仓库挂在 /app）：docker exec -w /app tao python3 -I -B tests/test_v0270_match3_tao_status.py
（标准库 unittest；在改坏的拷贝上跑时把路径换成那份拷贝里的同名文件。）
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REAL_PATH = Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import main as studio_main  # noqa: E402

TAO_PID = 149
OLD_PID = 97
SEATS = {
    "cap1/cap1": {"pane_id": "w1:p2", "engine": "tao", "role_type": "captain"},
    "Relena/Relena": {"pane_id": "w2:p2", "engine": "claude", "role_type": "captain"},
}
TAO_FG = {"name": "tao-agent", "pid": TAO_PID,
          "argv": ["/usr/local/bin/tao-agent", "--seat", "cap1:cap1", "--session-file", "/x.jsonl"]}
CLAUDE_FG = {"name": "claude", "pid": 7, "argv": ["claude"]}
SHELL_FG = {"name": "bash", "pid": 88, "argv": ["bash"]}


def _pane(pid, label, **over):
    base = {"pane_id": pid, "tab_id": "t-" + pid, "workspace_id": pid.split(":")[0], "label": label,
            "agent_status": "unknown", "agent": None}
    base.update(over)
    return base


def _snap(*panes):
    return {"version": 1, "protocol": 1,
            "workspaces": [{"workspace_id": "w1", "label": "cap1", "agent_status": "unknown"},
                           {"workspace_id": "w2", "label": "Relena", "agent_status": "unknown"}],
            "tabs": [{"tab_id": "t-" + p["pane_id"], "workspace_id": p["workspace_id"],
                      "label": p["label"], "agent_status": "unknown"} for p in panes],
            "panes": list(panes)}


class TaoSeatStatus(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.state = REAL_PATH(td.name)
        mock.patch.object(
            studio_main, "Path",
            side_effect=lambda p: self.state if str(p) == "/app/runtime/tao-state" else REAL_PATH(p)).start()
        mock.patch.object(studio_main, "load_seats", return_value=SEATS).start()
        mock.patch.object(studio_main, "ws_meta_of", return_value={}).start()
        self.fg = mock.patch.object(studio_main, "pane_fg_processes", return_value=[]).start()
        for name in ("_fg_proc_cache", "_sess_path_cache", "_tel_cache", "_tao_argv_cache"):
            getattr(studio_main, name, {}).clear()

    def heartbeat(self, pid=TAO_PID, seat="cap1:cap1", text=None, age=0):
        """写一枚本轮心跳标记（引擎写法：{"pid":…,"started":…}；text 给了就照它写，用来造坏文件）。"""
        tag = "".join(c if (c.isascii() and (c.isalnum() or c in "._-")) else "_" for c in seat)
        f = self.state / ("tao-turn-%s.json" % tag)
        f.write_text(text if text is not None else json.dumps({"pid": pid, "started": "x"}), encoding="utf-8")
        os.utime(f, (time.time() - age, time.time() - age))
        return f

    def run_snap(self, *panes):
        return studio_main.norm_snapshot(_snap(*panes))

    def test_1_tao_agent_with_own_heartbeat_is_working(self):
        self.fg.return_value = [TAO_FG]
        self.heartbeat()
        pane = self.run_snap(_pane("w1:p2", "cap1"))["panes"][0]
        self.assertEqual(pane["agent_status"], "working")
        self.assertEqual(pane["engine"], "tao")
        self.assertTrue(pane["turn_active"])

    def test_2_tao_agent_without_heartbeat_is_idle(self):
        self.fg.return_value = [TAO_FG]
        pane = self.run_snap(_pane("w1:p2", "cap1"))["panes"][0]
        self.assertEqual(pane["agent_status"], "idle")
        self.assertFalse(pane["turn_active"])
        # herdr 连值都没给（空串）也按「没有可用状态」处理
        pane = self.run_snap(_pane("w1:p2", "cap1", agent_status=""))["panes"][0]
        self.assertEqual(pane["agent_status"], "idle")

    def test_3_tao_seat_back_to_shell_keeps_herdr_value(self):
        self.fg.return_value = [SHELL_FG]
        self.heartbeat()   # 引擎被杀留下的残留标记，也不能让空壳席显示在忙
        pane = self.run_snap(_pane("w1:p2", "cap1"))["panes"][0]
        self.assertEqual(pane["agent_status"], "unknown")
        self.assertIsNone(pane["agent"])

    def test_4_other_herdr_status_untouched(self):
        self.fg.return_value = [TAO_FG]
        self.heartbeat()
        pane = self.run_snap(_pane("w1:p2", "cap1", agent_status="stopped"))["panes"][0]
        self.assertEqual(pane["agent_status"], "stopped")

    def test_5_claude_seat_untouched(self):
        self.fg.side_effect = lambda pid: [CLAUDE_FG] if pid == "w2:p2" else [TAO_FG]
        self.heartbeat()
        out = self.run_snap(_pane("w1:p2", "cap1"), _pane("w2:p2", "Relena"))
        by = {p["pane_id"]: p for p in out["panes"]}
        self.assertEqual(by["w2:p2"]["agent_status"], "unknown")   # claude 席位不补，哪怕 herdr 给的是 unknown
        self.assertEqual(by["w2:p2"]["engine"], "claude")
        self.assertEqual(by["w1:p2"]["agent_status"], "working")   # 同一张快照里自研席位照补

    def test_6_marker_from_dead_engine_is_not_working(self):
        self.fg.return_value = [TAO_FG]
        self.heartbeat(pid=OLD_PID)   # 引擎被杀后重拉：标记是旧进程写的
        pane = self.run_snap(_pane("w1:p2", "cap1"))["panes"][0]
        self.assertEqual(pane["agent_status"], "idle")
        self.assertTrue(pane["turn_active"])   # 停下按钮的口径（DEV-TAO-4）没动

    def test_7_unreadable_marker_is_not_working(self):
        self.fg.return_value = [TAO_FG]
        for bad in ("not json", "[]"):
            self.heartbeat(text=bad)
            pane = self.run_snap(_pane("w1:p2", "cap1"))["panes"][0]
            self.assertEqual(pane["agent_status"], "idle", bad)
            self.assertTrue(pane["turn_active"], bad)   # 停下按钮的口径不受影响

    def test_8_only_this_pane_and_same_marker_file(self):
        self.fg.return_value = [TAO_FG]
        marker = self.heartbeat()   # 座位名 cap1:cap1 → 文件名 tao-turn-cap1_cap1.json
        self.assertEqual(marker.name, "tao-turn-cap1_cap1.json")
        out = self.run_snap(_pane("w1:p2", "cap1"))
        self.assertEqual(out["panes"][0]["agent_status"], "working")
        self.assertTrue(studio_main._tao_turn_active("w1:p2"))       # 两个判据读的是同一个文件
        self.assertEqual(out["tabs"][0]["agent_status"], "unknown")  # 标签页级、空间级原样透传 herdr 的值
        self.assertEqual(out["workspaces"][0]["agent_status"], "unknown")
        marker.unlink()
        out = self.run_snap(_pane("w1:p2", "cap1"))
        self.assertEqual(out["panes"][0]["agent_status"], "idle")
        self.assertFalse(studio_main._tao_turn_active("w1:p2"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
