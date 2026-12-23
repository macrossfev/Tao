#!/usr/bin/env python3
"""DEV-TAO-4 钉桩（2026-12-15，工单在途 20261215-003928-921557）。

①停下接口：POST /api/panes/{id}/stop 发 ctrl-c（幂等；shell/stopped 拒绝）。
②受控本地图片接口 /api/images/local：只放 /share 下、只放图片后缀。
③transcript 图片引用提取：markdown 图片写法＋裸 /share 路径 → 气泡 images。
④turn_active 心跳判据：marker 文件在且新鲜 → True。
⑤引擎日志收录诊断包：/app/logs 有日志时 bundle 带引擎日志节。

跑法（容器内或宿主）：python3 -I -B tests/test_v0270_devtao4.py   （标准库 unittest）
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402


def _mk_pane(pid="P1", **over):
    base = {
        "pane_id": pid, "label": "cap1", "ws_label": "cap1",
        "agent_status": "unknown", "agent": None, "seat_key": "cap1/cap1",
    }
    base.update(over)
    return base


class StopEndpoint(unittest.TestCase):
    """① 停下接口：发 Ctrl+C 的守门与幂等。"""

    def setUp(self):
        self.calls = []
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(studio_main, "pane_meta",
                          return_value=_mk_pane(engine="tao", turn_active=True)).start()
        mock.patch.object(studio_main.hc, "send_keys",
                          side_effect=lambda pid, key: self.calls.append((pid, key))).start()
        mock.patch.object(studio_main, "audit", lambda *a, **k: None).start()

    def test_stop_sends_ctrl_c(self):
        out = studio_main._pane_stop_sync("P1")
        self.assertTrue(out["ok"])
        self.assertEqual(self.calls, [("P1", "ctrl+c")])  # herdr 键名加号形（keys 接口同款）
        self.assertTrue(out["turn_active"])

    def test_stop_rejects_shell(self):
        studio_main.pane_meta.return_value = _mk_pane(role_type="shell")
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._pane_stop_sync("P1")
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(self.calls, [], "shell 席不发键")

    def test_stop_rejects_stopped(self):
        studio_main.pane_meta.return_value = _mk_pane(engine="stopped")
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._pane_stop_sync("P1")
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(self.calls, [], "休眠席不发键")


class ImageLocalGuard(unittest.TestCase):
    """② 受控图片出口：/share 下＋图片后缀＋存在，其余一律拒。"""

    def test_rejects_non_share(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._safe_share_image("/etc/passwd.png")
        self.assertEqual(cm.exception.status_code, 403)

    def test_rejects_relative(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._safe_share_image("share/x.png")
        self.assertEqual(cm.exception.status_code, 403)

    def test_rejects_non_image_suffix(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._safe_share_image("/share/cap1/notes.txt")
        self.assertEqual(cm.exception.status_code, 403)

    def test_rejects_missing_file(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._safe_share_image("/share/__nope__/ghost.png")
        self.assertEqual(cm.exception.status_code, 404)

    def test_traversal_blocked(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main._safe_share_image("/share/../etc/passwd.png")
        self.assertEqual(cm.exception.status_code, 403)


class TranscriptImageRefs(unittest.TestCase):
    """③ 消息里的本地图片引用提取。"""

    def test_markdown_and_bare_path(self):
        t = "截图在 ![图](/share/resident/shot/屏幕.png)，还有裸路径 /share/cap1/out.JPEG 看看"
        refs = tr._image_refs(t)
        self.assertEqual([r["path"] for r in refs],
                         ["/share/resident/shot/屏幕.png", "/share/cap1/out.JPEG"])

    def test_non_share_and_non_image_ignored(self):
        self.assertEqual(tr._image_refs("看 /app/data/x.png 和 /root/a.jpg 和 /share/b.txt"), [])
        self.assertEqual(tr._image_refs(""), [])

    def test_dedupe_and_cap(self):
        t = "![a](/share/x/1.png) ![b](/share/x/1.png) /share/x/2.png /share/x/3.png /share/x/4.png /share/x/5.png"
        refs = tr._image_refs(t)
        self.assertEqual(len(refs), 4, "去重保序且上限 4 张")
        self.assertEqual(refs[0]["path"], "/share/x/1.png")

    def test_parse_session_attaches_images(self):
        with tempfile.TemporaryDirectory(prefix="dt4-img-") as td:
            f = Path(td) / "s.jsonl"
            rec = {
                "type": "assistant", "timestamp": "2026-12-15T01:00:00.000Z",
                "message": {"role": "assistant", "model": "m", "usage": {"input_tokens": 1, "output_tokens": 1},
                            "content": [{"type": "text", "text": "截图好了 /share/resident/shot/屏.png"}]},
            }
            f.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
            msgs, _tel, _q = tr.parse_session(f)
            self.assertEqual(msgs[-1]["images"][0]["path"], "/share/resident/shot/屏.png")


class TurnActiveHeartbeat(unittest.TestCase):
    """④ turn_active：marker 文件新鲜→True；无文件/过期→False。"""

    def test_marker_fresh_and_stale(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            seat = "cap1:cap1"
            tag = studio_main.__dict__.get("_nothing", None)
            marker = state / "tao-turn-cap1_cap1.json"
            marker.write_text("{}", encoding="utf-8")
            with mock.patch.object(studio_main, "pane_fg_processes", return_value=[
                    {"name": "tao-agent", "argv": ["tao-agent", "--seat", seat]}]):
                # 真函数读死 /app/runtime/tao-state——把目录换成临时目录来验
                with mock.patch("backend.main.Path", side_effect=lambda p: state if str(p) == "/app/runtime/tao-state" else Path(p)):
                    self.assertTrue(studio_main._tao_turn_active("P1"))
                    os.utime(marker, (time.time() - 3600, time.time() - 3600))
                    self.assertFalse(studio_main._tao_turn_active("P1"), "超 10 分钟的残留文件不算")
            with mock.patch.object(studio_main, "pane_fg_processes", return_value=[]):
                self.assertFalse(studio_main._tao_turn_active("P1"), "进程拿不到→False")


class DebugBundleEngineLogs(unittest.TestCase):
    """⑤ 诊断包收录引擎日志。"""

    def test_bundle_includes_engine_logs(self):
        with tempfile.TemporaryDirectory() as td:
            lf = Path(td) / "tao-agent-cap1_cap1.log"
            lf.write_text('{"event":"turn_start"}\n{"event":"tool_call","tool":"Bash"}\n', encoding="utf-8")
            calls = {"n": 0}
            def fake_reader(path):
                calls["n"] += 1
                return (lf, None, None)
            with mock.patch.object(studio_main.Path, "glob",
                                   side_effect=lambda pattern: [lf] if "tao-agent" in pattern else Path("/app/logs").glob(pattern)), \
                 mock.patch.object(studio_main, "get_snapshot", return_value={"panes": []}):
                resp = studio_main.api_debug_bundle()
            body = resp.body.decode("utf-8")
            self.assertIn("引擎日志", body)
            self.assertIn("tao-agent-cap1_cap1.log", body)
            self.assertIn('"event":"tool_call"', body)
            # 全文过强脱敏（出口唯一）
            self.assertNotIn("sk-live", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
