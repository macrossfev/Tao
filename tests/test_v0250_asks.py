#!/usr/bin/env python3
"""v0.25.0 单测·第 44 班线 Q：原生提问的认／答／记、接着聊、feishu ask 网页化
（README 四十.15.3～15.5、15.8）.

纪律（同 test_v0250_conversations）：不发 HTTP、不碰真实数据目录——APP_DIR、
AUDIT_PATH、SEATS_PATH 全指临时目录、会话根目录（transcript.PROJECTS）指临时目录、
快照与 pane_meta／_exit_and_run 用替身，直接调函数与路由函数。
替身屏幕：FakeAsker 会照探针包 README 的按键转移表走（画面格式照 screens/ 样本）。

跑法（容器内）：python3 tests/test_v0250_asks.py   （标准库 unittest；要装 fastapi）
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

from backend import asks  # noqa: E402
from backend import conversations as cv  # noqa: E402
from backend import feishu as fs  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402

S1 = "11111111-1111-1111-1111-111111111111"
S_OTHER = "22222222-2222-2222-2222-222222222222"
S_OTHER2 = "33333333-3333-3333-3333-333333333333"
TS = "2026-12-08T05:00:00Z"
TS2 = "2026-12-08T05:01:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
}

QS_LUNCH = {"header": "午饭", "question": "今天午饭吃什么？", "multiSelect": False,
            "options": [{"label": "面条", "description": "汤面，热乎"},
                        {"label": "米饭", "description": "盖浇饭，管饱"},
                        {"label": "面包", "description": "快，五分钟"}]}
QS_WEEKEND = {"header": "运动", "question": "周末想做什么？（可多选）", "multiSelect": True,
              "options": [{"label": "跑步", "description": "绕公园三圈"},
                          {"label": "游泳", "description": "体育馆半小时"},
                          {"label": "在家躺着", "description": "什么都不干"}]}
QS_CITY = {"header": "城市", "question": "去哪个城市？", "multiSelect": False,
           "options": [{"label": "成都", "description": "吃火锅"},
                       {"label": "杭州", "description": "看西湖"}]}
QS_DAYS = {"header": "天数", "question": "去几天？", "multiSelect": False,
           "options": [{"label": "两天", "description": "周末往返"},
                       {"label": "五天", "description": "请年假"}]}

SEP = "─" * 99
FOOTER = "Enter to select · ↑/↓ to navigate · Esc to cancel"


def _tool_use_rec(tool_use_id, name, inp, ts=TS):
    return json.dumps({"type": "assistant", "timestamp": ts,
                       "message": {"content": [{"type": "tool_use", "id": tool_use_id,
                                                "name": name, "input": inp}]}},
                      ensure_ascii=False)


def _tool_result_rec(tool_use_id, content, answers=None, is_error=False, ts=TS2):
    rec: dict = {"type": "user", "timestamp": ts,
                 "message": {"content": [{"type": "tool_result", "tool_use_id": tool_use_id,
                                          "content": content, "is_error": is_error}]}}
    if answers is not None:
        rec["toolUseResult"] = {"answers": answers}
    return json.dumps(rec, ensure_ascii=False)


def _user_rec(text, ts=TS):
    return json.dumps({"type": "user", "timestamp": ts, "message": {"content": text}},
                      ensure_ascii=False)


# ================================================================ 替身屏幕（照转移表走）

class FakeAsker:
    """会照探针包 README 按键转移表走的替身屏幕。

    状态＝第几页、高亮在第几行、勾了哪些、填了什么字；读屏回 screens/ 样本格式的画面。
    键：down／up／enter／space／text。答完（或拒答）把 tool_result 落进会话记录文件。
    """

    def __init__(self, questions, session_path, tool_use_id="toolu_1",
                 start_hl=0, auto_write=True, wrong_answer=None,
                 pre_checked=None, wrap_at=None, body_lines=None):
        self.questions = questions
        self.session_path = session_path
        self.tool_use_id = tool_use_id
        self.page = 0
        self.hl = start_hl
        self.checked: set[int] = set(pre_checked or set())   # 预勾（补做 4 用）
        self.typed = ""
        self.page_answers: dict[int, object] = {}   # 页号 → 该页单选答案
        self.review = False
        self.review_hl = 0
        self.done = False
        self.declined = False
        self.auto_write = auto_write        # False＝交卷也不落记录（等不到 → 504 用）
        self.wrong_answer = wrong_answer    # 交卷时故意写错的答案（502 用）
        self.wrap_at = wrap_at              # 非空＝说法过长折行，屏上只显前半截（补做 3 用）
        self.body_lines = list(body_lines or [])   # 模型正文行（补做 2 用：上半截的同名编号行）
        self.keys_log: list[str] = []

    # ---- 行模型（当前页）----

    def _type_idx(self, q):
        return len(q["options"])

    def _submit_idx(self, q):
        return len(q["options"]) + 1 if q["multiSelect"] else None

    def _chat_idx(self, q):
        return len(q["options"]) + (2 if q["multiSelect"] else 1)

    def _rows(self, q):
        n = len(q["options"])
        chat = n + (2 if q["multiSelect"] else 1)
        return chat + 1

    # ---- 画面渲染（照 screens/ 样本的格式）----

    def screen(self) -> str:
        if self.done:
            return f"{SEP}\n❯ \n{SEP}\n  ⏵⏵ accept edits on (shift+tab to cycle)"
        lines = ["❯ /ask/ 甲", SEP]
        lines.extend(self.body_lines)
        if self.review:
            lines.append("Review your answers")
            for i, q in enumerate(self.questions):
                lines.append(f" ● {q['question']}")
                lines.append(f"   → {self._page_text(i)}")
            lines.append("Ready to submit your answers?")
            lines.append(("❯ " if self.review_hl == 0 else "  ") + "1. Submit answers")
            lines.append(("❯ " if self.review_hl == 1 else "  ") + "  2. Cancel")
            lines.append(FOOTER)
            return "\n".join(lines)
        q = self.questions[self.page]
        if q["multiSelect"]:
            marks = "  ".join(("☒" if i in self.checked else "☐") + " " + q["options"][i]["label"]
                              for i in range(len(q["options"])))
            lines.append("←  " + marks + "  ✔ Submit  →")
        lines.append(q["question"])
        n = len(q["options"])
        for i, opt in enumerate(q["options"]):
            mark = "❯ " if self.hl == i else "  "
            if q["multiSelect"]:
                cb = "[✔]" if i in self.checked else "[ ]"
                shown = f"{i + 1}. {cb} {opt['label']}"
            else:
                shown = f"{i + 1}. {opt['label']}"
            if self.wrap_at and len(shown) > self.wrap_at:   # 长说法折行：屏上只显前半截
                lines.append(f"{mark}{shown[:self.wrap_at]}")
                lines.append(f"     {shown[self.wrap_at:]}")
            else:
                lines.append(f"{mark}{shown}")
            lines.append(f"     {opt['description']}")
        if q["multiSelect"]:
            mark = "❯ " if self.hl == n else "  "
            lines.append(f"{mark}{n + 1}. [ ] Type something")
            mark = "❯ " if self.hl == n + 1 else "  "
            lines.append(f"{mark}   Submit")
        else:
            typed_label = (self.typed + " ") if self.typed else "Type something."
            mark = "❯ " if self.hl == n else "  "
            lines.append(f"{mark}{n + 1}. {typed_label}")
        chat = self._chat_idx(q)
        mark = "❯ " if self.hl == chat else "  "
        lines.append(f"{mark}{len(q['options']) + 2}. Chat about this")
        lines.append(FOOTER)
        return "\n".join(lines)

    def _page_text(self, page):
        q = self.questions[page]
        if q["multiSelect"]:
            checked = self.page_answers.get(page) or []
            return ", ".join(o["label"] for o in q["options"] if o["label"] in set(checked))
        return str(self.page_answers.get(page) or "")

    # ---- 键处理（转移表）----

    def key(self, k: str) -> None:
        self.keys_log.append(k)
        if self.done:
            return
        if self.review:
            if k == "down":
                self.review_hl = 1
            elif k == "up":
                self.review_hl = 0
            elif k == "enter":
                if self.review_hl == 0:
                    self._submit()
                else:
                    self._decline()
            return
        q = self.questions[self.page]
        n = len(q["options"])
        chat = self._chat_idx(q)
        if k == "down":
            self.hl = min(self.hl + 1, self._rows(q) - 1)   # Chat ↓ 停在原地
        elif k == "up":
            if self.hl == 0:
                self.hl = self._type_idx(q)   # 第 1 项按 ↑ 跳到 Type something（转移表）
            else:
                self.hl -= 1
        elif k == "space":
            if q["multiSelect"] and self.hl < n:
                self.checked.symmetric_difference_update({self.hl})
        elif k == "enter":
            if self.hl == self._type_idx(q):
                if not q["multiSelect"] and self.typed:
                    self._answer_page(self.typed)
                return
            if self.hl == chat:
                self._decline()
                return
            if q["multiSelect"] and self.hl == self._submit_idx(q):
                self.page_answers[self.page] = sorted(
                    (q["options"][i]["label"] for i in self.checked), key=self._opt_order(q))
                self._advance()
                return
            if not q["multiSelect"] and self.hl < n:
                self._answer_page(q["options"][self.hl]["label"])

    def text(self, t: str) -> None:
        self.keys_log.append(f"text:{t}")
        if self.done or self.review:
            return
        q = self.questions[self.page]
        self.typed = t
        self.hl = self._type_idx(q)   # 打字跳到 Type something（转移表）

    def _opt_order(self, q):
        order = {o["label"]: i for i, o in enumerate(q["options"])}
        return lambda lb: order.get(lb, 99)

    def _answer_page(self, value) -> None:
        self.page_answers[self.page] = value
        self._advance()

    def _advance(self) -> None:
        last = self.page >= len(self.questions) - 1
        q = self.questions[self.page]
        if not last:
            self.page += 1
            self.hl = 0
            self.checked = set()
            self.typed = ""
        elif q["multiSelect"] or len(self.questions) > 1:
            self.review = True          # 多选／多题：交卷前过 Review 页
            self.review_hl = 0
        else:
            self._submit()              # 单题单选：答完即交

    # ---- 交卷／拒答：把工具结果落进记录 ----

    def _submit(self) -> None:
        answers = {}
        for i, q in enumerate(self.questions):
            if q["multiSelect"]:
                checked = self.page_answers.get(i) or []
                answers[q["question"]] = ", ".join(
                    o["label"] for o in q["options"] if o["label"] in set(checked))
            else:
                answers[q["question"]] = str(self.page_answers.get(i) or "")
        if self.wrong_answer is not None:
            answers = {k: self.wrong_answer for k in answers}
        self._write_result(json.dumps(answers, ensure_ascii=False), answers, is_error=False)

    def _decline(self) -> None:
        self.declined = True
        self._write_result("User declined to answer questions", None, is_error=True)

    def _write_result(self, content, answers, is_error) -> None:
        if not self.auto_write:
            self.done = True
            return
        rec: dict = {"type": "user", "timestamp": TS2,
                     "message": {"content": [{"type": "tool_result",
                                              "tool_use_id": self.tool_use_id,
                                              "content": content, "is_error": is_error}]}}
        if answers is not None:
            rec["toolUseResult"] = {"answers": answers}
        with open(self.session_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.done = True

    # ---- 接到 asks 模块的三个缝 ----

    def attach(self):
        return [
            mock.patch.object(asks, "read_screen_text", lambda pane_id, lines=80: self.screen()),
            mock.patch.object(asks, "_send_key", lambda pane_id, key: self.key(key)),
            mock.patch.object(asks, "_send_text", lambda pane_id, t: self.text(t)),
            mock.patch.object(asks, "STEP_PAUSE_S", 0),
        ]


def _keys_of(faker: FakeAsker) -> list[str]:
    return [k for k in faker.keys_log]


def _audit_actions() -> list[dict]:
    out = []
    p = Path(studio_main.AUDIT_PATH)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def _ask_key_count() -> int:
    return sum(1 for a in _audit_actions() if a.get("action") == "ask.key")


# ================================================================ 基座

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
        self._old_audit_path = studio_main.AUDIT_PATH
        studio_main.AUDIT_PATH = Path(self._tmp.name) / "data" / "audit.jsonl"
        self._old_fs_audit = fs.AUDIT_PATH
        fs.AUDIT_PATH = Path(self._tmp.name) / "data" / "audit.jsonl"
        studio_main.save_seats(json.loads(json.dumps(SEATS)))
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}, {"role": "solo1"}],
                  "features": []}, [])
        self._old_view = cv._snapshot_view
        self.pane_state = {
            "pane_id": "P1", "seat_key": "cap1/cap1", "label": "cap1", "ws_label": "cap1",
            "agent_session_value": S1, "agent_status": "idle", "role_type": "captain",
            "engine": "claude", "cwd": "",
        }
        self.snap = {"panes": [self.pane_state]}   # 共享同一 dict：改 pane_state 即改快照
        cv._snapshot_view = lambda: self.snap
        self._patches: list = []

    def tearDown(self):
        for p in self._patches:
            p.stop()
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        studio_main.AUDIT_PATH = self._old_audit_path
        fs.AUDIT_PATH = self._old_fs_audit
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

    def write_session(self, sid, group, records):
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sid}.jsonl"
        f.write_text("\n".join(records) + "\n", encoding="utf-8")
        return f

    def sess_ask(self, sid="11111111-1111-1111-1111-111111111111", tool_use_id="toolu_1",
                 questions=None, group="/share/cap1"):
        qs = questions if questions is not None else [QS_LUNCH]
        return self.write_session(sid, group, [
            _user_rec("帮我看看"),
            _tool_use_rec(tool_use_id, "AskUserQuestion", {"questions": qs}),
        ])


# ================================================================ 15.4 认：pending_question 与两种 ask 卡

class TestPendingQuestion(_Base):
    def test_pending_when_unclosed(self):
        f = self.sess_ask()
        msgs, _tel, pq = tr.parse_session(f)
        self.assertIsNotNone(pq)
        self.assertEqual(pq["tool_use_id"], "toolu_1")
        self.assertEqual(pq["questions"][0]["question"], QS_LUNCH["question"])
        self.assertEqual(pq["ts"], TS)
        f.unlink()

    def test_none_after_answered(self):
        f = self.sess_ask()
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "ok", answers={QS_LUNCH["question"]: "米饭"}) + "\n")
        msgs, _tel, pq = tr.parse_session(f)
        self.assertIsNone(pq)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertEqual(card["ask"]["answers"], {QS_LUNCH["question"]: "米饭"})
        self.assertFalse(card["ask"]["declined"])
        f.unlink()

    def test_none_after_declined(self):
        f = self.sess_ask()
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "User declined", is_error=True) + "\n")
        msgs, _tel, pq = tr.parse_session(f)
        self.assertIsNone(pq)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertTrue(card["ask"]["declined"])
        self.assertIsNone(card["ask"]["answers"])
        f.unlink()

    def test_none_when_last_unclosed_is_not_a_question(self):
        f = self.sess_ask()
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "ok", answers={QS_LUNCH["question"]: "米饭"}) + "\n")
            fh.write(_tool_use_rec("toolu_2", "Bash", {"command": "ls"}) + "\n")
        msgs, _tel, pq = tr.parse_session(f)
        self.assertIsNone(pq)   # 提问已答、末尾未闭合的是普通 Bash
        bash_card = [m for m in msgs if m.get("role") == "tool"][-1]
        self.assertNotIn("ask", bash_card)
        f.unlink()

    def test_question_card_shape(self):
        f = self.sess_ask()
        msgs, _tel, _pq = tr.parse_session(f)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertEqual(set(card["ask"]), {"kind", "questions", "answers", "declined"})
        self.assertEqual(card["ask"]["kind"], "question")
        q = card["ask"]["questions"][0]
        self.assertEqual(set(q), {"header", "question", "multiSelect", "options"})
        self.assertEqual(q["options"][1], {"label": "米饭", "description": "盖浇饭，管饱"})
        f.unlink()

    def test_feishu_card_parsed_from_raw_command(self):
        cmd = 'feishu ask --option "甲" --option "乙" --option "丙" --timeout 90 "测试提问：选哪个？"'
        f = self.write_session(S1, "/share/cap1", [
            _user_rec("问一下"),
            _tool_use_rec("toolu_1", "Bash", {"command": cmd}),
        ])
        msgs, _tel, _pq = tr.parse_session(f)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertEqual(card["ask"]["kind"], "feishu")
        q = card["ask"]["questions"][0]
        self.assertEqual(q["question"], "测试提问：选哪个？")
        self.assertEqual([o["label"] for o in q["options"]], ["甲", "乙", "丙"])
        f.unlink()

    def test_feishu_card_over_300_chars_uses_raw_input(self):
        long_q = "这个问题特别长" * 40      # 摘要截 300 字不够用，要从原始 input 取
        cmd = f'feishu ask --option "甲" --timeout 90 "{long_q}"'
        self.assertGreater(len(cmd), 300)
        f = self.write_session(S1, "/share/cap1", [
            _tool_use_rec("toolu_1", "Bash", {"command": cmd}),
        ])
        msgs, _tel, _pq = tr.parse_session(f)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertEqual(card["ask"]["questions"][0]["question"], long_q)
        self.assertEqual(len(card["tool_input"]), tr.MAX_TOOL_IN)   # 摘要确实被截到 300
        f.unlink()

    def test_feishu_card_unparseable_gets_no_ask(self):
        f = self.write_session(S1, "/share/cap1", [
            _tool_use_rec("toolu_1", "Bash", {"command": 'feishu ask --option "没配对'}),
        ])
        msgs, _tel, _pq = tr.parse_session(f)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertNotIn("ask", card)
        f.unlink()

    def test_feishu_card_path_prefix_and_answer_and_timeout(self):
        f = self.write_session(S1, "/share/cap1", [
            _tool_use_rec("toolu_1", "Bash",
                          {"command": '/app/bin/feishu ask --option "甲" --option "乙" "选哪个？"'}),
        ])
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "乙\n第二行不要") + "\n")
        msgs, _tel, _pq = tr.parse_session(f)
        card = next(m for m in msgs if m.get("role") == "tool")
        self.assertEqual(card["ask"]["kind"], "feishu")
        self.assertEqual(card["ask"]["answers"], {"选哪个？": "乙"})   # 输出第一行
        self.assertFalse(card["ask"]["declined"])
        f.unlink()

        f2 = self.write_session(S1, "/share/cap1", [
            _tool_use_rec("toolu_2", "Bash", {"command": 'feishu ask --option "甲" "选哪个？"'}),
        ])
        with open(f2, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_2", "提问超时：主人未在限时内作答") + "\n")
        msgs2, _tel, _pq2 = tr.parse_session(f2)
        card2 = next(m for m in msgs2 if m.get("role") == "tool")
        self.assertTrue(card2["ask"]["declined"])
        self.assertIsNone(card2["ask"]["answers"])
        f2.unlink()

    def test_plain_tools_keep_untouched(self):
        f = self.write_session(S1, "/share/cap1", [
            _tool_use_rec("toolu_1", "Write", {"file_path": "/share/cap1/x.docx"}),
            _tool_use_rec("toolu_2", "Bash", {"command": "ls -la"}),
        ])
        msgs, _tel, pq = tr.parse_session(f)
        for m in msgs:
            self.assertNotIn("ask", m)
        self.assertIsNone(pq)
        f.unlink()


# ================================================================ 15.4 列表 pending 字段

class TestListPending(_Base):
    def test_pending_question_on_blocked_current(self):
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        items = cv.list_items(partners=cv.partner_seats(), snapshot=self.snap)["items"]
        row = next(it for it in items if it["session_id"] == S1)
        self.assertEqual(row.get("pending"), "question")
        f.unlink()

    def test_pending_feishu_on_blocked_current(self):
        f = self.write_session(S1, "/share/cap1", [
            _user_rec("问一下"),
            _tool_use_rec("toolu_1", "Bash",
                          {"command": 'feishu ask --option "甲" --timeout 90 "在吗？"'}),
        ])
        self.pane_state["agent_status"] = "blocked"
        items = cv.list_items(partners=cv.partner_seats(), snapshot=self.snap)["items"]
        row = next(it for it in items if it["session_id"] == S1)
        self.assertEqual(row.get("pending"), "feishu")
        f.unlink()

    def test_no_pending_when_idle_or_answered(self):
        f = self.sess_ask()
        items = cv.list_items(partners=cv.partner_seats(), snapshot=self.snap)["items"]
        row = next(it for it in items if it["session_id"] == S1)
        self.assertNotIn("pending", row)   # 没在等（idle）就不带
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "ok", answers={QS_LUNCH["question"]: "米饭"}) + "\n")
        self.pane_state["agent_status"] = "blocked"
        items = cv.list_items(partners=cv.partner_seats(), snapshot=self.snap)["items"]
        row = next(it for it in items if it["session_id"] == S1)
        self.assertNotIn("pending", row)   # blocked 但没有待答的提问也不带
        f.unlink()


# ================================================================ 15.4 答：请求体校验（一步不成立就没键）

class TestAnswerValidation(_Base):
    def _deny_case(self, answers, tool_use_id="toolu_1", status=None, status_code=None,
                   session=True, pane_status="blocked", screen=None):
        f = self.sess_ask() if session else None
        self.pane_state["agent_status"] = pane_status
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        fake = FakeAsker([QS_LUNCH], f or Path(self._tmp.name) / "none.jsonl")
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        if screen is not None:   # 盖在替身之上：读屏永远回这块认不出的画面
            self.patch(asks, "read_screen_text", lambda pane_id, lines=80: screen)
        body = {"tool_use_id": tool_use_id, "answers": answers}
        with self.assertRaises(studio_main.HTTPException) as cm:
            asks.answer_sync("P1", body)
        if status_code is not None:
            self.assertEqual(cm.exception.status_code, status_code, cm.exception.detail)
        if status is not None:
            self.assertIn(status, cm.exception.detail)
        self.assertEqual(_keys_of(fake), [])          # 一个键都没发
        self.assertEqual(_ask_key_count(), 0)         # 审计里没有 ask.key
        if f is not None:
            f.unlink()
        return cm.exception

    def test_no_pending_409(self):
        self._deny_case([], session=False, status_code=409, status="不在等回答")

    def test_tool_use_id_mismatch_409(self):
        self._deny_case([{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}],
                        tool_use_id="toolu_9", status_code=409, status="不在等回答")

    def test_unknown_question_400(self):
        self._deny_case([{"question": "没这题", "labels": ["米饭"], "text": ""}],
                        status_code=400, status="不在待答的提问里")

    def test_option_not_in_question_400(self):
        self._deny_case([{"question": QS_LUNCH["question"], "labels": ["拉面"], "text": ""}],
                        status_code=400, status="选项不在题里")

    def test_single_with_two_labels_400(self):
        self._deny_case([{"question": QS_LUNCH["question"], "labels": ["米饭", "面条"], "text": ""}],
                        status_code=400, status="要且只要选一项")

    def test_multi_with_text_400(self):
        f = self.sess_ask(questions=[QS_WEEKEND])
        self.pane_state["agent_status"] = "blocked"
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        fake = FakeAsker([QS_WEEKEND], f)
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        with self.assertRaises(studio_main.HTTPException) as cm:
            asks.answer_sync("P1", {"tool_use_id": "toolu_1",
                                    "answers": [{"question": QS_WEEKEND["question"],
                                                 "labels": [], "text": "都想干"}]})
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("多选题不接受", cm.exception.detail)
        self.assertEqual(_keys_of(fake), [])
        f.unlink()

    def test_missing_question_400(self):
        self._deny_case([], status_code=400, status="还有题没答")

    def test_not_blocked_409(self):
        self._deny_case([{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}],
                        pane_status="idle", status_code=409, status="不是在等回答")

    def test_screen_not_recognized_409(self):
        self._deny_case([{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}],
                        screen=f"{SEP}\n❯ \n{SEP}", status_code=409, status="没认出提问的画面")

    def test_second_request_while_busy_409(self):
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        asks._busy.add("P1")
        try:
            with self.assertRaises(studio_main.HTTPException) as cm:
                asks.answer_sync("P1", {"tool_use_id": "toolu_1",
                                        "answers": [{"question": QS_LUNCH["question"],
                                                     "labels": ["米饭"], "text": ""}]})
            self.assertEqual(cm.exception.status_code, 409)
            self.assertIn("正在作答", cm.exception.detail)
            self.assertEqual(_ask_key_count(), 0)
        finally:
            asks._busy.discard("P1")
        f.unlink()


# ================================================================ 15.4 答：闭环按键对替身屏幕

class TestAnswerClosedLoop(_Base):
    def _run(self, questions, answers, start_hl=0, wrong_answer=None, **fake_kw):
        f = self.sess_ask(questions=questions)
        self.pane_state["agent_status"] = "blocked"
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        fake = FakeAsker(questions, f, start_hl=start_hl, wrong_answer=wrong_answer, **fake_kw)
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        out = asks.answer_sync("P1", {"tool_use_id": "toolu_1", "answers": answers})
        f.unlink()
        return fake, out

    def test_single_navigates_and_records(self):
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: "米饭"})
        keys = _keys_of(fake)
        self.assertNotIn("esc", keys)
        self.assertFalse(any(k.isdigit() for k in keys))   # 没发数字键
        n_key = sum(1 for a in _audit_actions() if a.get("action") == "ask.key")
        self.assertEqual(n_key, len(keys))                 # 每发一个键一条审计
        fin = next(a for a in _audit_actions() if a.get("action") == "ask.answer")
        self.assertTrue(fin["detail"]["ok"])
        self.assertEqual(fin["detail"]["session_id"], S1)

    def test_highlight_not_at_first_still_right(self):
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}],
                              start_hl=1)
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: "米饭"})

    def test_from_chat_about_this_going_up(self):
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": ["面条"], "text": ""}],
                              start_hl=4)   # 3 选项：Type something=3、Chat=4
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: "面条"})

    def test_multi_check_two_then_submit_then_review(self):
        fake, out = self._run([QS_WEEKEND],
                              [{"question": QS_WEEKEND["question"], "labels": ["跑步", "游泳"],
                                "text": ""}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_WEEKEND["question"]: "跑步, 游泳"})   # 按选项顺序拼
        keys = _keys_of(fake)
        self.assertEqual(keys.count("space"), 2)
        self.assertGreaterEqual(keys.count("enter"), 2)              # Submit 一次＋Review 一次

    def test_two_questions_paging(self):
        fake, out = self._run([QS_CITY, QS_DAYS],
                              [{"question": QS_CITY["question"], "labels": ["杭州"], "text": ""},
                               {"question": QS_DAYS["question"], "labels": ["两天"], "text": ""}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_CITY["question"]: "杭州",
                                          QS_DAYS["question"]: "两天"})

    def test_free_text_answer(self):
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": [], "text": "自己写的一句"}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: "自己写的一句"})
        self.assertIn("text:自己写的一句", _keys_of(fake))

    def test_closed_loop_corrects_pre_moved_highlight(self):
        # 画面先被人按了一下 ↓（高亮在第 2 项），闭环照样纠正到目标项
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": ["面包"], "text": ""}],
                              start_hl=1)
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: "面包"})

    def test_mismatch_502_with_screen(self):
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}],
                              wrong_answer="面包")
        self.assertEqual(out.status_code, 502)
        body = json.loads(out.body)
        self.assertIn("没答成", body["detail"])
        self.assertIn("screen", body)

    def test_timeout_504_with_screen(self):
        p1 = mock.patch.object(asks, "SETTLE_TIMEOUT_S", 0.3)
        p2 = mock.patch.object(asks, "SETTLE_STEP_S", 0.05)
        for p in (p1, p2):
            p.start()
            self._patches.append(p)
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        fake = FakeAsker([QS_LUNCH], f, auto_write=False)
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        out = asks.answer_sync("P1", {"tool_use_id": "toolu_1",
                                      "answers": [{"question": QS_LUNCH["question"],
                                                   "labels": ["米饭"], "text": ""}]})
        f.unlink()
        self.assertEqual(out.status_code, 504)
        body = json.loads(out.body)
        self.assertIn("没等到", body["detail"])
        self.assertIn("screen", body)

    def test_same_label_in_model_body_still_answers(self):
        # 补做 2：屏幕上半截模型正文里有同说法的编号行，真选项行在下面——从后往前找仍答对
        fake, out = self._run([QS_LUNCH],
                              [{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}],
                              body_lines=["1. 米饭", "  （正文里提到过米饭）"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: "米饭"})

    def test_wrapped_label_answered_by_prefix(self):
        # 补做 3：长说法折行，屏上那行只是前半截——按「目标以行说法开头」比照样命中
        qs = {"header": "长说法", "question": "选哪个长说法？", "multiSelect": False,
              "options": [{"label": "米饭配菜还有汤（今天这个组合最长最快）", "description": "长"},
                          {"label": "面条", "description": "短"}]}
        fake, out = self._run([qs],
                              [{"question": qs["question"],
                                "labels": ["米饭配菜还有汤（今天这个组合最长最快）"], "text": ""}],
                              wrap_at=12)
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {qs["question"]: "米饭配菜还有汤（今天这个组合最长最快）"})

    def test_multi_unchecks_stray_pre_checked(self):
        # 补做 4：人先勾了一项非目标项——作答时把它取消、只提交要答的那项
        fake, out = self._run([QS_WEEKEND],
                              [{"question": QS_WEEKEND["question"], "labels": ["游泳"], "text": ""}],
                              pre_checked={0})   # 跑步 被人先勾上了
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_WEEKEND["question"]: "游泳"})
        self.assertNotIn(0, fake.checked)   # 非目标项的勾已取消

    def test_prefix_option_shorter_later_still_hits_long(self):
        # 续做 1：两个说法一个是另一个的开头、短的排在后面——答长的仍答到长的那行
        qs = {"header": "早饭", "question": "早饭吃哪个？", "multiSelect": False,
              "options": [{"label": "米饭加蛋配汤", "description": "长的那个"},
                          {"label": "米饭", "description": "短的，排在后面"}]}
        fake, out = self._run([qs],
                              [{"question": qs["question"], "labels": ["米饭加蛋配汤"], "text": ""}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {qs["question"]: "米饭加蛋配汤"})
        self.assertNotEqual(fake.page_answers.get(0), "米饭")   # 没认到短的那行

    def test_answer_order_follows_record_not_request(self):
        # 续做 2：请求体把两道题的答案对调——仍按记录的题序（页序）答对
        fake, out = self._run([QS_CITY, QS_DAYS],
                              [{"question": QS_DAYS["question"], "labels": ["两天"], "text": ""},
                               {"question": QS_CITY["question"], "labels": ["杭州"], "text": ""}])
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_CITY["question"]: "杭州",
                                          QS_DAYS["question"]: "两天"})

    def test_route_wiring(self):
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        fake = FakeAsker([QS_LUNCH], f)
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        body = studio_main.AskAnswerBody(
            tool_use_id="toolu_1",
            answers=[{"question": QS_LUNCH["question"], "labels": ["米饭"], "text": ""}])
        out = asyncio.run(studio_main.api_pane_ask_answer("P1", body))
        self.assertTrue(out["ok"])
        f.unlink()


# ================================================================ 反向验证：数按键次数的错误实现（留着一例答错）

class CountingAnswerer:
    """反向验证用的错误实现：不读屏，按「目标第 k 项就按 k−1 下 ↓ 再回车」数按键。
    高亮一开始不在第 1 项时数出来的键数是错的 → 答错。留着不删（工单 15.8）。"""

    def __init__(self, faker: FakeAsker):
        self.faker = faker

    def answer(self, question, label):
        q = self.faker.questions[0]
        idx = next(i for i, o in enumerate(q["options"]) if o["label"] == label)
        for _ in range(idx):
            self.faker.key("down")
        self.faker.key("enter")


class TestCountingImplementationAnswersWrong(_Base):
    def test_counts_keys_blindly_answers_wrong(self):
        f = self.sess_ask()
        fake = FakeAsker([QS_LUNCH], f, start_hl=1)   # 高亮已被按到第 2 项
        counter = CountingAnswerer(fake)
        counter.answer(QS_LUNCH["question"], "米饭")   # 数出来按 1 下 ↓ ——落到第 3 项
        self.assertEqual(fake.page_answers.get(0), "面包")   # 答错了（不是米饭）
        self.assertNotEqual(fake.page_answers.get(0), "米饭")
        f.unlink()


# ================================================================ 15.3 接着聊：resume 字段与恢复

class TestResumeField(_Base):
    def _item(self):
        items = cv.list_items(partners=cv.partner_seats(), snapshot=self.snap)["items"]
        return next(it for it in items if it["session_id"] == S1)

    def test_ok_when_idle_other_session(self):
        f = self.sess_ask()
        self.pane_state["agent_session_value"] = S_OTHER   # 这席当前在别的会话上
        resume = cv.resume_of(S1, self._item()["seat"], self.snap)
        self.assertTrue(resume["ok"])
        self.assertEqual(resume["reason"], "")
        out = cv.read_item(S1, partners=cv.partner_seats(), snapshot=self.snap)
        self.assertTrue(out["resume"]["ok"])
        f.unlink()

    def test_current_busy_no_seat(self):
        f = self.sess_ask()
        seat = self._item()["seat"]   # 先在快照还认得出归属时取席位
        self.assertEqual(cv.resume_of(S1, seat, self.snap),
                         {"ok": False, "reason": "current"})   # 就是当前对话
        self.pane_state["agent_session_value"] = S_OTHER
        self.pane_state["agent_status"] = "working"
        self.assertEqual(cv.resume_of(S1, seat, self.snap),
                         {"ok": False, "reason": "busy"})
        self.pane_state["agent_status"] = "blocked"
        self.assertEqual(cv.resume_of(S1, seat, self.snap),
                         {"ok": False, "reason": "busy"})
        self.snap = {"panes": []}   # 格不在了
        self.assertEqual(cv.resume_of(S1, seat, self.snap),
                         {"ok": False, "reason": "no_seat"})
        f.unlink()

    def test_non_uuid_read_stays_404(self):
        # 15.3 队长订正：会话号不完整照旧 404（read_item 行为不许改）；reason 只四种
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.read_item("9b8bcfc", partners=cv.partner_seats(), snapshot=self.snap)
        self.assertEqual(cm.exception.status_code, 404)


class TestResumeAction(_Base):
    def _patch_engine(self, after_sid=S1, after_status="idle"):
        """替身 pane_meta／_exit_and_run：退出后这席变成 after_sid／after_status。"""
        calls = {"cmd": None, "ran": False}

        def fake_exit_and_run(pane_id, cmd):
            calls["cmd"] = cmd
            calls["ran"] = True
            self.pane_state["agent_session_value"] = after_sid
            self.pane_state["agent_status"] = after_status
            return True

        self.patch(cv.time, "sleep", lambda *_: None)
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        self.patch(studio_main, "_exit_and_run", fake_exit_and_run)
        self.patch(studio_main.llm_launcher, "effective_model", lambda m: m)
        return calls

    def test_short_sid_400_and_missing_404(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync("9b8bcfc")
        self.assertEqual(cm.exception.status_code, 400)
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S_OTHER2)
        self.assertEqual(cm.exception.status_code, 404)

    def test_busy_409_engine_untouched(self):
        f = self.sess_ask()
        calls = self._patch_engine()
        self.pane_state["agent_session_value"] = S_OTHER
        self.pane_state["agent_status"] = "working"
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S1)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("正在处理别的事", cm.exception.detail)
        self.assertFalse(calls["ran"])   # 在忙不恢复
        fin = [a for a in _audit_actions() if a.get("action") == "conversation.resume"]
        self.assertEqual(fin[-1]["detail"]["ok"], False)
        f.unlink()

    def test_no_seat_409(self):
        f = self.sess_ask()
        self._patch_engine()
        self.snap = {"panes": []}
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S1)
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("不在线", cm.exception.detail)
        f.unlink()

    def test_already_current_200(self):
        f = self.sess_ask()
        calls = self._patch_engine()
        out = cv.resume_conversation_sync(S1)
        self.assertTrue(out["ok"])
        self.assertTrue(out["already"])
        self.assertEqual(out["session_id"], S1)
        self.assertEqual(out["pane_id"], "P1")
        self.assertEqual(out["state"], "current")
        self.assertFalse(calls["ran"])   # 不用恢复
        f.unlink()

    def test_success_200_and_seats_updated(self):
        f = self.sess_ask()
        calls = self._patch_engine(after_sid=S1, after_status="idle")
        self.pane_state["agent_session_value"] = S_OTHER
        out = cv.resume_conversation_sync(S1)
        self.assertTrue(out["ok"])
        self.assertFalse(out["already"])
        self.assertEqual(out["session_id"], S1)
        self.assertEqual(out["pane_id"], "P1")
        self.assertEqual(out["state"], "current")
        self.assertTrue(calls["ran"])
        self.assertEqual(calls["cmd"], ["bash", "/app/scripts/tao_seat.sh",
                                        "m", "high", S1,
                                        "--role", "captain",
                                        "--seat-label", "cap1"])   # 第三参数＝完整会话号；T-RUST-9 追角色类型、DEV-TAO-3 改旗标并追座位标签
        seats = studio_main.load_seats()
        self.assertEqual(seats["cap1/cap1"]["engine"], "claude")
        self.assertEqual(seats["cap1/cap1"]["pane_id"], "P1")
        fin = [a for a in _audit_actions() if a.get("action") == "conversation.resume"]
        self.assertEqual(fin[-1]["detail"]["ok"], True)
        f.unlink()

    def test_session_mismatch_502(self):
        f = self.sess_ask()
        calls = self._patch_engine(after_sid=S_OTHER2, after_status="idle")
        self.pane_state["agent_session_value"] = S_OTHER
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S1)
        self.assertEqual(cm.exception.status_code, 502)
        self.assertIn(S_OTHER2[:8], cm.exception.detail)   # detail 带现在的会话号
        f.unlink()

    def test_wake_timeout_504(self):
        f = self.sess_ask()
        calls = self._patch_engine(after_sid=S1, after_status="working")
        self.pane_state["agent_session_value"] = S_OTHER
        self.patch(studio_main, "WAKE_TIMEOUT", 0.5)
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S1)
        self.assertEqual(cm.exception.status_code, 504)
        f.unlink()

    def test_old_engine_not_exit_504(self):
        f = self.sess_ask()
        self.patch(cv.time, "sleep", lambda *_: None)
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        self.patch(studio_main, "_exit_and_run", lambda pid, cmd: False)
        self.patch(studio_main.llm_launcher, "effective_model", lambda m: m)
        self.pane_state["agent_session_value"] = S_OTHER
        with self.assertRaises(studio_main.HTTPException) as cm:
            cv.resume_conversation_sync(S1)
        self.assertEqual(cm.exception.status_code, 504)
        f.unlink()

    def test_route_wiring(self):
        f = self.sess_ask()
        self._patch_engine(after_sid=S1, after_status="idle")
        self.pane_state["agent_session_value"] = S_OTHER
        out = asyncio.run(studio_main.api_conversation_resume(S1))
        self.assertTrue(out["ok"])
        self.assertEqual(out["session_id"], S1)
        f.unlink()


# ================================================================ 15.5 feishu ask：没配也登记、网页答

class TestFeishuAsk(_Base):
    def setUp(self):
        super().setUp()
        with fs._lock:
            fs._config = dict(fs._default_config)
            fs._asks.clear()
            fs._app_id = ""
            fs._app_secret = ""

    def tearDown(self):
        with fs._lock:
            fs._config = dict(fs._default_config)
            fs._asks.clear()
        super().tearDown()

    def test_registers_without_feishu(self):
        self.assertFalse(fs.enabled())
        rec = fs.create_ask("走哪条路？", ["甲", "乙"], timeout_s=60, pane_id="P1")
        self.assertFalse(rec["feishu"])
        snap = fs.ask_snapshot(rec["ask_id"])
        self.assertEqual(snap["status"], "pending")
        self.assertEqual(snap["options"], ["甲", "乙"])   # 快照多 options
        self.assertEqual(snap["pane_id"], "P1")           # 快照多 pane_id
        self.assertFalse(snap["feishu"])

    def test_route_registers_with_pane_and_session(self):
        self.patch(studio_main, "pane_meta", lambda pid: {"agent_session_value": S1})
        body = studio_main.FeishuAskBody(question="走哪条路？", options=["甲", "乙"],
                                         timeout_s=60, pane_id="P1")
        rec = studio_main.api_feishu_ask(body)
        self.assertFalse(rec["feishu"])
        self.assertEqual(rec["pane_id"], "P1")
        self.assertEqual(rec["session_id"], S1)

    def test_route_no_503_when_feishu_missing(self):
        body = studio_main.FeishuAskBody(question="走哪条路？", options=["甲"], timeout_s=60)
        rec = studio_main.api_feishu_ask(body)   # 旧版这里 503
        self.assertIn("ask_id", rec)
        self.assertEqual(rec["session_id"], "")   # 没带格号解析不到是空串

    def test_web_answer_changes_state(self):
        rec = fs.create_ask("走哪条路？", ["甲", "乙"], timeout_s=60, pane_id="P1")
        out = fs.answer_from_web(rec["ask_id"], "乙")
        self.assertTrue(out["ok"])
        self.assertEqual(out["answer"], "乙")
        snap = fs.ask_snapshot(rec["ask_id"])
        self.assertEqual(snap["status"], "answered")
        self.assertEqual(snap["answered_by"], "web")
        acts = [json.loads(x) for x in fs.AUDIT_PATH.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(acts[-1]["action"], "feishu.ask_answer")
        self.assertEqual(acts[-1]["detail"]["by"], "web")

    def test_web_answer_rejects(self):
        rec = fs.create_ask("走哪条路？", ["甲", "乙"], timeout_s=60)
        with self.assertRaises(fs.FeishuError) as cm:
            fs.answer_from_web(rec["ask_id"], "丙")   # 选项不在题里
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(fs.FeishuError) as cm:
            fs.answer_from_web("ask_none", "甲")       # 不存在
        self.assertEqual(cm.exception.status, 404)
        fs.answer_from_web(rec["ask_id"], "甲")
        with self.assertRaises(fs.FeishuError) as cm:
            fs.answer_from_web(rec["ask_id"], "乙")   # 重复答
        self.assertEqual(cm.exception.status, 409)

    def test_expired_409_and_pending_asks(self):
        rec = fs.create_ask("走哪条路？", ["甲", "乙"], timeout_s=60, pane_id="P1")
        pending = fs.pending_asks_for("P1")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["ask_id"], rec["ask_id"])
        self.assertEqual(pending[0]["options"], ["甲", "乙"])
        self.assertEqual(fs.pending_asks_for("P2"), [])   # 别的格不带
        with fs._lock:
            fs._asks[rec["ask_id"]]["expires_at"] = time.time() - 1
        self.assertEqual(fs.pending_asks_for("P1"), [])
        snap = fs.ask_snapshot(rec["ask_id"])
        self.assertEqual(snap["status"], "expired")
        with self.assertRaises(fs.FeishuError) as cm:
            fs.answer_from_web(rec["ask_id"], "甲")
        self.assertEqual(cm.exception.status, 409)

    def test_pane_payload_carries_pending_keys(self):
        f = self.sess_ask()
        fs.create_ask("走哪条路？", ["甲"], timeout_s=60, pane_id="P1")
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        self.patch(studio_main.hc, "read_pane", lambda *a, **k: "")
        payload = studio_main.pane_payload("P1")
        self.assertEqual(payload["pending_question"]["tool_use_id"], "toolu_1")
        self.assertEqual(len(payload["pending_asks"]), 1)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "ok", answers={QS_LUNCH["question"]: "米饭"}) + "\n")
        payload2 = studio_main.pane_payload("P1")
        self.assertNotIn("pending_question", payload2)   # 没有待答就不带键
        f.unlink()


# ================================================================ 补做 1：快照遥测照三元组接

class TestSnapshotTelemetry(_Base):
    def test_pane_telemetry_ternary_with_pending(self):
        """parse_session 现回三元组——pane_telemetry（norm_snapshot 给每格取遥测那段）
        必须照三元组接；待答提问在场也不抛、字段对（首验打回的那条路）。"""
        studio_main._sess_path_cache.clear()
        studio_main._tel_cache.clear()
        f = self.write_session(S1, "/share/cap1", [
            _user_rec("帮我看看"),
            json.dumps({"type": "assistant", "timestamp": TS,
                        "message": {"model": "fake", "content": [],
                                    "usage": {"input_tokens": 10, "output_tokens": 5,
                                              "cache_read_input_tokens": 0,
                                              "cache_creation_input_tokens": 0}}},
                       ensure_ascii=False),
            _tool_use_rec("toolu_1", "AskUserQuestion", {"questions": [QS_LUNCH]}),   # 待答在场
        ])
        pane = {"pane_id": "P1", "agent_session_value": S1, "agent": "claude"}
        seat = {"engine": "claude", "model": "m"}
        out = studio_main.pane_telemetry(pane, seat)
        self.assertEqual(out["actual_model"], "fake")
        self.assertEqual(out["context_tokens"], 10)
        self.assertEqual(out["total_output_tokens"], 5)
        f.unlink()
        studio_main._sess_path_cache.clear()
        studio_main._tel_cache.clear()


# ================================================================ 合班乙第一段：规则 5（键入通道）与规则 9（清场／发话的闸）

class _TailAsker(FakeAsker):
    """屏上「Type something」那行只显已填那句的末尾几个字（输入框窄、字数超框宽）。
    合班乙规则 5 的上屏核对用：旧按法（行说法是那句的开头）认不出，新按法认得出。"""

    def __init__(self, *args, tail_at: int = 6, **kwargs):
        super().__init__(*args, **kwargs)
        self.tail_at = tail_at

    def screen(self):
        s = super().screen()
        if self.typed:
            n = len(self.questions[self.page]["options"])
            s = s.replace(f"{n + 1}. {self.typed} ",
                          f"{n + 1}. {self.typed[-self.tail_at:]}")
        return s


class _NoLandAsker(FakeAsker):
    """发字没上屏的替身：text() 只记账，画面不动、高亮还停在原地
    （合班乙第二段第 0 步的用例：那句以选项说法结尾也不能误判成上屏了）。"""

    def text(self, t: str) -> None:
        self.keys_log.append(f"text:{t}")


class TestTextInputChannel(_Base):
    """合班乙（README 四十.15.10 订正 1）：「自己写一句」的字走键入通道；
    上屏核对行说法是那句的前半截或后半截都算命中。"""

    def test_send_text_uses_input_channel(self):
        calls = {"input": [], "text": []}
        self.patch(asks.hc, "send_input",
                   lambda pane_id, text=None, keys=None: calls["input"].append(text))
        self.patch(asks.hc, "send_text",
                   lambda pane_id, t: calls["text"].append(t))
        asks._send_text("P1", "自己写的一句")
        self.assertEqual(calls["input"], ["自己写的一句"])   # 键入通道调一次
        self.assertEqual(calls["text"], [])                  # 发字通道零次

    def test_tail_only_on_screen_still_answers(self):
        # 输入框字数超框宽：屏上只显那句的末尾几个字——照样认得出、答成
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        fake = _TailAsker([QS_LUNCH], f, tail_at=6)
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        text = "今天中午想吃热腾腾的牛肉面"
        out = asks.answer_sync("P1", {"tool_use_id": "toolu_1",
                                      "answers": [{"question": QS_LUNCH["question"],
                                                   "labels": [], "text": text}]})
        self.assertTrue(out["ok"])
        self.assertEqual(out["answers"], {QS_LUNCH["question"]: text})
        f.unlink()

    def test_text_not_landed_502_no_enter(self):
        # 合班乙第二段第 0 步：那句恰好以选项说法结尾、字没上屏（高亮没动，还停在
        # 第 1 项「面条」）——只认高亮行就不误判，不回车替人交第一项
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        fake = _NoLandAsker([QS_LUNCH], f)
        for p in fake.attach():
            p.start()
            self._patches.append(p)
        out = asks.answer_sync("P1", {"tool_use_id": "toolu_1",
                                      "answers": [{"question": QS_LUNCH["question"],
                                                   "labels": [], "text": "我想吃米饭"}]})
        self.assertEqual(out.status_code, 502)
        body = json.loads(out.body)
        self.assertIn("认不出", body["detail"])
        self.assertEqual(_keys_of(fake), ["text:我想吃米饭"])   # 除了打字那一下零按键
        self.assertIsNone(fake.page_answers.get(0))            # 第一项没被替人交掉
        f.unlink()


class TestPendingQuestionGates(_Base):
    """合班乙（README 四十.15.10 订正 2）：这一格 blocked 且有待答提问时，clear 与
    prompt 回 409、一个键不发；只 blocked 没待答、或有待答但 idle 都照旧放行。"""

    def _patch_meta(self):
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))

    def _count_keys(self):
        calls = {"text": [], "keys": []}
        self.patch(studio_main.hc, "send_text", lambda pid, t: calls["text"].append(t))
        self.patch(studio_main.hc, "send_keys", lambda pid, *ks: calls["keys"].extend(ks))
        return calls

    def _fake_awake(self):
        seen = []

        async def fake_awake(_meta):
            seen.append(_meta)
            return {"awoke": False}

        self.patch(studio_main, "_ensure_awake", fake_awake)
        return seen

    def test_clear_blocked_with_pending_409(self):
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        self._patch_meta()
        calls = self._count_keys()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_clear("P1"))
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail, "这位伙伴在等您回答，先答了再新开对话")
        self.assertEqual(calls, {"text": [], "keys": []})   # 一个键都没发
        f.unlink()

    def test_prompt_blocked_with_pending_409(self):
        # 发话被拦（409、零按键、闸在 _ensure_awake 之前）；带 clear_first 的一例同样拦
        f = self.sess_ask()
        self.pane_state["agent_status"] = "blocked"
        self._patch_meta()
        calls = self._count_keys()
        seen = self._fake_awake()
        for clear_first in (False, True):
            body = studio_main.PromptBody(text="继续吧", clear_first=clear_first)
            with self.assertRaises(studio_main.HTTPException) as cm:
                asyncio.run(studio_main.api_pane_prompt("P1", body))
            self.assertEqual(cm.exception.status_code, 409)
            self.assertEqual(cm.exception.detail, "这位伙伴在等您回答，先答了再发话")
        self.assertEqual(calls, {"text": [], "keys": []})   # 一个键都没发（含清场键）
        self.assertEqual(seen, [])                          # 闸在 _ensure_awake 之前
        f.unlink()

    def test_clear_blocked_without_pending_409(self):
        # blocked 但记录里没有待答的提问（G1，README 四十.18.5）：blocked 就拦——
        # 第③类停下时清场会把回车敲进终端里的对话框、替人乱选。原来「照旧放行」的断言随闸改口径。
        f = self.sess_ask()
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_tool_result_rec("toolu_1", "ok",
                                      answers={QS_LUNCH["question"]: "米饭"}) + "\n")
        self.pane_state["agent_status"] = "blocked"
        self._patch_meta()
        calls = self._count_keys()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_clear("P1"))
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail,
                         "这位伙伴停下了，正在等您处理。到专业模式的终端里看它写了什么、按提示处理，处理完再新开对话")
        self.assertEqual(calls, {"text": [], "keys": []})   # 一个键都没发
        f.unlink()

    def test_prompt_pending_but_idle_proceeds(self):
        # 记录里带着没答的提问但席位 idle（恢复的旧会话）：发话照旧
        f = self.sess_ask()
        self.pane_state["agent_status"] = "idle"
        self._patch_meta()
        calls = self._count_keys()
        seen = self._fake_awake()
        body = studio_main.PromptBody(text="帮我接着看", clear_first=False)
        out = asyncio.run(studio_main.api_pane_prompt("P1", body))
        self.assertTrue(out["ok"])
        self.assertEqual(calls["text"], ["帮我接着看"])
        self.assertEqual(calls["keys"], ["enter"])
        self.assertEqual(len(seen), 1)   # 照旧走到 _ensure_awake
        f.unlink()


if __name__ == "__main__":
    unittest.main(verbosity=2)
