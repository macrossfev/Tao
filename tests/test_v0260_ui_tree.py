#!/usr/bin/env python3
"""v0.26.x 单测·统一左栏树班：only_seat 过滤、partners_with 追加在末尾、四条路由（README 四十.26.2、26.7）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——APP_DIR 指临时目录、
会话根目录（transcript.PROJECTS）指临时目录、快照用假数据替身、成果清单通道用替身，
直接调函数与路由函数。

跑法（容器内）：python3 tests/test_v0260_ui_tree.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversation_files as cf  # noqa: E402
from backend import conversations as cv  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402
from fastapi import HTTPException  # noqa: E402

S_FT1 = "77777777-7777-7777-7777-777777777701"   # 归 footman1（owners 记了）
S_OLD = "77777777-7777-7777-7777-777777777702"   # 同目录、认不出归属
S_X = "77777777-7777-7777-7777-777777777703"     # 没有显示伙伴的组里、认不出归属
S_SOLO1 = "77777777-7777-7777-7777-777777777704"  # solo1 名下（对照组）
TS = "2026-12-08T05:00:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "cap1/footman1": {"role_type": "footman", "engine": "claude", "model": "m", "effort": "max",
                        "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
    "Solo/shellbox": {"role_type": "shell", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/shellbox"},
}


def _pane(pid, key, label, sid="", role_type=""):
    ws = key.split("/")[0] if "/" in key else ""
    return {"pane_id": pid, "seat_key": key, "label": label, "ws_label": ws,
            "agent_session_value": sid, "agent_status": "idle", "role_type": role_type, "cwd": ""}


PANES = [
    _pane("w1:p2", "cap1/cap1", "cap1", role_type="captain"),
    _pane("w1:p3", "cap1/footman1", "footman1", role_type="footman"),
    _pane("w2:p2", "solo1/solo1", "solo1"),
    _pane("w9:p9", "Solo/shellbox", "shellbox", role_type="shell"),
]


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
        self.save_seats(SEATS)
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}, {"role": "solo1"}], "features": []}, [])
        self._old_view = cv._snapshot_view
        self.snap = {"panes": json.loads(json.dumps(PANES))}
        cv._snapshot_view = lambda: self.snap
        self._old_cf = cf.changed_files
        cf.changed_files = lambda *a, **k: ([], "none")

    def tearDown(self):
        cf.changed_files = self._old_cf
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def save_seats(self, seats):
        studio_main.save_seats(json.loads(json.dumps(seats)))

    def sess(self, sid, group, mtime):
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sid}.jsonl"
        f.write_text(_rec("user", "第一句话") + "\n", encoding="utf-8")
        os.utime(f, (mtime, mtime))


def _sids(res):
    return [it["session_id"] for it in res["items"]]


class TestOnlySeat(_Base):
    """26.7 后端第 1 条：only_seat 只回归到这位帮手；同目录认不出归属的旧会话不回。"""

    def test_list_only_helper(self):
        cv.note_session("w1:p3", "cap1/footman1", S_FT1)
        self.sess(S_FT1, "/share/cap1", 3000)
        self.sess(S_OLD, "/share/cap1", 1000)
        res = cv.list_items(partners=cv.partners_with("w1:p3"), archived=False,
                            only_seat="w1:p3", persist=False)
        self.assertEqual(_sids(res), [S_FT1])
        self.assertEqual(res["items"][0]["seat"]["label"], "cap1/footman1")

    def test_read_keeps_first_partner(self):
        """路由层同一条：pane=<帮手格> 读认不出归属的旧会话，seat 是组内第一位显示中的
        伙伴（钉住 A2 把非伙伴席位追加在末尾）；不带 pane 时照旧也归第一位伙伴。"""
        cv.note_session("w1:p3", "cap1/footman1", S_FT1)
        self.sess(S_OLD, "/share/cap1", 1000)
        out = studio_main.api_conversation_read(S_OLD, pane="w1:p3")
        self.assertEqual(out["seat"]["label"], "cap1/cap1")
        self.assertTrue(out["legacy"])
        out0 = studio_main.api_conversation_read(S_OLD)
        self.assertEqual(out0["seat"]["label"], "cap1/cap1")


class TestNoPartnerGroup(_Base):
    """26.7 后端第 2 条：一组里一位显示中的伙伴都没有——认不出归属的旧会话归到这一组
    在清单里的第一位（这时可以是帮手）、标 legacy；only_seat 是别席时不回。"""

    def setUp(self):
        super().setUp()
        seats = json.loads(json.dumps(SEATS))
        seats["cap1/footman1"]["cwd"] = "/share/solo-x"
        self.save_seats(seats)

    def test_unowned_goes_to_helper(self):
        self.sess(S_X, "/share/solo-x", 1500)
        res = cv.list_items(partners=cv.partners_with("w1:p3"), archived=False,
                            only_seat="w1:p3", persist=False)
        self.assertEqual(_sids(res), [S_X])
        self.assertTrue(res["items"][0]["legacy"])

    def test_other_seat_filters_it_out(self):
        self.sess(S_X, "/share/solo-x", 1500)
        res = cv.list_items(partners=cv.partners_with("w1:p2"), archived=False,
                            only_seat="w1:p2", persist=False)
        self.assertNotIn(S_X, _sids(res))


class TestUnchangedWithoutSeat(_Base):
    """26.7 后端第 3 条：不带 only_seat 时回包与改动前相同。
    「改前」＝HEAD 版 conversations.py 在同一场现场上的回包（本班已对拍：全量 JSON
    相同，留底 work 目录 old_run 输出）；这里钉住当时的结果。"""

    GOLD = [(S_SOLO1, "solo1/solo1", True, "past", 2000),
            (S_OLD, "cap1/cap1", True, "past", 1000)]

    def test_default_list_matches_pre_change(self):
        cv.note_session("w1:p3", "cap1/footman1", S_FT1)
        self.sess(S_FT1, "/share/cap1", 3000)
        self.sess(S_OLD, "/share/cap1", 1000)
        self.sess(S_SOLO1, "/share/solo1", 2000)
        res = cv.list_items(partners=cv.partner_seats(), archived=False, persist=False)
        got = [(it["session_id"], it["seat"]["label"], it["legacy"], it["state"], it["mtime"])
               for it in res["items"]]
        self.assertEqual(got, self.GOLD)      # 帮手名下的 S_FT1 不进默认清单（P5 口径不变）
        a = cv.list_items(partners=cv.partner_seats(), archived=False, persist=False)
        b = cv.list_items(partners=cv.partner_seats(), archived=False, persist=False, only_seat=None)
        self.assertEqual(json.dumps(a, ensure_ascii=False, sort_keys=True),
                         json.dumps(b, ensure_ascii=False, sort_keys=True))


class TestRoutes(_Base):
    """26.7 后端第 4 条：列表路由 seat 三态与单条路由 pane。"""

    def test_list_seat_filters(self):
        cv.note_session("w1:p3", "cap1/footman1", S_FT1)
        self.sess(S_FT1, "/share/cap1", 3000)
        self.sess(S_OLD, "/share/cap1", 1000)
        out = studio_main.api_conversations(archived="1", seat="w1:p3")
        self.assertEqual(_sids(out), [S_FT1])

    def test_list_seat_unknown_404(self):
        with self.assertRaises(HTTPException) as cm:
            studio_main.api_conversations(archived="1", seat="zz:99")
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(cm.exception.detail, "这个席位不在了")

    def test_list_seat_shell_404(self):
        with self.assertRaises(HTTPException) as cm:
            studio_main.api_conversations(archived="1", seat="w9:p9")
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(cm.exception.detail, "终端席位没有对话")

    def test_read_pane_selects_seat(self):
        cv.note_session("w1:p3", "cap1/footman1", S_FT1)
        self.sess(S_FT1, "/share/cap1", 3000)
        out = studio_main.api_conversation_read(S_FT1, pane="w1:p3")
        self.assertEqual(out["seat"]["label"], "cap1/footman1")
        out0 = studio_main.api_conversation_read(S_FT1)
        self.assertEqual(out0["seat"], {"pane_id": "", "label": "", "role": ""})


FRONT = BACKEND.parent / "frontend"


class TestFrontendSource(unittest.TestCase):
    """前端静态断言（四十.26.7 前端；照 test_v0250_ui_config.TestFrontendSource 的写法）."""

    def _js(self):
        return (FRONT / "app.js").read_text(encoding="utf-8")

    def _css(self):
        return (FRONT / "styles.css").read_text(encoding="utf-8")

    def test_dead_code_gone(self):
        js = self._js()
        self.assertNotIn("railFootHtml", js)
        self.assertNotIn("renderPartners", js)
        self.assertNotIn(".ui-rail-foot", js)
        self.assertNotIn(".ui-rail-foot", self._css())
        # 第 53a 班：席位行与组员条整层删——seatRowHtml／renderStageHelpersBar／组员条标记不再出现
        self.assertNotIn("seatRowHtml", js)
        self.assertNotIn("renderStageHelpersBar", js)
        self.assertNotIn("fromHelpersBar", js)

    def test_unified_renderer(self):
        """renderRail 与专业模式的 renderTree 落到同一个渲染函数：renderTree 两个定义体都只调 renderRail。"""
        js = self._js()
        self.assertIn("function renderTree() {\n    return renderRail();\n  }", js)
        self.assertIn("renderTree = function () { return _ui43RenderTree(); };", js)
        # renderRail 画同一棵树：小标题、树的容器与卡块都在这一个渲染函数里
        # （第 53a 班两层化：中间席位行整层删，ui-tree-seat 不再出现在 app.js）
        for s in ("队伍与对话", "ui-tree-ws", "ui-tree-kids", "ui-tree-convs"):
            self.assertIn(s, js)

    def test_load_history_uses_seat(self):
        js = self._js()
        self.assertIn("/api/conversations?archived=1&seat=", js)

    def test_tree_marks_present(self):
        js = self._js()
        for s in ("data-ui-tw", "aria-expanded"):   # 第 53a 班：展开钮只剩 ws 一层（data-ui-tw="ws:…"）
            self.assertIn(s, js)

    def test_css_old_rules_gone(self):
        css = self._css()
        self.assertNotIn(".ui-rail-foot", css)
        self.assertNotIn('body[data-mode="pro"] #ui-conv-list', css)   # 「专业模式藏 #ui-conv-list」那条已删


if __name__ == "__main__":
    unittest.main()
