#!/usr/bin/env python3
"""v0.25.0 单测·第 43 班线 A：跨席位对话列表、归属记录、单条回看、改名置顶归档（README 四十.12.2、12.3）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——APP_DIR 指临时目录、
会话根目录（transcript.PROJECTS）指临时目录、快照用假数据替身，直接调函数与路由函数。

跑法（容器内）：python3 tests/test_v0250_conversations.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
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

from backend import conversations as cv  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402

S1, S_OLD, S_FT, S_EMPTY, S_SOLO1, S_ARCH = (  # 会话号（假 uuid）
    "11111111-1111-1111-1111-111111111111",
    "22222222-2222-2222-2222-222222222222",
    "33333333-3333-3333-3333-333333333333",
    "44444444-4444-4444-4444-444444444444",
    "55555555-5555-5555-5555-555555555555",
    "66666666-6666-6666-6666-666666666666",
)
TS = "2026-12-08T05:00:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "cap1/footman1": {"role_type": "footman", "engine": "claude", "model": "m", "effort": "max",
                        "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
    "Resident/wiki": {"role_type": "resident", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/resident"},
    "Resident/vnc": {"role_type": "resident", "engine": "claude", "model": "m", "effort": "high",
                     "permission_mode": "acceptEdits", "cwd": "/share/resident"},
}


def _pane(pid, key, label, sid="", status="idle", role_type=""):
    ws = key.split("/")[0] if "/" in key else ""
    return {"pane_id": pid, "seat_key": key, "label": label, "ws_label": ws,
            "agent_session_value": sid, "agent_status": status, "role_type": role_type, "cwd": ""}


def _snap(panes):
    return {"panes": panes}


DEFAULT_PANES = [
    _pane("w1:p2", "cap1/cap1", "cap1", sid=S1, role_type="captain"),
    _pane("w1:p3", "cap1/footman1", "footman1", sid=S_FT, role_type="footman"),
    _pane("w2:p2", "solo1/solo1", "solo1", sid=S_SOLO1),
    _pane("w3:p2", "Resident/wiki", "wiki"),
    _pane("w3:p3", "Resident/vnc", "vnc"),
]


def _rec(rtype, text, ts=TS):
    # user 记录用纯串、assistant 记录用块列表（与真 JSONL 同构，parse_session 才解得出）
    content = text if rtype == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": rtype, "timestamp": ts,
                       "message": {"content": content}}, ensure_ascii=False)


def _rec_tool(ts=TS):
    # assistant 记录带一个 tool_use 块（与真 JSONL 同构）——parse 出一条 role=tool
    return json.dumps({"type": "assistant", "timestamp": ts,
                       "message": {"content": [{"type": "tool_use", "id": "toolu_1",
                                                "name": "Write",
                                                "input": {"file_path": "/share/cap1/通知/关于通知.docx"}}]}},
                      ensure_ascii=False)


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
                  "partners": [{"role": "cap1"}, {"role": "solo1"}, {"role": "wiki"}, {"role": "vnc"}],
                  "features": []}, [])
        self._old_view = cv._snapshot_view
        self.snap = _snap(json.loads(json.dumps(DEFAULT_PANES)))
        cv._snapshot_view = lambda: self.snap
        self._parts = None

    def tearDown(self):
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def parts(self):
        if self._parts is None:
            self._parts = cv.partner_seats()
        return self._parts

    def write_session(self, sid, group, records, mtime=None):
        """group＝工作目录（如 /share/cap1）；records＝JSONL 行。"""
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sid}.jsonl"
        f.write_text("\n".join(records) + "\n", encoding="utf-8")
        if mtime is not None:
            os.utime(f, (mtime, mtime))
        return f

    def sess(self, sid, group, first="第一句话", mtime=None, extra=0):
        recs = [_rec("user", first)]
        for i in range(extra):
            recs.append(_rec("assistant", f"回话{i}"))
        return self.write_session(sid, group, recs, mtime=mtime)

    def store_bytes(self):
        p = cv.path()
        return p.read_bytes() if p.exists() else b""


def _sids(items):
    return [it["session_id"] for it in items]


class TestStore(_Base):
    """存取：空档默认、读写往返、坏文件挪 .bad、上限裁剪。"""

    def test_empty_default_and_path(self):
        self.assertEqual(cv.path(), Path(self._tmp.name) / "data" / "conversations.json")
        self.assertEqual(cv.load(), {"kind": cv.KIND, "schema": 1, "owners": {}, "items": {}})

    def test_roundtrip_and_no_temp_left(self):
        cv.note_session("w1:p2", "cap1/cap1", S1)
        data = cv.load()
        self.assertEqual(data["owners"][S1]["label"], "cap1/cap1")
        self.assertEqual(data["owners"][S1]["pane_id"], "w1:p2")
        left = [x.name for x in cv.path().parent.iterdir()]
        self.assertEqual([x for x in left if x.startswith(".")], [])   # 没有临时文件残留

    def test_corrupt_moved_to_bad_and_api_answers(self):
        cv.path().parent.mkdir(parents=True, exist_ok=True)
        cv.path().write_text("{not json", encoding="utf-8")
        self.assertEqual(cv.load()["owners"], {})
        bad = cv.path().with_name("conversations.json.bad")
        self.assertTrue(bad.exists())
        self.assertEqual(bad.read_text(encoding="utf-8"), "{not json")
        self.assertFalse(cv.path().exists())
        self.sess(S1, "/share/cap1", "还能应答")
        out = cv.list_items(partners=self.parts(), snapshot=self.snap)
        self.assertEqual(_sids(out["items"]), [S1])
        self.assertEqual(out["kind"], cv.KIND)

    def test_evict_least_recently_seen(self):
        old = cv.MAX_RECORDS
        cv.MAX_RECORDS = 3
        try:
            for sid in (S1, S_OLD, S_FT, S_EMPTY):
                self.assertTrue(cv.note_session("w1:p2", "cap1/cap1", sid))
        finally:
            cv.MAX_RECORDS = old
        self.assertEqual(sorted(cv.load()["owners"]), sorted([S_OLD, S_FT, S_EMPTY]))


class TestNote(_Base):
    """归属记录：新对写盘、旧的不写、pane_id 变了 label 没变仍认得出、异常吞掉。"""

    def test_new_pair_written_once(self):
        self.assertTrue(cv.note_session("w1:p2", "cap1/cap1", S1))
        before = self.store_bytes()
        self.assertFalse(cv.note_session("w1:p2", "cap1/cap1", S1))  # 旧的不再写
        self.assertEqual(self.store_bytes(), before)

    def test_scan_once_records_current_sids(self):
        added = cv.scan_once(self.snap)
        self.assertEqual(added, 3)                     # cap1→S1、footman1→S_FT、solo1→S_SOLO1
        owners = cv.load()["owners"]
        self.assertEqual(owners[S1]["label"], "cap1/cap1")
        self.assertEqual(owners[S_FT]["label"], "cap1/footman1")
        self.assertEqual(owners[S_SOLO1]["label"], "solo1/solo1")
        before = self.store_bytes()
        self.assertEqual(cv.scan_once(self.snap), 0)   # 第二遍没有新的
        self.assertEqual(self.store_bytes(), before)

    def test_scan_swallows_errors(self):
        def boom():
            raise RuntimeError("快照炸了")
        cv._snapshot_view = boom
        self.assertEqual(cv.scan_once(), 0)

    def test_label_recognized_after_pane_id_change(self):
        cv.note_session("w1:p2", "cap1/cap1", S_OLD)   # 旧 pane_id 记的
        self.sess(S_OLD, "/share/cap1", "重启前的老会话")
        moved = [dict(p, pane_id="w9:p9") if p["seat_key"] == "cap1/cap1" else p
                 for p in DEFAULT_PANES]                   # 重启后 pane_id 变了、label 没变
        snap2 = _snap(moved)
        items = cv.list_items(partners=self.parts(), snapshot=snap2)["items"]
        row = next(it for it in items if it["session_id"] == S_OLD)
        self.assertEqual(row["seat"]["label"], "cap1/cap1")


class TestList(_Base):
    """列表：归属四步、不列的三种、排序、persist=False 不写盘。"""

    def setUp(self):
        super().setUp()
        self.sess(S1, "/share/cap1", "帮我写一份通知", mtime=1700000100)
        self.sess(S_OLD, "/share/cap1", "更早的老会话", mtime=1700000000)
        self.sess(S_FT, "/share/cap1", "帮手席内部对话", mtime=1700000200)
        self.write_session(S_EMPTY, "/share/cap1", [_rec("assistant", "只有机器话")])
        self.sess(S_SOLO1, "/share/solo1", "哈罗的活", mtime=1700000300)
        self.sess(S_ARCH, "/share/solo1", "要归档的会话", mtime=1700000400)
        cv.update_item(S_ARCH, {"archived": True}, partners=self.parts(), snapshot=self.snap)

    def _list(self, **kw):
        kw.setdefault("partners", self.parts())
        kw.setdefault("snapshot", self.snap)
        return cv.list_items(**kw)["items"]

    def test_current_past_legacy_helper_empty(self):
        items = self._list()
        ids = _sids(items)
        self.assertIn(S1, ids)
        self.assertIn(S_OLD, ids)
        self.assertIn(S_SOLO1, ids)
        self.assertNotIn(S_FT, ids)      # ④ 归到帮手席的不列
        self.assertNotIn(S_EMPTY, ids)   # 第一句取不到文字的不列
        cur = next(it for it in items if it["session_id"] == S1)
        self.assertEqual(cur["state"], "current")
        self.assertEqual(cur["status"], "idle")
        self.assertFalse(cur["legacy"])
        past = next(it for it in items if it["session_id"] == S_OLD)
        self.assertEqual(past["state"], "past")
        self.assertIsNone(past["status"])
        self.assertTrue(past["legacy"])                # ③ 认不出 → 组里第一位伙伴
        self.assertEqual(past["seat"]["label"], "cap1/cap1")
        self.assertEqual(past["seat"]["role"], "cap1")
        self.assertFalse(cur["legacy"])                # ② 当前会话认得出
        # 组内第一位：/share/resident 组里 wiki 排在 vnc 前面
        orphan = "77777777-7777-7777-7777-777777777777"
        f_orphan = self.sess(orphan, "/share/resident", "resident 组的孤儿", mtime=1700000500)
        row = next(it for it in self._list() if it["session_id"] == orphan)
        self.assertEqual(row["seat"]["label"], "Resident/wiki")
        self.assertTrue(row["legacy"])
        f_orphan.unlink()

    def test_archived_hidden_by_default(self):
        ids = _sids(self._list())
        self.assertNotIn(S_ARCH, ids)
        ids_all = _sids(self._list(archived=True))
        self.assertIn(S_ARCH, ids_all)
        self.assertTrue(next(it for it in self._list(archived=True)
                             if it["session_id"] == S_ARCH)["archived"])

    def test_sort_pinned_mtime_archived(self):
        cv.update_item(S_OLD, {"pinned": True}, partners=self.parts(), snapshot=self.snap)
        order = _sids(self._list())
        self.assertEqual(order, [S_OLD, S_SOLO1, S1])   # 置顶 → 最近更新倒序（归档的默认不回）
        order_all = _sids(self._list(archived=True))
        self.assertEqual(order_all, [S_OLD, S_SOLO1, S1, S_ARCH])  # 归档永远最后

    def test_persist_false_writes_nothing(self):
        cv.note_session("w1:p2", "cap1/cap1", S1)  # 先把当前对记好，列表不再有可新增的
        cv.note_session("w2:p2", "solo1/solo1", S_SOLO1)
        before = self.store_bytes()
        cv.list_items(persist=False, partners=self.parts(), snapshot=self.snap)
        self.assertEqual(self.store_bytes(), before)   # persist=False 什么都不写

    def test_list_loads_store_once(self):
        """归属记录齐全时，一次列表期间 load() 恰好一次（attribute 复用调用方传的 owners）。"""
        cv.note_session("w1:p2", "cap1/cap1", S1)   # 归属记录齐全：当前对都已记过
        cv.note_session("w1:p3", "cap1/footman1", S_FT)
        cv.note_session("w2:p2", "solo1/solo1", S_SOLO1)
        real_load = cv.load
        calls = {"n": 0}

        def counting():
            calls["n"] += 1
            return real_load()

        cv.load = counting
        try:
            self._list()
        finally:
            cv.load = real_load
        self.assertEqual(calls["n"], 1)


class TestTitle(_Base):
    """标题：名字优先、第一句兜底、清洗与截断、named 对得上。"""

    def test_name_wins_and_named_flag(self):
        f = self.sess(S1, "/share/cap1", "帮我写一份通知")
        items = cv.list_items(partners=self.parts(), snapshot=self.snap)["items"]
        row = items[0]
        self.assertEqual(row["title"], "帮我写一份通知")
        self.assertFalse(row["named"])
        self.assertEqual(row["first_user"], "帮我写一份通知")
        cv.update_item(S1, {"name": "我的通知"}, partners=self.parts(), snapshot=self.snap)
        row = cv.list_items(partners=self.parts(), snapshot=self.snap)["items"][0]
        self.assertEqual(row["title"], "我的通知")
        self.assertTrue(row["named"])
        f.unlink()

    def test_clean_collapse_truncate(self):
        self.sess(S_OLD, "/share/solo1", "  多行\n文字\t带空格  ", mtime=1700000000)
        row = cv.list_items(partners=self.parts(), snapshot=self.snap)["items"][0]
        self.assertEqual(row["title"], "多行 文字 带空格")
        self.sess(S_SOLO1, "/share/resident", "长" * 100, mtime=1700000500)
        row = cv.list_items(partners=self.parts(), snapshot=self.snap)["items"][0]
        self.assertEqual(row["title"], "长" * 80)
        self.assertEqual(len(row["first_user"]), 80)


class TestRead(_Base):
    """回看：messages 与 read_session_by_id 同一份、truncated、404、files 固定空。"""

    def setUp(self):
        super().setUp()
        self.f1 = self.sess(S1, "/share/cap1", "帮我写一份通知", extra=2)

    def test_read_same_as_transcript(self):
        out = cv.read_item(S1, partners=self.parts(), snapshot=self.snap)
        same = tr.read_session_by_id("", S1)
        self.assertEqual(out["messages"], same["messages"])
        self.assertEqual(out["truncated"], False)
        self.assertEqual(out["files"], [])               # 合班时才接 conversation_files
        self.assertEqual(out["files_source"], "none")
        self.assertEqual(out["state"], "current")
        self.assertEqual(out["seat"]["label"], "cap1/cap1")

    def test_read_files_passthrough_from_line_c(self):
        """接上成果清单（线 C）：changed_files 的返回原样透传，组名＝席位 cwd 末段。

        会话带一条工具动作（12.7 第 4 条起纯聊天不再透传，透传只认调过工具的会话）。
        """
        from backend import conversation_files as cf  # noqa: PLC0415
        self.write_session(S1, "/share/cap1",
                           [_rec("user", "帮我写一份通知"), _rec_tool(),
                            _rec("assistant", "写好了")])
        old = cf.changed_files
        seen = {}

        def fake(group, started, ended, session_file=None):
            seen["args"] = (group, started, ended, session_file)
            return ([{"path": "cap1/通知/关于通知.docx", "change": "A"}], "git")

        cf.changed_files = fake
        try:
            out = cv.read_item(S1, partners=self.parts(), snapshot=self.snap)
        finally:
            cf.changed_files = old
        self.assertEqual(out["files"], [{"path": "cap1/通知/关于通知.docx", "change": "A"}])
        self.assertEqual(out["files_source"], "git")
        group, started, ended, sf = seen["args"]
        self.assertEqual(group, "cap1")
        self.assertIsNotNone(started)
        self.assertIsNotNone(ended)
        self.assertIsNotNone(sf)
        self.assertEqual(Path(sf).name, f"{S1}.jsonl")

    def test_read_files_pure_chat_yields_empty(self):
        """成果口径收口（12.7 第 4 条）：纯聊天（没有一条 role=tool）即使 changed_files 有返回也回空。"""
        from backend import conversation_files as cf  # noqa: PLC0415
        old = cf.changed_files

        def fake(group, started, ended, session_file=None):
            return ([{"path": "cap1/通知/关于通知.docx", "change": "A"}], "git")

        cf.changed_files = fake
        try:
            out = cv.read_item(S1, partners=self.parts(), snapshot=self.snap)  # setUp 的纯聊天会话
        finally:
            cf.changed_files = old
        self.assertEqual(out["files"], [])
        self.assertEqual(out["files_source"], "none")

    def test_read_files_passthrough_with_tool_action(self):
        """成果口径收口（12.7 第 4 条）：有过工具动作的会话，changed_files 的返回原样透传。"""
        from backend import conversation_files as cf  # noqa: PLC0415
        self.write_session(S1, "/share/cap1",
                           [_rec("user", "帮我写一份通知"), _rec_tool(),
                            _rec("assistant", "写好了")])
        old = cf.changed_files

        def fake(group, started, ended, session_file=None):
            return ([{"path": "cap1/通知/关于通知.docx", "change": "A"}], "git")

        cf.changed_files = fake
        try:
            out = cv.read_item(S1, partners=self.parts(), snapshot=self.snap)
        finally:
            cf.changed_files = old
        self.assertEqual(out["files"], [{"path": "cap1/通知/关于通知.docx", "change": "A"}])
        self.assertEqual(out["files_source"], "git")

    def test_read_files_skip_when_seat_not_in_parts(self):
        """归到的席位不在 parts 里（帮手席）：不算成果，changed_files 不该被调。"""
        from backend import conversation_files as cf  # noqa: PLC0415
        self.sess(S_FT, "/share/cap1", "帮手席内部对话")
        old = cf.changed_files

        def forbidden(*a, **k):
            raise AssertionError("席位不在 parts 里时不应调 changed_files")

        cf.changed_files = forbidden
        try:
            out = cv.read_item(S_FT, partners=self.parts(), snapshot=self.snap)
        finally:
            cf.changed_files = old
        self.assertEqual(out["files"], [])
        self.assertEqual(out["files_source"], "none")

    def test_truncated_over_120(self):
        recs = [_rec("user", f"第{i}句话") for i in range(121)]
        f = self.write_session(S_OLD, "/share/solo1", recs)
        out = cv.read_item(S_OLD, partners=self.parts(), snapshot=self.snap)
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["messages"]), tr.MAX_MESSAGES)  # 消息仍是那 120 条一份
        f.unlink()

    def test_missing_404(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.read_item("99999999-9999-9999-9999-999999999999", partners=self.parts())
        self.assertEqual(cm.exception.status_code, 404)

    def test_route_read(self):
        out = studio_main.api_conversation_read(S1)
        self.assertEqual(out["session_id"], S1)
        self.assertEqual(out["title"], "帮我写一份通知")


class TestPatch(_Base):
    """改名／置顶／归档：三种都存住、超长 400、空名回第一句、404。"""

    def setUp(self):
        super().setUp()
        self.sess(S1, "/share/cap1", "帮我写一份通知")

    def test_all_three_persist(self):
        out = cv.update_item(S1, {"name": "改名了", "pinned": True, "archived": True},
                             partners=self.parts(), snapshot=self.snap)
        self.assertTrue(out["named"])
        self.assertTrue(out["pinned"])
        self.assertTrue(out["archived"])
        self.assertEqual(out["title"], "改名了")
        row = cv.load()["items"][S1]
        self.assertEqual(row["name"], "改名了")
        self.assertTrue(row["pinned"])
        self.assertTrue(row["archived"])
        # 归档后默认列表不回、archived=1 回且排最后
        self.assertNotIn(S1, _sids(cv.list_items(partners=self.parts(), snapshot=self.snap)["items"]))
        items = cv.list_items(partners=self.parts(), snapshot=self.snap, archived=True)["items"]
        self.assertEqual(_sids(items), [S1])

    def test_name_too_long_400(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.update_item(S1, {"name": "长" * 81}, partners=self.parts(), snapshot=self.snap)
        self.assertEqual(cm.exception.status_code, 400)

    def test_name_empty_restores_first_user(self):
        cv.update_item(S1, {"name": "临时名"}, partners=self.parts(), snapshot=self.snap)
        out = cv.update_item(S1, {"name": ""}, partners=self.parts(), snapshot=self.snap)
        self.assertFalse(out["named"])
        self.assertEqual(out["title"], "帮我写一份通知")
        self.assertNotIn("name", cv.load()["items"].get(S1, {}))

    def test_bad_types_400(self):
        for patch in ({"pinned": "x"}, {"archived": 1}, {"name": 5}):
            with self.assertRaises(studio_main.HTTPException) as cm:
                cv.update_item(S1, patch, partners=self.parts(), snapshot=self.snap)
            self.assertEqual(cm.exception.status_code, 400, patch)

    def test_missing_404_and_empty_patch(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.update_item("99999999-9999-9999-9999-999999999999", {"name": "x"})
        self.assertEqual(cm.exception.status_code, 404)
        before = self.store_bytes()
        out = cv.update_item(S1, {}, partners=self.parts(), snapshot=self.snap)
        self.assertEqual(self.store_bytes(), before)     # 空补丁不写盘
        self.assertEqual(out["session_id"], S1)

    def test_route_patch(self):
        out = studio_main.api_conversation_patch(S1, studio_main.ConvPatch(name="路由改名"))
        self.assertEqual(out["title"], "路由改名")
        self.assertEqual(cv.load()["items"][S1]["name"], "路由改名")


class TestContract(_Base):
    """契约钉死（12.3）：三条路由响应的键集合逐键一致，少一个多一个都挂。"""

    ITEM_KEYS = {"session_id", "session_short_id", "seat", "title", "first_user", "named",
                 "pinned", "archived", "state", "status", "legacy", "mtime", "mtime_text",
                 "started", "ended"}
    READ_KEYS = {"session_id", "session_short_id", "title", "seat", "legacy", "state",
                 "started", "ended", "truncated", "messages", "files", "files_source",
                 "resume"}

    def setUp(self):
        super().setUp()
        self.sess(S1, "/share/cap1", "帮我写一份通知")
        self.sess(S_OLD, "/share/solo1", "哈罗的活")

    def test_list_shape(self):
        out = studio_main.api_conversations(archived="")
        self.assertEqual(set(out), {"kind", "schema", "items"})
        self.assertEqual(out["kind"], cv.KIND)
        self.assertEqual(out["schema"], 1)
        self.assertEqual(set(out["items"][0]), self.ITEM_KEYS)
        self.assertEqual(set(out["items"][0]["seat"]), {"pane_id", "label", "role"})

    def test_read_shape(self):
        out = studio_main.api_conversation_read(S1)
        self.assertEqual(set(out), self.READ_KEYS)
        self.assertIsInstance(out["messages"], list)

    def test_patch_shape_matches_item(self):
        out = studio_main.api_conversation_patch(S1, studio_main.ConvPatch(pinned=True))
        self.assertEqual(set(out), self.ITEM_KEYS)
        out2 = studio_main.api_conversation_read(S_OLD)
        self.assertEqual(out2["state"], "past")        # 回看响应按契约没有 status 键


if __name__ == "__main__":
    unittest.main(verbosity=2)
