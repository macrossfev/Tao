#!/usr/bin/env python3
"""v0.27.0 T-UX-3 班单测（J 真机反馈第 3 件）：tao 席位（无 agent_session_value）刚聊的对话标「当前」，不再全部落成历史。

V1  backend/conversations.py：_looks_live_without_session 兜底——会话号认不出时，会话文件是
    所在组目录里最新 *.jsonl 且 LIVE_FALLBACK_S（600s）内还在写 → state='current'、legacy 清掉、
    status 不冒认（None）；claude 席位会话号精确匹配优先、status 照旧来自格子。
V2  frontend/index.html 缓存参数递推 ?v=0.27.0-ux4 ×3；app.js pack.extra_css 同版。

纪律：不发 HTTP、不碰真实数据目录（APP_DIR／PROJECTS／SEATS_PATH 指临时目录、快照假数据），
沿 test_v0250_conversations 口径；跑法（容器内）：python3 tests/test_v0270_ux3.py。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversations as cv  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402

S_OLD = "11111111-1111-1111-1111-111111111111"
S_NEW = "22222222-2222-2222-2222-222222222222"
S_CLAUDE = "33333333-3333-3333-3333-333333333333"
TS = "2026-12-13T09:00:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "tao", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "cap1/footman1": {"role_type": "footman", "engine": "tao", "model": "m", "effort": "max",
                        "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
}


def _pane(pid, key, label, sid="", status="idle", role_type="", cwd=""):
    ws = key.split("/")[0] if "/" in key else ""
    return {"pane_id": pid, "seat_key": key, "label": label, "ws_label": ws,
            "agent_session_value": sid, "agent_status": status, "role_type": role_type, "cwd": cwd}


def _rec(rtype, text, ts=TS):
    content = text if rtype == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": rtype, "timestamp": ts,
                       "message": {"content": content}}, ensure_ascii=False)


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_app = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        self._old_projects = tr.PROJECTS
        tr.PROJECTS = Path(self._tmp.name) / "projects"
        tr.PROJECTS.mkdir()
        self._old_seats_path = studio_main.SEATS_PATH
        studio_main.SEATS_PATH = Path(self._tmp.name) / "data" / "seats.json"
        studio_main.save_seats(json.loads(json.dumps(SEATS)))
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}, {"role": "solo1"}], "features": []}, [])
        self._old_view = cv._snapshot_view
        self.snap = {"panes": [
            _pane("w1:p2", "cap1/cap1", "cap1", role_type="captain", cwd="/share/cap1"),   # tao：无会话号
            _pane("w1:p3", "cap1/footman1", "footman1", role_type="footman", cwd="/share/cap1"),
            _pane("w2:p2", "solo1/solo1", "solo1", sid=S_CLAUDE, cwd="/share/solo1"),                  # claude：有会话号
        ]}
        cv._snapshot_view = lambda: self.snap

    def tearDown(self):
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def write_session(self, sid, group, mtime=None):
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sid}.jsonl"
        f.write_text(_rec("user", "第一句话") + "\n", encoding="utf-8")
        if mtime is not None:
            os.utime(f, (mtime, mtime))
        return f

    def items(self):
        return {it["session_id"]: it for it in
                cv.list_items(snapshot=self.snap)["items"]}


class TestUX3TaoLiveFallback(_Base):
    def test_tao_newest_fresh_is_current(self):
        now = time.time()
        self.write_session(S_OLD, "/share/cap1", mtime=now - 7200)   # 两小时前
        self.write_session(S_NEW, "/share/cap1", mtime=now - 5)      # 刚写（=最新）
        its = self.items()
        self.assertEqual(its[S_NEW]["state"], "current")   # 兜底：最新＋窗口内 → 当前
        self.assertFalse(its[S_NEW]["legacy"])             # 不再标「更早的对话」
        self.assertIsNone(its[S_NEW]["status"])            # 不冒认状态字
        self.assertEqual(its[S_OLD]["state"], "past")      # 旧的照旧是历史

    def test_tao_stale_newest_is_past(self):
        now = time.time()
        self.write_session(S_OLD, "/share/cap1", mtime=now - 7200)   # 目录里最新但早已停写
        its = self.items()
        self.assertEqual(its[S_OLD]["state"], "past")
        self.assertTrue(its[S_OLD]["legacy"])

    def test_claude_exact_match_keeps_priority_and_status(self):
        now = time.time()
        self.write_session(S_CLAUDE, "/share/solo1", mtime=now - 3)     # claude 席当前会话
        self.write_session(S_NEW, "/share/cap1", mtime=now - 30)     # tao 组最新
        its = self.items()
        self.assertEqual(its[S_CLAUDE]["state"], "current")   # 会话号精确匹配优先
        self.assertEqual(its[S_CLAUDE]["status"], "idle")     # status 照旧来自格子（非兜底）
        self.assertEqual(its[S_NEW]["state"], "current")      # tao 组兜底照常生效

    def test_session_aware_group_keeps_exact_matching(self):
        # claude 组（该组席位有会话号）里没匹配上的新鲜文件不兜底——信精确匹配（契约测试的口径）
        now = time.time()
        self.write_session(S_OLD, "/share/solo1", mtime=now - 1)   # solo1 格子会话号是 S_CLAUDE，不认它
        its = self.items()
        self.assertEqual(its[S_OLD]["state"], "past")
        self.assertTrue(its[S_OLD]["legacy"])

    def test_fallback_helpers(self):
        self.assertFalse(cv._looks_live_without_session(None))
        f = self.write_session(S_NEW, "/share/cap1")
        self.assertTrue(cv._looks_live_without_session(f, self.snap["panes"]))
        os.utime(f, (time.time() - 3600, time.time() - 3600))
        self.assertFalse(cv._looks_live_without_session(f, self.snap["panes"]))
        # 组里有会话号的席位（solo1@/share/solo1）→ /share/solo1 组不兜底
        g = self.write_session(S_OLD, "/share/solo1")
        self.assertFalse(cv._looks_live_without_session(g, self.snap["panes"]))


class TestUX3CacheVersion(unittest.TestCase):
    def test_index_cache_params_ux3(self):
        html = (BACKEND.parent / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做改 app.js 渲染点，再升缓存参数；旧 devtao7）
        self.assertEqual(html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(html.count("?v=0.29.3-ux4"), 1)   # screen.js 本班未动，仍在 ux4
        app = (BACKEND.parent / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", app)


if __name__ == "__main__":
    unittest.main()
