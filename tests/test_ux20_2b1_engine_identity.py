#!/usr/bin/env python3
"""UX20-2b1（2026-12-20）：产品引擎标识 tao／启动入口 launch-tao／回席判定检查。

临时 APP_DIR 夹具（同 2a：零真实 /app、零 docker、零服务）下实导入 backend.main 与
scripts/seed_sandbox.py：
- 归一：旧 claude→tao、standby→stopped；load_seats 内存归一、不重写用户文件；
- seat_cmd／seed seat_cmd：旧 claude 与规范 tao 均走 tao_seat.sh，UUID 恢复不变；
- 启动路由：launch-tao 已注册、launch-claude 不再注册；前端调用同步；
- 回席四例：只认目标格实时 pane_fg_engine==tao（快照残留／读失败／他格不算）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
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
from backend.engine_norm import normalize_seats, norm_engine  # noqa: E402

UUID = "1f2e3d4c-5b6a-4478-899a-aabbccddeeff"


class TestNormAndCompat(unittest.TestCase):
    """归一入口：旧值兼容、新值域、非法值语义保留（默认改 tao）。"""

    def test_norm_engine_mapping(self):
        self.assertEqual(norm_engine("claude"), "tao")          # 旧值输入兼容
        self.assertEqual(norm_engine("  CLAUDE "), "tao")
        self.assertEqual(norm_engine("standby"), "stopped")     # 旧假人值照旧
        self.assertEqual(norm_engine("tao"), "tao")
        self.assertEqual(norm_engine("stopped"), "stopped")
        self.assertEqual(norm_engine(""), "tao")                # 非法/空：默认改 tao
        self.assertEqual(norm_engine("junk"), "tao")
        self.assertEqual(norm_engine("junk", "stopped"), "stopped")  # 显式 fallback 语义保留

    def test_normalize_seats_keeps_shell_and_fields(self):
        seats = {"w/a": {"engine": "claude", "model": "m", "pane_id": "P1"},
                 "w/s": {"engine": "shell", "pane_id": "P2"},
                 "w/b": {"engine": "standby", "pane_id": "P3"}}
        out = normalize_seats(seats)
        self.assertEqual(out["w/a"]["engine"], "tao")
        self.assertEqual(out["w/s"]["engine"], "shell")         # 纯终端照旧
        self.assertEqual(out["w/b"]["engine"], "stopped")
        self.assertEqual(out["w/a"]["model"], "m")              # 其余字段逐项保留
        self.assertEqual(out["w/a"]["pane_id"], "P1")           # ID 不动

    def test_factory_defaults_are_tao(self):
        self.assertNotIn("claude", json.dumps(studio_main.SEAT_DEFAULTS))

    def test_load_seats_normalizes_in_memory_without_rewrite(self):
        old = {"w/a": {"engine": "claude", "model": "m"}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "seats.json"
            p.write_text(json.dumps(old), encoding="utf-8")
            with mock.patch.object(studio_main, "SEATS_PATH", p):
                seats = studio_main.load_seats()
                self.assertEqual(seats["w/a"]["engine"], "tao")
                self.assertEqual(json.loads(p.read_text(encoding="utf-8")), old)  # 不批量重写


class TestSeatCmdCompat(unittest.TestCase):
    """main 与 seed 的 seat_cmd：规范 tao 与旧 claude 输入均走 tao_seat.sh。"""

    def test_main_seat_cmd_old_and_new_values(self):
        for eng in ("tao", "claude"):
            cmd = studio_main.seat_cmd({"engine": eng, "model": "m", "effort": "max",
                                        "role_type": "footman"},
                                       seat_key="w/f1", session_id=UUID)
            self.assertEqual(cmd[:4], ["bash", "/app/scripts/tao_seat.sh", "m", "max"], eng)
            self.assertIn(UUID, cmd)                             # 恢复 UUID 不变
            self.assertIn("--role", cmd)
        for eng in ("stopped", "shell", ""):
            self.assertEqual(studio_main.seat_cmd({"engine": eng}), ["bash"], eng)

    def test_seed_seat_cmd_old_config_still_launches(self):
        spec = importlib.util.spec_from_file_location(
            "ux20_2b1_seed", ROOT / "scripts" / "seed_sandbox.py")
        seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed)
        for eng in ("tao", "claude"):
            cmd = seed.seat_cmd(eng, "m", "max", "footman", "footman1")
            self.assertEqual(cmd[:4], ["bash", "/app/scripts/tao_seat.sh", "m", "max"], eng)
        self.assertEqual(seed.seat_cmd("stopped"), ["bash"])


class TestLaunchRoute(unittest.TestCase):
    """启动入口：launch-tao 注册、launch-claude 移除；前端调用同步；ready 字段改名。"""

    def test_routes(self):
        paths = {getattr(r, "path", "") for r in studio_main.app.routes}
        self.assertIn("/api/panes/{pane_id}/launch-tao", paths)
        self.assertNotIn("/api/panes/{pane_id}/launch-claude", paths)

    def test_launch_tao_forces_tao(self):
        captured = {}

        async def fake_launch(pane_id, force_engine=None):
            captured["engine"] = force_engine
            return {"ok": True}

        with mock.patch.object(studio_main, "_launch", fake_launch):
            import asyncio
            asyncio.run(studio_main.api_launch_tao("P1"))
        self.assertEqual(captured["engine"], "tao")

    def test_frontend_wiring(self):
        js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("/launch-tao", js)
        self.assertNotIn("launch-claude", js)
        self.assertNotIn("value=\"claude\"", js)                 # 下拉值域同步 tao/stopped
        self.assertNotIn("engine: 'claude'", js)

    def test_tao_engine_ready(self):
        # 窄补订正：改 mock.patch.object 上下文，不再覆写后不还原（不污染后续套件）
        with mock.patch.object(studio_main.llm_launcher, "status", lambda: {"ready": True}), \
                mock.patch("os.access", return_value=True):
            self.assertTrue(studio_main.tao_engine_ready())
        with mock.patch.object(studio_main.llm_launcher, "status", lambda: {"ready": False}), \
                mock.patch("os.access", return_value=True):
            self.assertFalse(studio_main.tao_engine_ready())
        src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("claude_engine_ready", src)             # 旧 ready 名全链移除
        self.assertIn('"tao_engine_ready": tao_engine_ready()', src)


class TestVerifySeatsBack(unittest.TestCase):
    """回席判定：逐格只凭实时 pane_fg_engine 明确 tao 才成功；快照（含整体读不到）不绕开判定。"""

    def _run(self, present, fg):
        patches = [mock.patch.object(studio_main, "RELAUNCH_VERIFY_SECONDS", 0),
                   mock.patch.object(studio_main, "_agent_panes", lambda: present),
                   mock.patch.object(studio_main, "pane_fg_engine",
                                     lambda pid: fg.get(pid, ""))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return studio_main._verify_seats_back([("P1", "solo1")], 1)

    def test_realtime_tao_without_snapshot_agent_succeeds(self):
        self.assertEqual(self._run(set(), {"P1": "tao"}), [])

    def test_snapshot_residual_agent_with_realtime_shell_fails(self):
        out = self._run({"P1"}, {"P1": ""})
        self.assertEqual([x["pane_id"] for x in out], ["P1"])

    def test_process_read_failure_fails(self):
        out = self._run(set(), {"P1": ""})                       # 进程表读不到→非 tao
        self.assertEqual([x["pane_id"] for x in out], ["P1"])

    def test_other_pane_tao_does_not_help_target(self):
        out = self._run(set(), {"P2": "tao"})                    # 他格 tao 不作目标证据
        self.assertEqual([x["pane_id"] for x in out], ["P1"])

    def test_unreadable_snapshot_unknown_fg_fails(self):
        # 窄补订正：快照 None＋目标实时未知→必须 failed（快照读不到不再直接算成功）
        out = self._run(None, {"P1": ""})
        self.assertEqual([x["pane_id"] for x in out], ["P1"])

    def test_unreadable_snapshot_realtime_tao_succeeds(self):
        # 快照 None＋目标实时明确 tao→成功（成功只认实时正面证据）
        self.assertEqual(self._run(None, {"P1": "tao"}), [])


class TestSaveAndLaunchEntry(unittest.TestCase):
    """窄补：正常保存落规范值且其余字段/ID 不动；真实 api_launch_tao→_launch 的命令与落盘。"""

    def test_save_roundtrip_normalizes_engine_only(self):
        old = {"w/a": {"engine": "claude", "model": "m", "pane_id": "P1",
                       "session_id": "1f2e3d4c", "ws": "w", "custom_x": {"k": 1}}}
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "seats.json"
            path.write_text(json.dumps(old), encoding="utf-8")
            with mock.patch.object(studio_main, "SEATS_PATH", path):
                seats = studio_main.load_seats()
                seats["w/a"]["model"] = "m2"          # 正常写回（改一个字段触发保存）
                studio_main.save_seats(seats)
                raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["w/a"]["engine"], "tao")
        self.assertEqual(raw["w/a"]["model"], "m2")
        self.assertEqual(raw["w/a"]["pane_id"], "P1")
        self.assertEqual(raw["w/a"]["session_id"], "1f2e3d4c")
        self.assertEqual(raw["w/a"]["ws"], "w")
        self.assertEqual(raw["w/a"]["custom_x"], {"k": 1})

    def test_real_launch_tao_entry_runs_tao_seat_and_persists_tao(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "seats.json"
            path.write_text(json.dumps(
                {"w/a": {"engine": "claude", "model": "m", "effort": "max",
                         "role_type": "footman"}}), encoding="utf-8")
            rec = {}

            def fake_exit(pane_id, cmd):
                rec["cmd"] = cmd
                return True

            meta = {"seat_key": "w/a", "cwd": "/app/workspace"}
            with mock.patch.object(studio_main, "pane_meta", lambda pid: meta), \
                    mock.patch.object(studio_main, "_exit_and_run", fake_exit), \
                    mock.patch.object(studio_main, "audit", lambda *a, **k: None), \
                    mock.patch.object(studio_main, "get_snapshot", lambda force=False: {}), \
                    mock.patch.object(studio_main, "SEATS_PATH", path):
                asyncio.run(studio_main.api_launch_tao("P1"))
            self.assertEqual(rec["cmd"][:4], ["bash", "/app/scripts/tao_seat.sh", "m", "max"])
            self.assertIn("--role", rec["cmd"])          # 角色/旗标原样
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["w/a"]["engine"], "tao")   # 真实入口落盘规范值
            self.assertEqual(raw["w/a"]["role_type"], "footman")


class TestLaunchCallbackJs(unittest.TestCase):
    """窄补：两个启动回调（网格 data-fg-launch、专业模式 launch-btn）无浏览器行为检查——
    后端拒绝（launched:false）不报成功、显示 reason；成功才报已启动；请求都打 launch-tao。
    用 node -e 跑真实回调源码（桩 toast/post），不起浏览器、不操作 GUI、不冒充真机已验。"""

    @classmethod
    def _snippets(cls):
        js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")

        def cut(anchor):
            i = js.index(anchor)
            j = js.index("\n    };", i)
            return js[i:j + len("\n    };")]   # 含收尾 };，切片本身可被 node 整体 eval

        return [cut("card.querySelector('[data-fg-launch]').onclick"),
                cut("$('launch-btn').onclick")]

    def _run_cb(self, snippet, resp):
        script = (
            "const els = {};\n"
            "const card = { querySelector: (s) => (els[s] = {}) };\n"
            "const $ = (id) => (els[id] = els[id] || {});\n"
            "const toasts = []; const toast = (m) => toasts.push(m);\n"
            "const posts = [];\n"
            "const RESP = " + json.dumps(resp) + ";\n"
            "const post = (u, b) => { posts.push(u); return Promise.resolve(RESP); };\n"
            "const p = { label: 'footman1' }; const pid = 'P1'; const S = { paneId: 'P1' };\n"
            "const backToLatest = () => {};\n"
            + snippet + "\n"
            "els[Object.keys(els)[0]].onclick();\n"
            "setTimeout(() => console.log(JSON.stringify({ toasts, posts })), 20);\n"
        )
        out = subprocess.run(["node", "-e", script], capture_output=True,
                             text=True, timeout=15)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_both_callbacks_reject_reports_reason_no_success(self):
        for snip in self._snippets():
            r = self._run_cb(snip, {"ok": True, "launched": False, "reason": "旧引擎没退"})
            self.assertEqual(r["posts"], ["/api/panes/P1/launch-tao"])
            self.assertFalse(any("已拉起" in t for t in r["toasts"]), snip[:40])
            self.assertTrue(any("未拉起" in t and "旧引擎没退" in t for t in r["toasts"]))

    def test_both_callbacks_success_reports_launched(self):
        for snip in self._snippets():
            r = self._run_cb(snip, {"ok": True, "launched": True})
            self.assertEqual(r["posts"], ["/api/panes/P1/launch-tao"])
            self.assertFalse(any("未拉起" in t for t in r["toasts"]))
            self.assertTrue(any("已拉起" in t for t in r["toasts"]))


if __name__ == "__main__":
    unittest.main()
