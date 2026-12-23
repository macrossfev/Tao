#!/usr/bin/env python3
"""ANCHOR-1 班单测（量尺会话锚，2026-12-18）：自研席位（tao 引擎，herdr 恒不报 agent_session_value）
的「当前会话号」改由快照新键 self_session_id（自研会话锚）给出，发话、接着聊、列表都认它。

A  backend/transcript.py：tao_current_session_id——argv 文件沿清场轮换链走到当前会话文件、取文件名；
   文件没建也回得出号；短缓存按「目录改动时间」失效（第 01～09 条）。
B  backend/main.py：pane_telemetry 给自研席位补 self_session_id（claude 席位没有这个键）；
   pane_session_id／_session_value「herdr 有就用、没有用锚」；带附件发话挪进「日期-会话短号」；
   清屏后等锚换号；/api/panes/<格>/sessions 的 current_session（第 10～17 条）。
C  backend/conversations.py：接着聊——当前对话按锚认（already: true、不动席位）；自研席位的旧对话
   也接得上（ENG-3 起走重拉、等锚换成旧号；ANCHOR-1 那支 409 unsupported_engine 已删）；列表——
   当前对话按锚认（state／status／legacy）、
   旧对话不再被「最新且在写」的兜底拉回当前（对话量尺 C12 的根）、帮手席的对话不进列表（C6 的根）、
   行上状态跟着席位走（C4 的根）；拿不到锚时兜底照旧；归属记录认锚（第 18～30 条）。
D  frontend：页面不再有「自研引擎接不上」那句词；app.js 缓存参数升到 eng3（第 31～32 条）。

纪律：不发 HTTP、不碰真实数据目录（APP_DIR／PROJECTS／SEATS_PATH／审计、暂存与上传目录指临时目录、快照假数据），
沿 test_v0270_ux3 与 test_v0250_uploads 口径；跑法（容器内）：python3 tests/test_v0290_anchor.py。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversations as cv  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402
from backend import uploads  # noqa: E402

S_OLD = "11111111-1111-1111-1111-111111111111"
S_NEW = "22222222-2222-2222-2222-222222222222"
S_HELP = "33333333-3333-3333-3333-333333333333"
S_CLAUDE = "44444444-4444-4444-4444-444444444444"
S_TAO = "55555555-5555-5555-5555-555555555555"
S_TAO2 = "66666666-6666-6666-6666-666666666666"
S_OTHER = "77777777-7777-7777-7777-777777777777"
S_CAP = "99999999-9999-9999-9999-999999999999"
STAR_OLD = "zzzz9999-0000-0000-0000-000000000000"
STAR_NEW = "aaaa1111-0000-0000-0000-000000000000"
TS = "2026-12-18T01:00:00Z"
PANE1 = "P1"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "tao", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "cap1/footman1": {"role_type": "footman", "engine": "tao", "model": "m", "effort": "max",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "tao", "model": "m", "effort": "high",
                    "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
    "solo2/solo2": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                    "permission_mode": "acceptEdits", "cwd": "/share/solo2"},
}


def _pane(pid, key, label, sid="", anchor="", status="idle", role_type="", cwd="", engine="tao"):
    ws = key.split("/")[0] if "/" in key else ""
    p = {"pane_id": pid, "seat_key": key, "label": label, "ws_label": ws, "agent": None,
         "agent_session_value": sid, "agent_status": status, "role_type": role_type,
         "cwd": cwd, "engine": engine}
    if anchor:
        p["self_session_id"] = anchor
    return p


# 队长 cap1 与帮手 footman1 同一个工作目录；solo1 自研、solo2 原版 claude
SNAP_PANES = [
    _pane("w1:p2", "cap1/cap1", "cap1", anchor=S_CAP, role_type="captain", cwd="/share/cap1"),
    _pane("w1:p3", "cap1/footman1", "footman1", anchor=S_HELP, role_type="footman", cwd="/share/cap1"),
    _pane("w2:p2", "solo1/solo1", "solo1", anchor=S_NEW, role_type="solo", cwd="/share/solo1"),
    _pane("w3:p2", "solo2/solo2", "solo2", sid=S_CLAUDE, role_type="solo", cwd="/share/solo2", engine="claude"),
]


def _rec(rtype, text, ts=TS):
    content = text if rtype == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": rtype, "timestamp": ts,
                       "message": {"content": content}}, ensure_ascii=False)


def _clear_rec(prev, ts):
    return json.dumps({"type": "clear", "timestamp": ts, "reason": "user /clear",
                       "prev_file": str(prev), "new_file": "x"}, ensure_ascii=False)


class _Base(unittest.TestCase):
    def setUp(self):
        self._patches = []
        self._old_app = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        self._old = {}
        for mod, name, val in (
                (tr, "PROJECTS", Path(self._tmp.name) / "projects"),
                (studio_main, "SEATS_PATH", Path(self._tmp.name) / "data" / "seats.json"),
                (studio_main, "AUDIT_PATH", Path(self._tmp.name) / "data" / "audit.jsonl"),
                (uploads, "AUDIT_PATH", Path(self._tmp.name) / "data" / "audit.jsonl"),
                (uploads, "STAGE_DIR", Path(self._tmp.name) / "data" / "uploads"),
                (uploads, "SHARE_UPLOAD_DIR", Path(self._tmp.name) / "share" / "上传")):
            self._old[(mod, name)] = getattr(mod, name)
            setattr(mod, name, val)
        tr.PROJECTS.mkdir()
        studio_main.save_seats(json.loads(json.dumps(SEATS)))
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}, {"role": "solo1"}, {"role": "solo2"}], "features": []}, [])
        self._old_view = cv._snapshot_view
        self.snap = {"panes": [dict(p) for p in SNAP_PANES]}
        cv._snapshot_view = lambda: self.snap

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        cv._snapshot_view = self._old_view
        for (mod, name), val in self._old.items():
            setattr(mod, name, val)
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def patch(self, *targets, **kwargs):
        p = mock.patch.object(*targets, **kwargs)
        p.start()
        self._patches.append(p)
        return p


# ================================================================ A：锚函数

class TestAAnchorFunction(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.d = Path(td.name) / "proj"
        self.d.mkdir()
        self._old_cache = tr._TAO_CUR_CACHE
        tr._TAO_CUR_CACHE = {}
        self.addCleanup(self._restore)

    def _restore(self):
        tr._TAO_CUR_CACHE = self._old_cache

    def _file(self, name, lines):
        f = self.d / ("%s.jsonl" % name)
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f

    def _bump_dir(self):
        """目录改动时间往前拨 1 秒（文件系统的时间粒度粗时也保证「变了」）。"""
        t = os.stat(self.d).st_mtime_ns + 1_000_000_000
        os.utime(self.d, ns=(t, t))

    def test_01_fresh_seat_file_not_created_returns_argv_stem(self):
        self.assertEqual(tr.tao_current_session_id(str(self.d / ("%s.jsonl" % S_TAO))), S_TAO)

    def test_02_empty_argv_returns_empty(self):
        self.assertEqual(tr.tao_current_session_id(""), "")
        self.assertEqual(tr.tao_current_session_id(None), "")
        self.assertEqual(tr.tao_current_session_id("   "), "")

    def test_03_linear_chain_walks_to_latest(self):
        f0 = self._file(S_TAO, [_rec("user", "第一句")])
        f1 = self._file(S_TAO2, [_clear_rec(f0, "2026-12-18T01:00:00Z"), _rec("user", "第二句")])
        self._file(S_OTHER, [_clear_rec(f1, "2026-12-18T01:01:00Z"), _rec("user", "第三句")])
        self.assertEqual(tr.tao_current_session_id(str(f0)), S_OTHER)

    def test_04_star_takes_newest_clear_time_not_name(self):
        f0 = self._file(S_TAO, [_rec("user", "根")])
        # 文件名靠后的那个清场更早：不能按名字挑
        self._file(STAR_OLD, [_clear_rec(f0, "2026-12-18T01:00:00Z")])
        self._file(STAR_NEW, [_clear_rec(f0, "2026-12-18T02:00:00Z")])
        self.assertEqual(tr.tao_current_session_id(str(f0)), STAR_NEW)

    def test_05_other_seat_files_in_same_dir_not_followed(self):
        f0 = self._file(S_TAO, [_rec("user", "这一席的第一句")])
        other = self._file(S_OTHER, [_rec("user", "别的席位的第一句")])
        self._file(S_HELP, [_clear_rec(other, "2026-12-18T01:05:00Z")])   # 后继指回的是别的席位的文件
        self.assertEqual(tr.tao_current_session_id(str(f0)), S_TAO)
        self.assertEqual(tr.tao_current_session_id(str(other)), S_HELP)

    def test_06_cache_refreshes_when_dir_changes(self):
        f0 = self._file(S_TAO, [_rec("user", "第一句")])
        self.assertEqual(tr.tao_current_session_id(str(f0)), S_TAO)
        self._file(S_TAO2, [_clear_rec(f0, "2026-12-18T01:00:00Z")])   # 清场：目录里新建了一个文件
        self._bump_dir()
        self.assertEqual(tr.tao_current_session_id(str(f0)), S_TAO2)

    def test_07_second_call_within_ttl_serves_cache(self):
        f0 = self._file(S_TAO, [_rec("user", "第一句")])
        self.assertEqual(tr.tao_current_session_id(str(f0)), S_TAO)
        # 目录没变、还在缓存期内：就算链函数这回回别的，也该回缓存里那份（不再扫目录）
        with mock.patch.object(tr, "tao_chain_current", lambda p: self.d / ("%s.jsonl" % S_OTHER)):
            self.assertEqual(tr.tao_current_session_id(str(f0)), S_TAO)

    def test_08_cache_keeps_one_entry_per_dir(self):
        x = self.d / ("%s.jsonl" % S_TAO)
        y = self.d / ("%s.jsonl" % S_TAO2)
        self.assertEqual(tr.tao_current_session_id(str(x)), S_TAO)
        self.assertEqual(tr.tao_current_session_id(str(y)), S_TAO2)   # 同一目录换了 argv 文件（席位重拉）
        self.assertEqual(list(tr._TAO_CUR_CACHE), [str(y)])

    def test_09_argv_dir_missing_returns_empty(self):
        self.assertEqual(tr.tao_current_session_id(str(self.d / "no-such-dir" / ("%s.jsonl" % S_TAO))), "")


# ================================================================ B：快照、发话、sessions

class TestBMainAnchor(_Base):
    def test_10_telemetry_tao_seat_gets_anchor_key(self):
        argv = Path(self._tmp.name) / "sess" / ("%s.jsonl" % S_TAO)
        argv.parent.mkdir()   # 席位会话目录在（引擎一启动就建）；文件本身懒创建、可以还没有
        self.patch(studio_main, "pane_fg_engine", lambda pid: "tao")
        self.patch(studio_main, "_tao_argv_session_file", lambda pid: str(argv))
        self.patch(studio_main, "_tao_turn_active", lambda pid: False)
        pane = {"pane_id": PANE1, "agent_session_value": "", "agent": None, "agent_status": "idle"}
        out = studio_main.pane_telemetry(pane, {"engine": "tao", "role_type": "solo", "model": "m", "effort": "high"})
        self.assertEqual(out["engine"], "tao")
        self.assertEqual(out["self_session_id"], S_TAO)

    def test_11_telemetry_claude_seat_has_no_anchor_key(self):
        def boom(pid):
            raise AssertionError("claude 席位不该去取自研会话锚")

        self.patch(studio_main, "pane_fg_engine", lambda pid: "claude")
        self.patch(studio_main, "_tao_argv_session_file", boom)
        pane = {"pane_id": PANE1, "agent_session_value": S_CLAUDE, "agent": "claude", "agent_status": "idle"}
        out = studio_main.pane_telemetry(pane, {"engine": "claude", "role_type": "solo", "model": "m", "effort": "high"})
        self.assertEqual(out["engine"], "claude")
        self.assertNotIn("self_session_id", out)
        self.assertEqual(out["session_short_id"], S_CLAUDE[:8])

    def test_12_pane_session_id_prefers_herdr_then_anchor(self):
        f = studio_main.pane_session_id
        self.assertEqual(f({"agent_session_value": S_CLAUDE, "self_session_id": S_TAO}), S_CLAUDE)
        self.assertEqual(f({"agent_session_value": "", "self_session_id": S_TAO}), S_TAO)
        self.assertEqual(f({"agent_session_value": {"value": S_CLAUDE}}), S_CLAUDE)
        self.assertEqual(f({"agent_session_value": None, "self_session_id": "  %s " % S_TAO}), S_TAO)
        self.assertEqual(f({}), "")
        self.assertEqual(f(None), "")

    def test_13_snapshot_tao_seat_gets_anchor_and_herdr_value_stays_empty(self):
        argv = Path(self._tmp.name) / "sess" / ("%s.jsonl" % S_TAO)
        argv.parent.mkdir()   # 席位会话目录在（引擎一启动就建）；文件本身懒创建、可以还没有
        fg = [{"name": "tao-agent", "pid": 9, "argv": ["/usr/local/bin/tao-agent", "--session-file", str(argv)]}]
        raw = {"version": 1, "protocol": 1,
               "workspaces": [{"workspace_id": "w2", "label": "solo1", "number": 2, "tab_count": 1,
                               "pane_count": 1, "agent_status": "unknown", "focused": False}],
               "tabs": [], "panes": [
                   {"pane_id": "w2:p2", "tab_id": "t1", "workspace_id": "w2", "label": "solo1",
                    "agent_status": "idle", "agent": None, "agent_session": None, "cwd": "/share/solo1"}]}
        self.patch(studio_main, "ws_meta_of", lambda wl, panes: {})
        self.patch(studio_main, "pane_fg_processes", lambda pid: list(fg))
        self.patch(studio_main, "_tao_turn_active", lambda pid: False)
        for name in ("_fg_proc_cache", "_tao_argv_cache"):
            getattr(studio_main, name).clear()
        tr._TAO_CUR_CACHE.clear()
        p = studio_main.norm_snapshot(raw)["panes"][0]
        self.assertEqual(p["engine"], "tao")
        self.assertEqual(p["agent_session_value"], "")      # 不覆盖：仍是「herdr 没给」
        self.assertEqual(p["self_session_id"], S_TAO)
        self.assertEqual(studio_main.pane_session_id(p), S_TAO)
        self.assertEqual(studio_main._session_value(p), S_TAO)

    def _stage(self, name="a.txt"):
        out = uploads.stage(PANE1, "附件内容".encode("utf-8"), name)
        self.assertTrue(out["ok"])
        return out["upload"]["id"]

    def _wire_prompt(self, pane_state):
        sent = {"text": [], "keys": []}
        self.patch(studio_main, "pane_meta", lambda pid: dict(pane_state(pid)) if callable(pane_state) else dict(pane_state))

        async def awake(_meta):
            return {"awoke": False}

        async def entered(pid, text):
            return 0, False

        self.patch(studio_main, "_ensure_awake", awake)
        self.patch(studio_main, "_ensure_entered", entered)
        self.patch(studio_main.hc, "send_text", lambda pid, t: sent["text"].append(t))
        self.patch(studio_main.hc, "send_keys", lambda pid, *ks: sent["keys"].extend(ks))
        return sent

    def test_14_prompt_with_attachment_on_tao_seat_moves_into_anchor_dir(self):
        uid = self._stage()
        self._wire_prompt({"pane_id": PANE1, "engine": "tao", "agent_session_value": "",
                           "self_session_id": S_TAO, "agent_status": "idle"})
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="看看附件", attachments=[uid])))
        want = uploads.SHARE_UPLOAD_DIR / ("%s-%s" % (time.strftime("%Y%m%d"), S_TAO[:8])) / "a.txt"
        self.assertEqual(out["attachments"][0]["path"], str(want))   # 不再是「日期-新对话」
        self.assertEqual(want.read_bytes(), "附件内容".encode("utf-8"))

    def test_15_prompt_clear_first_waits_anchor_change_on_tao_seat(self):
        uid = self._stage()
        state = {"n": 0}

        def meta_fake(pid):
            state["n"] += 1
            return {"pane_id": PANE1, "engine": "tao", "agent_session_value": "", "agent_status": "idle",
                    "self_session_id": S_TAO if state["n"] <= 2 else S_TAO2}   # 入口那次、头一回轮询还是旧号，第二回才换

        sent = self._wire_prompt(meta_fake)
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="新对话看附件", clear_first=True, attachments=[uid])))
        want = uploads.SHARE_UPLOAD_DIR / ("%s-%s" % (time.strftime("%Y%m%d"), S_TAO2[:8])) / "a.txt"
        self.assertEqual(out["attachments"][0]["path"], str(want))   # 挪进清场后那场对话的目录
        self.assertEqual(sent["text"][0], "/clear")

    def test_16_prompt_on_claude_seat_keeps_herdr_session_dir(self):
        uid = self._stage()
        self._wire_prompt({"pane_id": PANE1, "engine": "claude", "agent_session_value": S_CLAUDE,
                           "self_session_id": S_TAO, "agent_status": "idle"})
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="看看附件", attachments=[uid])))
        want = uploads.SHARE_UPLOAD_DIR / ("%s-%s" % (time.strftime("%Y%m%d"), S_CLAUDE[:8])) / "a.txt"
        self.assertEqual(out["attachments"][0]["path"], str(want))   # herdr 给的会话号优先

    def test_17_sessions_endpoint_current_session_uses_anchor(self):
        tao = {"pane_id": PANE1, "engine": "tao", "agent_session_value": "", "self_session_id": S_TAO,
               "cwd": "/share/solo1"}
        claude = {"pane_id": PANE1, "engine": "claude", "agent_session_value": S_CLAUDE, "cwd": "/share/solo2"}
        self.patch(studio_main.tr, "list_sessions", lambda cwd: [])
        self.patch(studio_main, "pane_meta", lambda pid: dict(tao))
        self.assertEqual(studio_main.api_pane_sessions(PANE1)["current_session"], S_TAO)
        self.patch(studio_main, "pane_meta", lambda pid: dict(claude))
        self.assertEqual(studio_main.api_pane_sessions(PANE1)["current_session"], S_CLAUDE)


# ================================================================ C：接着聊、列表、归属

class TestCConversationsAnchor(_Base):
    SOLO = {"pane_id": "w2:p2", "label": "solo1/solo1", "role": "solo1"}
    CLAUDE = {"pane_id": "w3:p2", "label": "solo2/solo2", "role": "solo2"}

    def _write(self, sid, group, mtime=None, text="第一句话"):
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        f = d / ("%s.jsonl" % sid)
        f.write_text(_rec("user", text) + "\n", encoding="utf-8")
        if mtime is not None:
            os.utime(f, (mtime, mtime))
        return f

    def _set_status(self, pid, status):
        for p in self.snap["panes"]:
            if p["pane_id"] == pid:
                p["agent_status"] = status

    def _items(self):
        return {it["session_id"]: it for it in cv.list_items(snapshot=self.snap)["items"]}

    def _audit(self):
        p = studio_main.AUDIT_PATH
        if not p.is_file():
            return []
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def _guard_engine(self):
        """替身：退出重拉、存席位配置、等待、唤醒快照——对当前对话点「接着聊」一样都不许碰。"""
        calls = {"exit": [], "save_seats": [], "sleep": 0}

        def fake_exit(pane_id, cmd):
            calls["exit"].append((pane_id, cmd))
            return True

        def fake_sleep(*_a):
            calls["sleep"] += 1
            raise AssertionError("当前对话不该等")

        self.patch(studio_main, "_exit_and_run", fake_exit)
        self.patch(studio_main, "save_seats", lambda seats: calls["save_seats"].append(seats))
        self.patch(studio_main.llm_launcher, "effective_model", lambda m: m)
        self.patch(cv.time, "sleep", fake_sleep)
        self.patch(studio_main, "get_snapshot", lambda force=False: {})
        return calls

    def test_18_resume_of_current_by_anchor(self):
        self.assertEqual(cv.resume_of(S_NEW, self.SOLO, self.snap), {"ok": False, "reason": "current"})

    def test_19_resume_of_old_on_tao_seat_is_ok(self):
        # ENG-3：自研席位的旧对话接得上（ANCHOR-1 时这里回 unsupported_engine）
        self.assertEqual(cv.resume_of(S_OLD, self.SOLO, self.snap), {"ok": True, "reason": ""})

    def test_20_resume_of_busy_tao_seat_is_busy(self):
        self.assertEqual(cv.resume_of(S_OLD, self.SOLO, self.snap), {"ok": True, "reason": ""})
        self._set_status("w2:p2", "working")
        self.assertEqual(cv.resume_of(S_OLD, self.SOLO, self.snap), {"ok": False, "reason": "busy"})

    def test_21_resume_of_claude_seat_unchanged(self):
        self.assertEqual(cv.resume_of(S_CLAUDE, self.CLAUDE, self.snap), {"ok": False, "reason": "current"})
        self.assertEqual(cv.resume_of(S_OLD, self.CLAUDE, self.snap), {"ok": True, "reason": ""})
        self._set_status("w3:p2", "working")
        self.assertEqual(cv.resume_of(S_OLD, self.CLAUDE, self.snap), {"ok": False, "reason": "busy"})
        self._set_status("w3:p2", "idle")
        gone = {"pane_id": "w9:p9", "label": "solo9/solo9", "role": "solo9"}
        self.assertEqual(cv.resume_of(S_OLD, gone, self.snap), {"ok": False, "reason": "no_seat"})

    def test_22_resume_sync_current_returns_already_without_touching_seat(self):
        self._write(S_NEW, "/share/solo1")
        calls = self._guard_engine()
        out = cv.resume_conversation_sync(S_NEW, snapshot=self.snap)
        self.assertEqual(out, {"ok": True, "already": True, "session_id": S_NEW,
                               "pane_id": "w2:p2", "state": "current"})
        self.assertEqual(calls["exit"], [])
        row = [a for a in self._audit() if a.get("action") == "conversation.resume"][-1]
        self.assertEqual((row["detail"]["ok"], row["detail"]["reason"]), (True, "already"))

    def _relaunch_engine(self, polls):
        """替身：退出重拉（记下命令）、存席位配置、唤醒快照、轮询席位状态——polls 依次是每回读到的
        那一格（读完保持最后一个）。"""
        calls = {"exit": [], "save_seats": [], "meta": []}

        def fake_exit(pane_id, cmd):
            calls["exit"].append((pane_id, cmd))
            return True

        def fake_meta(pane_id):
            calls["meta"].append(pane_id)
            return polls[min(len(calls["meta"]) - 1, len(polls) - 1)]

        self.patch(studio_main, "_exit_and_run", fake_exit)
        self.patch(studio_main, "save_seats", lambda seats: calls["save_seats"].append(seats))
        self.patch(studio_main.llm_launcher, "effective_model", lambda m: m)
        self.patch(studio_main, "load_seats", lambda: {})
        self.patch(studio_main, "pane_meta", fake_meta)
        self.patch(studio_main, "get_snapshot", lambda force=False: {})
        self.patch(cv.time, "sleep", lambda *_a: None)
        self.patch(studio_main, "WAKE_TIMEOUT", 45)
        return calls

    def _polled(self, anchor, status="idle"):
        return {"pane_id": "w2:p2", "engine": "tao", "agent_session_value": "",
                "self_session_id": anchor, "agent_status": status}

    def test_23_resume_sync_old_on_tao_seat_relaunches_and_waits_for_anchor(self):
        self._write(S_OLD, "/share/solo1")
        # 头两回读到的还是重拉前的锚（快照晚一两拍）——要接着等，不许判成「接错了」；第三回换成旧号
        calls = self._relaunch_engine([self._polled(S_NEW), self._polled(S_NEW), self._polled(S_OLD)])
        out = cv.resume_conversation_sync(S_OLD, snapshot=self.snap)
        self.assertEqual(out, {"ok": True, "already": False, "session_id": S_OLD,
                               "pane_id": "w2:p2", "state": "current"})
        self.assertEqual(len(calls["exit"]), 1)
        cmd = calls["exit"][0][1]
        self.assertEqual(cmd[:3], ["bash", "/app/scripts/tao_seat.sh", "glm-5.3-flash[1m]"])
        self.assertEqual(cmd[3], "max")          # 第三位是 effort
        self.assertEqual(cmd[4], S_OLD)         # 会话号是拉起器的第三个位置参数
        self.assertEqual(len(calls["meta"]), 3) # 等到锚换成旧号才收
        self.assertEqual(len(calls["save_seats"]), 1)
        row = [a for a in self._audit() if a.get("action") == "conversation.resume"][-1]
        self.assertEqual((row["detail"]["ok"], row["detail"]["reason"]), (True, "resumed"))

    def test_23b_resume_sync_tao_seat_wrong_session_is_502(self):
        self._write(S_OLD, "/share/solo1")
        # 席位起来了、锚却是另一个号（不是重拉前那个）——接错了，当场 502 人话
        self._relaunch_engine([self._polled(S_TAO2)])
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S_OLD, snapshot=self.snap)
        self.assertEqual(cm.exception.status_code, 502)
        self.assertIn(S_TAO2[:8], cm.exception.detail)
        row = [a for a in self._audit() if a.get("action") == "conversation.resume"][-1]
        self.assertTrue(row["detail"]["reason"].startswith("session_mismatch"))

    def test_23c_resume_sync_tao_seat_timeout_is_504(self):
        self._write(S_OLD, "/share/solo1")
        self._relaunch_engine([self._polled(S_NEW, status="working")])
        self.patch(studio_main, "WAKE_TIMEOUT", 0.2)
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S_OLD, snapshot=self.snap)
        self.assertEqual(cm.exception.status_code, 504)
        row = [a for a in self._audit() if a.get("action") == "conversation.resume"][-1]
        self.assertTrue(row["detail"]["reason"].startswith("wake_timeout"))

    def test_24_list_current_by_anchor_state_status_legacy(self):
        self._write(S_NEW, "/share/solo1", mtime=time.time() - 30)
        self._set_status("w2:p2", "working")
        it = self._items()[S_NEW]
        self.assertEqual(it["state"], "current")
        self.assertEqual(it["status"], "working")   # 行上状态跟着席位走
        self.assertFalse(it["legacy"])

    def test_25_list_old_stays_past_even_if_written_latest(self):
        self._write(S_NEW, "/share/solo1", mtime=time.time() - 30)
        self._write(S_OLD, "/share/solo1", mtime=time.time() - 1)   # 旧对话被迟写一笔：最新且 600 秒内
        its = self._items()
        self.assertEqual(its[S_OLD]["state"], "past")
        self.assertEqual(its[S_NEW]["state"], "current")

    def test_26_helper_with_anchor_not_listed(self):
        self._write(S_CAP, "/share/cap1", mtime=time.time() - 5)
        self._write(S_HELP, "/share/cap1", mtime=time.time() - 1)
        its = self._items()
        self.assertIn(S_CAP, its)
        self.assertNotIn(S_HELP, its)                                 # 帮手席的对话不进「我的对话」
        self.assertEqual(cv.load()["owners"][S_HELP]["pane_id"], "w1:p3")   # 归属记给帮手席自己

    def test_27_no_anchor_fallback_still_works(self):
        for p in self.snap["panes"]:          # 拿不到锚（tao-agent 不在前台）：兜底照旧
            p.pop("self_session_id", None)
        self._write(S_NEW, "/share/solo1", mtime=time.time() - 5)
        it = self._items()[S_NEW]
        self.assertEqual(it["state"], "current")
        self.assertIsNone(it["status"])

    def test_28_group_with_only_anchor_seats_gets_no_fallback(self):
        f_old = self._write(S_OLD, "/share/solo1", mtime=time.time() - 1)
        self.assertFalse(cv._looks_live_without_session(f_old, self.snap["panes"]))

    def test_29_scan_once_records_anchor_sessions(self):
        self.assertEqual(cv.scan_once(snapshot=self.snap), 4)
        owners = cv.load()["owners"]
        self.assertEqual({sid: (owners[sid]["pane_id"], owners[sid]["label"]) for sid in owners}, {
            S_CAP: ("w1:p2", "cap1/cap1"), S_HELP: ("w1:p3", "cap1/footman1"),
            S_NEW: ("w2:p2", "solo1/solo1"), S_CLAUDE: ("w3:p2", "solo2/solo2")})

    def test_30_attribute_step2_by_anchor_and_persists(self):
        seat, legacy = cv.attribute(S_NEW, cv.partner_seats(), snapshot=self.snap)
        self.assertEqual((seat["pane_id"], seat["label"], legacy), ("w2:p2", "solo1/solo1", False))
        self.assertEqual(cv.load()["owners"][S_NEW]["pane_id"], "w2:p2")


# ================================================================ D：前端那句词与缓存参数

class TestDFrontend(unittest.TestCase):
    def test_31_no_unsupported_engine_word_left(self):
        # ENG-3：自研席位接得上了——后端那句人话与页面那条原因一并删掉，理由只剩四种
        app = (BACKEND.parent / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertFalse(hasattr(cv, "TAO_RESUME_TEXT"))
        self.assertNotIn("unsupported_engine", app)
        self.assertIn("no_seat: '这位伙伴现在不在线，没法接着聊' };", app)

    def test_32_cache_param_bumped_for_app_js_only(self):
        html = (BACKEND.parent / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('src="/app.js?v=0.29.3-ux20-r5-seat"'), 1)
        self.assertEqual(html.count("app.js?v=0.29.0-anchor1"), 0)   # ENG-3：app.js 再升一次
        self.assertEqual(html.count("app.js?v=0.29.0-rename3"), 0)
        self.assertEqual(html.count('src="/ansi.js?v=0.29.3-rename3"'), 1)


if __name__ == "__main__":
    unittest.main()
