#!/usr/bin/env python3
"""v0.24.0 单测：席位重启加固（退出确认／重启后核回来／没起来的席位清单回包）＋
挂载脚本自装 WinFsp（找包→校验→提权装→再核）＋文案静态检查
（README 三十八.1.2／1.3；ZT 2026-12-07 人令；工单第 39 班）.

纪律（沿 test_v0210 等先例）：
- 零真实保险箱、零网络、零真席位：sec／hc／llm_launcher／_launch 全打桩；
- time.sleep 一律打桩成不睡；
- 打桩一律 mock.patch.object(studio_main, …)；
- backend.main 相关用例需 fastapi，宿主缺 fastapi 时自动跳过（容器内全跑）。

跑法（容器内或宿主）：python3 tests/test_v0240.py   （标准库 unittest）
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

INDEX_HTML = ROOT / "frontend" / "index.html"
APP_JS = ROOT / "frontend" / "app.js"
MAIN_PY = ROOT / "backend" / "main.py"
WEBDAV_PY = ROOT / "backend" / "webdav.py"
USAGE_TXT = ROOT / "windows" / "使用说明.txt"
MANIFEST_JSON = ROOT / "static" / "installers" / "manifest.json"


def _make_test_app_dir() -> Path:
    """临时 APP_DIR 夹具（首验补做：宿主不再因缺 /app 而跳过后端用例）：
    只读必需件（VERSION／product.json／frontend／static/installers）＋隔离 data。"""
    app = Path(tempfile.mkdtemp(prefix="tao-test-app-"))
    (app / "VERSION").write_text("0.29.2-test", encoding="utf-8")
    (app / "product.json").write_text('{"slug": "tao"}', encoding="utf-8")
    for d in ("frontend/vendor/novnc", "static/installers", "data", "packs"):
        (app / d).mkdir(parents=True, exist_ok=True)
    (app / "static" / "installers" / "manifest.json").write_text(
        '[{"id": "winfsp", "filename": "winfsp-2.1.msi", "sha256": "%s", '
        '"bytes": 3}]' % ("a" * 64), encoding="utf-8")
    return app


try:
    sys_fastapi = True
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.environ["APP_DIR"] = str(_make_test_app_dir())
    from backend import main as studio_main  # noqa: E402
except Exception:  # noqa: BLE001 — 缺 fastapi 等真依赖时跳过（异常原文记录交差）
    sys_fastapi = False

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from backend import seat_foreground as sf  # noqa: E402


# ================================================================ B·退场/启动判场（UX20-2a）

class TestExitAndRunOnce(unittest.TestCase):
    """UX20-2a（2026-12-20，J 启动终端反馈）判场契约：实时前台进程表是动作前判断的
    唯一依据——只有确认活引擎（tao-agent／claude）才发 /exit；明确裸 shell 跳过
    /exit 与多余 Ctrl+C（快照残留 agent 标记也不向 shell 打斜杠）；前台未知/其它
    程序不发任何文本；退不掉不启动；退出后必须读到裸 shell 才敲新命令（有界条件
    等待，不靠固定睡眠）。实现唯一在 backend/seat_foreground（零 fastapi 依赖，
    宿主可直接跑；backend.main 经薄包装走同一实现）。"""

    CMD = ["bash", "/app/scripts/tao_seat.sh", "glm-5.3-flash[1m]", "max"]

    def _run(self, fg_seq, wait_seconds=None, proc_raises=False):
        calls = []
        seq = iter(fg_seq)

        def rec_send_text(pid, text):
            calls.append(("send_text", pid, text))

        def rec_send_keys(pid, key):
            calls.append(("send_keys", pid, key))

        def rec_pane_run(pid, cmd, timeout=None):
            calls.append(("pane_run", pid, tuple(cmd)))

        class FakeHC:
            @staticmethod
            def pane_process_info(pid):
                if proc_raises:
                    raise RuntimeError("rpc down")
                procs = next(seq, fg_seq[-1])
                return {"process_info": {"foreground_processes":
                                         [{"name": n, "pid": 1} for n in procs]}}

        FakeHC.send_text = staticmethod(rec_send_text)
        FakeHC.send_keys = staticmethod(rec_send_keys)
        FakeHC.pane_run = staticmethod(rec_pane_run)
        rv = sf.exit_and_run_once(FakeHC, "P1", list(self.CMD),
                                  wait_seconds if wait_seconds is not None else 6.0,
                                  _sleep=lambda *_: None)
        return rv, calls

    def test_1_live_engine_exits_then_run(self):
        """① 活引擎：/exit＋回车，前台回到裸 shell → 敲新命令；不再补多余 Ctrl+C."""
        rv, calls = self._run([["tao-agent"], ["bash"]])
        self.assertTrue(rv)
        self.assertEqual(calls, [
            ("send_text", "P1", "/exit"),
            ("send_keys", "P1", "enter"),
            ("pane_run", "P1", tuple(self.CMD)),
        ])

    def test_2_bounded_wait_until_shell(self):
        """② 有界条件等待：引擎退场后空表（shell 未回）不算退净，读到裸 shell 才敲."""
        rv, calls = self._run([["tao-agent"], [], ["bash"]])
        self.assertTrue(rv)
        self.assertEqual([c[0] for c in calls], ["send_text", "send_keys", "pane_run"])

    def test_3_bare_shell_skips_exit_text(self):
        """③ 明确裸 shell：跳过 /exit 与多余 Ctrl+C 直接敲（本实现不读快照 agent
        字段——旧快照把已退 shell 误作活引擎也不会向 shell 打斜杠）."""
        rv, calls = self._run([["bash"]])
        self.assertTrue(rv)
        self.assertEqual(calls, [("pane_run", "P1", tuple(self.CMD))])

    def test_4_fg_unreadable_no_text(self):
        """④ 进程表读不到：不发任何文本、不敲命令（真实未知情况不作「退出成功」）."""
        rv, calls = self._run([["bash"]], proc_raises=True)
        self.assertFalse(rv)
        self.assertEqual(calls, [])

    def test_5_other_program_no_text(self):
        """⑤ 前台是别的程序：不盲发 /exit，也不往里敲启动命令."""
        rv, calls = self._run([["vim"]])
        self.assertFalse(rv)
        self.assertEqual(calls, [])

    def test_6_engine_never_exits_no_start(self):
        """⑥ 引擎不退（每轮重判仍引擎）：强退一轮（enter×2、ctrl+c×2），不启动、回 False."""
        rv, calls = self._run([["tao-agent"]], wait_seconds=0)
        self.assertFalse(rv)
        self.assertNotIn("pane_run", [c[0] for c in calls])
        keys = [c[2] for c in calls if c[0] == "send_keys"]
        self.assertEqual(keys.count("enter"), 2)
        self.assertEqual(keys.count("ctrl+c"), 2)

    def test_7_engine_timeout_then_recheck_unknown(self):
        """⑦ 首验补做：最初活引擎→等待超时→强退前重判已成未知（进程表读不到）——
        不发强退键、不启动、回 False."""
        rv, calls = self._run([["tao-agent"], ["tao-agent"], None], wait_seconds=0)
        self.assertFalse(rv)
        self.assertNotIn("pane_run", [c[0] for c in calls])
        keys = [c[2] for c in calls if c[0] == "send_keys"]
        self.assertNotIn("ctrl+c", keys, "现场已没法确认，不许再发强退键")
        self.assertEqual(keys.count("enter"), 1, "只有第一轮 /exit 的回车")

    def test_8_engine_timeout_then_other_program(self):
        """⑧ 首验补做：最初活引擎→等待超时→重判已成其它程序（vim）——不发强退键、
        不启动、回 False."""
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["vim"]], wait_seconds=0)
        self.assertFalse(rv)
        self.assertNotIn("pane_run", [c[0] for c in calls])
        keys = [c[2] for c in calls if c[0] == "send_keys"]
        self.assertNotIn("ctrl+c", keys)

    def test_9_engine_timeout_then_shell_at_recheck(self):
        """⑨ 首验补做：最初活引擎→等待超时→强退前重判已回裸 shell——不再发强退键，
        直接敲启动命令."""
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["bash"]], wait_seconds=0)
        self.assertTrue(rv)
        self.assertEqual(calls, [
            ("send_text", "P1", "/exit"),
            ("send_keys", "P1", "enter"),
            ("pane_run", "P1", tuple(self.CMD)),
        ])

    def test_10_stale_agent_field_ignored(self):
        """⑩ 首验补做（快照残留 agent 但实时是 shell）：判场只读实时前台进程表，
        结构上不接快照 agent 字段——裸 shell 照样直接敲。"""
        rv, calls = self._run([["bash"], ["bash"]])
        self.assertTrue(rv)
        self.assertEqual(calls, [("pane_run", "P1", tuple(self.CMD))])

    def test_11_engine_quits_before_first_force_ctrl_c(self):
        """⑪ 二次窄补：强退回车后、首个 Ctrl+C 前引擎已退——不再打 Ctrl+C，直接启动."""
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["tao-agent"], ["bash"]],
                              wait_seconds=0)
        self.assertTrue(rv)
        keys = [c[2] for c in calls if c[0] == "send_keys"]
        self.assertNotIn("ctrl+c", keys, "引擎已退不许把 Ctrl+C 打进 shell")
        self.assertIn("pane_run", [c[0] for c in calls])

    def test_12_engine_quits_between_force_ctrl_cs(self):
        """⑫ 二次窄补：两个强退 Ctrl+C 之间引擎已退——第二个 Ctrl+C 不发，直接启动."""
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["tao-agent"],
                               ["tao-agent"], ["bash"]], wait_seconds=0)
        self.assertTrue(rv)
        keys = [c[2] for c in calls if c[0] == "send_keys"]
        self.assertEqual(keys.count("ctrl+c"), 1, "第二个 Ctrl+C 前已判明退出，不发")
        self.assertIn("pane_run", [c[0] for c in calls])

    def test_13_engine_turns_unknown_during_forcing(self):
        """⑬ 二次窄补：强退中途前台变未知（进程表读不到）——失败退出、不启动、
        已发的键到此为止."""
        rv, calls = self._run([["tao-agent"], ["tao-agent"], ["tao-agent"], None],
                              wait_seconds=0)
        self.assertFalse(rv)
        self.assertNotIn("pane_run", [c[0] for c in calls])


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestMainExitWiring(unittest.TestCase):
    """backend.main 走 seat_foreground 唯一实现：快照残留 agent 标记时，
    明确裸 shell 的格子不被打斜杠（UX20-2a 规格 4 的接线验证）."""

    def test_stale_agent_marker_bare_shell_no_exit_text(self):
        calls = []
        patches = [
            mock.patch.object(studio_main.sf, "fg_names_fresh", lambda hc, pid: ["bash"]),
            mock.patch.object(studio_main, "_agent_panes", lambda: {"P1"}),  # 旧快照残留
            mock.patch.object(studio_main.hc, "send_text",
                              lambda pid, text: calls.append(("send_text", text))),
            mock.patch.object(studio_main.hc, "send_keys",
                              lambda pid, key: calls.append(("send_keys", key))),
            mock.patch.object(studio_main.hc, "pane_run",
                              lambda pid, cmd, timeout=None:
                              calls.append(("pane_run", tuple(cmd)))),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertTrue(studio_main._exit_and_run_once("P1", ["echo", "hi"]))
        self.assertEqual([c[0] for c in calls], ["pane_run"])


# ================================================================ B·重启后核回来

@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestVerifySeatsBack(unittest.TestCase):
    """⑤ 逐席核「席位进程回来没有」：没回来的进清单（README 三十八.1.2 第 2 条）."""

    def test_pending_without_agent_listed(self):
        # UX20-2b1 口径：只有目标格实时前台明确 tao 才算回来——P1 快照残留 agent 不算成功
        # （实时前台不是 tao，照旧进清单），P2 无 agent 照旧；两者都在 failed 清单里
        with mock.patch.object(studio_main, "RELAUNCH_VERIFY_SECONDS", 0), \
             mock.patch.object(studio_main, "_agent_panes", lambda: {"P1"}), \
             mock.patch.object(studio_main, "pane_fg_engine", lambda pid: ""):
            failed = studio_main._verify_seats_back([("P1", "A"), ("P2", "B")], 1)
        self.assertEqual([(f["pane_id"], f["label"]) for f in failed],
                         [("P1", "A"), ("P2", "B")])
        self.assertIn("没有回来", failed[0]["detail"])


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestRestartIdleClaudeSeats(unittest.TestCase):
    """⑥ 空闲＋没进程的 claude 席都重启；忙碌跳过；没回来的补试一次."""

    def test_idle_and_dead_relaunched_working_skipped(self):
        panes = [
            {"pane_id": "P1", "label": "A", "engine": "claude", "agent_status": "idle"},
            {"pane_id": "P2", "label": "B", "engine": "claude", "agent_status": "working"},
            {"pane_id": "P3", "label": "C", "engine": "claude", "agent_status": "unknown"},
        ]
        launched = []

        async def fake_launch(pane_id, force_engine=None):
            launched.append(pane_id)
            return {"ok": True}

        patches = [
            mock.patch.object(studio_main, "get_snapshot", return_value={}),
            mock.patch.object(studio_main, "norm_snapshot", return_value={
                "panes": panes, "workspaces": [], "tabs": []}),
            mock.patch.object(studio_main, "_launch", fake_launch),
            mock.patch.object(studio_main, "audit", lambda *a, **k: None),
            mock.patch.object(studio_main, "_agent_panes", lambda: set()),
            mock.patch.object(studio_main, "RELAUNCH_VERIFY_SECONDS", 0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        restarted, busy, failed = studio_main.restart_idle_engine_seats()
        self.assertEqual((restarted, busy), (2, 1))
        self.assertEqual(len(failed), 2)
        self.assertEqual(sorted(f["pane_id"] for f in failed), ["P1", "P3"])
        self.assertEqual(sorted(launched), ["P1", "P1", "P3", "P3"])   # 首发＋补试一次
        self.assertNotIn("P2", launched)


# ================================================================ B·回包说给人听

@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestApiLlmSaveRelaunchFailed(unittest.TestCase):
    """⑦ api_llm_save 回包带 relaunch_failed（README 三十八.1.2 第 3 条）."""

    def test_failed_list_in_response(self):
        failed = [{"pane_id": "P9", "label": "solo1", "detail": "x"}]
        patches = [
            mock.patch.object(studio_main.sec, "state", lambda: "unlocked"),
            mock.patch.object(studio_main.llm_launcher, "save", lambda *a, **k: None),
            mock.patch.object(studio_main.llm_launcher, "status",
                              lambda: {"ready": True, "source": "launcher"}),
            mock.patch.object(studio_main, "restart_idle_engine_seats",
                              lambda: (1, 0, [dict(failed[0])])),
            mock.patch.object(studio_main, "audit", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        st = studio_main.api_llm_save(studio_main.LlmLauncherBody(
            api_key="test-key-1234567890", base_url="https://example.invalid", model="auto"))
        self.assertEqual(st["relaunch_failed"], failed)
        self.assertEqual(st["restarted"], 1)


# ================================================================ 静态检查（无需 fastapi）

class TestStaticSource(unittest.TestCase):
    """⑧ 源码静态：新常量／新函数在位、老写法（敲完 /exit 紧跟固定等待）已不在."""

    def test_app_js_mentions_failed_list(self):
        src = APP_JS.read_text(encoding="utf-8")
        self.assertIn("relaunch_failed", src)
        self.assertIn("没重启成功", src)

    def test_main_py_new_symbols(self):
        src = MAIN_PY.read_text(encoding="utf-8")
        for sym in ("EXIT_WAIT_SECONDS", "RELAUNCH_VERIFY_SECONDS", "_verify_seats_back",
                    "seat_foreground"):
            self.assertIn(sym, src)
        i = src.index("def _exit_and_run_once")
        j = src.index("@app.post", i)
        body = src[i:j]
        # UX20-2a：agent 字段不再参与退场判定；退场/启动序列唯一实现在 seat_foreground
        self.assertNotIn("_agent_panes", body, "agent 字段不参与退场判定（UX20-2a）")
        self.assertNotIn("_wait_agent", body, "agent 字段不参与退场判定（UX20-2a）")
        self.assertIn("sf.exit_and_run_once", body, "退场/启动序列走 seat_foreground 唯一实现")
        self.assertNotIn('"/exit"', body, "退场文本只出现在 seat_foreground")
        fg_src = (ROOT / "backend" / "seat_foreground.py").read_text(encoding="utf-8")
        self.assertIn('send_text(pane_id, "/exit")', fg_src)
        self.assertNotIn("time.sleep(1.0)", fg_src,
                         "/exit 之后不应再紧跟固定等待（确认走有界条件等待）")
        self.assertIn("wait_bare_shell", fg_src, "退出确认用有界条件等待（不靠固定睡眠）")


# ================================================================ C·挂载脚本自装 WinFsp

@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestBuildMountBat(unittest.TestCase):
    """⑨ 生成的 .bat：UTF-8 无 BOM、纯 CRLF；自装三段在位；PS 片段可解回."""

    def test_bat_layout_and_winfsp_sections(self):
        m = studio_main._winfsp_installer()
        self.assertTrue(m, "清单里应有 winfsp 条目")
        bat = studio_main._build_mount_bat("http://127.0.0.1:8410/dav/tok123")
        text = bat.decode("utf-8")                      # UTF-8 解得开
        self.assertFalse(bat.startswith(b"\xef\xbb\xbf"))   # 头不是 BOM
        self.assertNotIn(b"\n", bat.replace(b"\r\n", b""))   # 没有裸 LF
        for needle in (":install_winfsp", ":find_winfsp", "call :find_winfsp",
                       "-EncodedCommand", m["filename"], m["sha256"]):
            self.assertIn(needle, text, needle)
        self.assertLess(text.index("exit /b 0"), text.index("\n:find_winfsp"),
                        "主流程的 exit /b 0 应在 :find_winfsp 子例程之前")
        self.assertIn('set "WINFSP_URL=http://127.0.0.1:8410/api/mount/installers/', text)
        line = next(ln for ln in text.split("\r\n") if ln.startswith('set "WINFSP_PS='))
        val = line[len('set "WINFSP_PS='):].rstrip('"')
        ps = base64.b64decode(val).decode("utf-16-le")
        self.assertEqual(ps, studio_main._WINFSP_PS)
        self.assertIn("-Verb RunAs", ps)
        self.assertIn("exit 1223", ps)


class TestStaticCopyText(unittest.TestCase):
    """⑩ 文案静态：抽屉／使用说明／webdav／清单备注四处同步."""

    def test_frontend_drawer(self):
        # 第 53d 班口径改：前端抽屉只留 WSL2 本地直连说明，rclone/WinFsp 文案不再出现
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn("Tao工作文件夹", html)
        self.assertNotIn("挂盘要用的小组件", html)
        self.assertNotIn("下载并安装 <b>WinFsp</b>", html)

    def test_usage_txt(self):
        txt = USAGE_TXT.read_text(encoding="utf-8")
        self.assertIn("WinFsp 会自动装", txt)
        self.assertIn("winfsp-install.log", txt)

    def test_webdav_instructions(self):
        src = WEBDAV_PY.read_text(encoding="utf-8")
        self.assertIn("一键挂载脚本会自动装", src)

    def test_manifest_note(self):
        data = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
        note = next(m for m in data if m.get("id") == "winfsp")["note"]
        self.assertIn("挂载脚本会自动安装", note)


if __name__ == "__main__":
    unittest.main(verbosity=2)
