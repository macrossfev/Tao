#!/usr/bin/env python3
"""ASK-1 班单测（自研席位提问闭环，2026-12-18）：自研席位（tao 引擎，herdr 恒不报 agent_session_value）
提问挂着时后端给 blocked、清场与发话的闸认得它、页面作答后端替人把答案打成一 行字。

A  backend/main.py：_tao_session_path／_tao_ask_is_live／_tao_pending_question——当前会话文件里
   这一位进程留下的、还没拿到结果的 AskUserQuestion 才算在等；pane_telemetry（快照）与 pane_payload
   （读接口）这时给 blocked，答完就不再 blocked；上一任进程留下的半截记录不算（第 01～07 条）。
B  backend/main.py：_verify_seats_back 认得前台有 tao-agent 的格（原先只认 herdr 报的 agent）（第 08～09 条）。
C  backend/asks.py：pending_question 对自研席位取得到；_answer_guarded 自研分支——单选打序号、
   多选打「1,3」、自己写的打原句，不发方向键；认不出提问卡不打字；以记录为准（504）；
   半截记录、不在等回答都拦（第 10～19 条）。

纪律：不发 HTTP、不碰真实数据目录（APP_DIR／SEATS_PATH／AUDIT_PATH 指临时目录），沿 test_v0290_anchor 口径；
跑法（容器内）：python3 tests/test_v0290_asks_tao.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import asks  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402

S_TAO = "55555555-5555-5555-5555-555555555555"
TID = "toolu_ask1"
PANE = "w2:p2"
TS_ASK = "2026-12-18T08:00:00.000Z"      # 提问记下的时刻
TS_ANS = "2026-12-18T08:00:03.000Z"
NB = datetime.fromisoformat(TS_ASK.replace("Z", "+00:00")).timestamp() - 10.0   # 这一任进程比提问早 10 秒起来

Q_SINGLE = {"question": "晚饭吃啥", "multiSelect": False,
            "options": [{"label": "米饭", "description": "管饱"}, {"label": "面条", "description": ""}]}
Q_MULTI = {"question": "周末干啥", "multiSelect": True,
           "options": [{"label": "跑步"}, {"label": "游泳"}, {"label": "睡觉"}]}

SCREEN = "❓ [提问卡] 晚饭吃啥\n  1. 米饭（管饱）\n  2. 面条\n回复编号或直接输入文字："


def _ask_rec(q, ts=TS_ASK, tid=TID):
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {"content": [
        {"type": "tool_use", "id": tid, "name": "AskUserQuestion", "input": {"questions": [q]}}]}},
        ensure_ascii=False)


def _ans_rec(q, resolved, ts=TS_ANS, tid=TID, declined=False):
    block = {"type": "tool_result", "tool_use_id": tid, "content": resolved}
    if declined:
        block["is_error"] = True
    rec = {"type": "user", "timestamp": ts, "message": {"content": [block]}}
    if not declined:
        rec["toolUseResult"] = {"answers": {q["question"]: resolved}}
    return json.dumps(rec, ensure_ascii=False)


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


class _Base(unittest.TestCase):
    def setUp(self):
        self._patches = []
        self._old_app = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        for mod, name, val in (
                (studio_main, "SEATS_PATH", Path(self._tmp.name) / "data" / "seats.json"),
                (studio_main, "AUDIT_PATH", Path(self._tmp.name) / "data" / "audit.jsonl")):
            self._patches.append(mock.patch.object(mod, name, val))
            self._patches[-1].start()
        Path(self._tmp.name, "data").mkdir()
        self.sess_dir = Path(self._tmp.name) / "sess"
        self.sess_dir.mkdir()
        self.argv = self.sess_dir / ("%s.jsonl" % S_TAO)
        studio_main._ask_tao_cache.clear()
        studio_main._tao_argv_cache.clear()
        self.audit = []
        self.patch(asks, "_audit", lambda action, pid, detail: self.audit.append((action, detail)))

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def patch(self, obj, name, val):
        self._patches.append(mock.patch.object(obj, name, val))
        self._patches[-1].start()

    def write_session(self, *lines):
        self.argv.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.argv

    def tao_seat(self, q=Q_SINGLE, answered=None, not_before=NB):
        """摆一个自研席位：前台 tao-agent、argv 文件就位、会话文件里一张提问卡。answered＝'答完的那句' 或 'declined'。"""
        lines = [_ask_rec(q)]
        if answered == "declined":
            lines.append(_ans_rec(q, "用户没有作答，这一轮已停下", declined=True))
        elif answered:
            lines.append(_ans_rec(q, answered))
        self.write_session(*lines)
        self.patch(studio_main, "pane_fg_engine", lambda pid: "tao")
        self.patch(studio_main, "_tao_argv_session_file", lambda pid: str(self.argv))
        self.patch(studio_main, "_tao_not_before", lambda pid: not_before)
        self.patch(studio_main, "_tao_seat_status", lambda pid: "idle")
        self.patch(studio_main, "_tao_turn_active", lambda pid: False)
        return {"pane_id": PANE, "agent_session_value": "", "agent": None, "agent_status": "unknown",
                "engine": "tao", "pane": PANE}


# ================================================================ A：在等回答的判据与 blocked

class TestAPending(_Base):
    def test_01_session_path_follows_argv_file(self):
        self.write_session(_ask_rec(Q_SINGLE))
        self.patch(studio_main, "_tao_argv_session_file", lambda pid: str(self.argv))
        self.patch(studio_main, "_tao_not_before", lambda pid: NB)
        self.assertEqual(studio_main._tao_session_path(PANE), self.argv)
        self.argv.unlink()
        self.assertIsNone(studio_main._tao_session_path(PANE), "会话文件还没建：拿不到")
        self.patch(studio_main, "_tao_argv_session_file", lambda pid: "")
        self.assertIsNone(studio_main._tao_session_path(PANE), "没有 argv 锚：拿不到")

    def test_02_ask_is_live_needs_this_process_and_tao_foreground(self):
        self.tao_seat()
        pq = {"tool_use_id": TID, "questions": [], "ts": TS_ASK}
        self.assertTrue(studio_main._tao_ask_is_live(PANE, pq))
        self.assertFalse(studio_main._tao_ask_is_live(PANE, None))
        self.patch(studio_main, "pane_fg_engine", lambda pid: "")       # 前台不是 tao-agent
        self.assertFalse(studio_main._tao_ask_is_live(PANE, pq))
        self.patch(studio_main, "pane_fg_engine", lambda pid: "tao")
        self.assertFalse(studio_main._tao_ask_is_live(PANE, {"ts": "不是时间"}), "记录没有时间：不算在等")

    def test_03_telemetry_blocked_while_question_pending_then_idle(self):
        pane = self.tao_seat()
        seat = {"engine": "tao", "role_type": "solo", "model": "m", "effort": "high"}
        out = studio_main.pane_telemetry(pane, seat)
        self.assertEqual(out["agent_status"], "blocked", "提问挂着：这一席在等回答")
        self.assertEqual(out["self_session_id"], S_TAO, "自研会话锚照旧给")
        self.assertIsNotNone(studio_main._tao_pending_question(PANE))
        # 答完了：记录里多一条 tool_result → 不再 blocked，回到心跳补出的 idle
        with self.argv.open("a", encoding="utf-8") as f:
            f.write(_ans_rec(Q_SINGLE, "米饭") + "\n")
        time.sleep(0.6)   # 整份解析最多每 0.5 秒一回
        studio_main._ask_tao_cache.pop(PANE, None)
        out = studio_main.pane_telemetry(pane, seat)
        self.assertEqual(out["agent_status"], "idle")
        self.assertIsNone(studio_main._tao_pending_question(PANE))

    def test_04_telemetry_not_blocked_for_previous_process_record(self):
        pane = self.tao_seat(not_before=_epoch(TS_ANS) + 60.0)   # 这一任进程比提问晚起来：半截记录不算
        seat = {"engine": "tao", "role_type": "solo", "model": "m", "effort": "high"}
        self.assertEqual(studio_main.pane_telemetry(pane, seat)["agent_status"], "idle")
        self.assertIsNone(studio_main._tao_pending_question(PANE))

    def test_05_telemetry_declined_question_is_not_blocked(self):
        pane = self.tao_seat(answered="declined")   # 没作答（这一轮被停下／来的是命令）：工具结果带错标
        seat = {"engine": "tao", "role_type": "solo", "model": "m", "effort": "high"}
        self.assertEqual(studio_main.pane_telemetry(pane, seat)["agent_status"], "idle")

    def test_06_telemetry_keeps_working_when_no_question(self):
        pane = self.tao_seat(answered="米饭")
        self.patch(studio_main, "_tao_seat_status", lambda pid: "working")
        seat = {"engine": "tao", "role_type": "solo", "model": "m", "effort": "high"}
        self.assertEqual(studio_main.pane_telemetry(pane, seat)["agent_status"], "working")

    def test_07_pane_payload_blocked_with_pending_question(self):
        pane = self.tao_seat()
        self.patch(studio_main, "pane_meta", lambda pid: dict(pane))
        self.patch(studio_main.hc, "read_pane", lambda *a, **k: "")
        payload = studio_main.pane_payload(PANE)
        self.assertEqual(payload["agent_status"], "blocked")
        self.assertEqual((payload.get("pending_question") or {}).get("tool_use_id"), TID)
        qs = (payload.get("pending_question") or {}).get("questions") or []
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0].get("question"), Q_SINGLE["question"])
        self.assertIs(payload.get("source"), "jsonl")

    def test_07b_pane_payload_drops_blocked_as_soon_as_answer_lands(self):
        # 刚答完、快照那份缓存（最多晚半秒）还写着 blocked：读接口按自己当场解析的结果定——
        # 不再 blocked，免得页面出一下「等您处理」的提醒卡（在等回答却没有提问卡）
        pane = self.tao_seat()
        self.patch(studio_main, "pane_meta", lambda pid: dict(pane, agent_status="blocked"))
        self.patch(studio_main.hc, "read_pane", lambda *a, **k: "")
        self.assertEqual(studio_main.pane_payload(PANE)["agent_status"], "blocked")
        with self.argv.open("a", encoding="utf-8") as f:
            f.write(_ans_rec(Q_SINGLE, "米饭") + "\n")
        payload = studio_main.pane_payload(PANE)          # 不等缓存过期，当场读
        self.assertIsNone(payload.get("pending_question"))
        self.assertEqual(payload["agent_status"], "idle")


# ================================================================ B：回席核对认得自研席位

class TestBVerify(_Base):
    def test_08_verify_accepts_tao_foreground_without_herdr_agent(self):
        todo = [(PANE, "solo1")]
        self.patch(studio_main, "RELAUNCH_VERIFY_SECONDS", 1)   # 判据错了也只多等 1 秒，别干等 25 秒
        self.patch(studio_main, "_agent_panes", lambda: set())          # herdr 一个 agent 都不报
        self.patch(studio_main, "pane_fg_engine", lambda pid: "tao")    # 但前台有 tao-agent
        self.assertEqual(studio_main._verify_seats_back(todo, 1), [], "自研席位回来了就不该再等、再重启")
        self.patch(studio_main, "_agent_panes", lambda: None)           # 快照读不到：照旧不拦
        self.assertEqual(studio_main._verify_seats_back(todo, 1), [])

    def test_09_verify_still_reports_seat_that_did_not_come_back(self):
        todo = [(PANE, "solo1")]
        self.patch(studio_main, "RELAUNCH_VERIFY_SECONDS", 0)
        self.patch(studio_main, "_agent_panes", lambda: set())
        self.patch(studio_main, "pane_fg_engine", lambda pid: "")       # 前台没有 tao-agent
        out = studio_main._verify_seats_back(todo, 1)
        self.assertEqual([x.get("pane_id") for x in out], [PANE])
        # UX20-2b1：快照残留 agent 字段不算成功——实时前台不是 tao 就保留 pending
        self.patch(studio_main, "_agent_panes", lambda: {PANE})
        self.assertEqual([x.get("pane_id") for x in
                          studio_main._verify_seats_back(todo, 1)], [PANE])


# ================================================================ C：闸与作答

class _AnswerBase(_Base):
    def arm(self, q=Q_SINGLE, status="blocked", live=True, screen=SCREEN, record=True, engine="tao"):
        pane = self.tao_seat(q)
        self.patch(studio_main, "pane_meta", lambda pid: dict(pane, agent_status=status, engine=engine))
        if not live:
            self.patch(studio_main, "_tao_pending_question", lambda pid: None)
        if engine != "tao":
            self.patch(studio_main, "pane_fg_engine", lambda pid: "claude")
        self.sent = []
        self.keys = []

        def send_line(pid, text):
            self.sent.append((pid, text))
            if record:   # 引擎的口径：答完往会话文件记一条带 toolUseResult 的 tool_result
                opts = [o["label"] for o in q.get("options") or []]
                parts = [p.strip() for p in text.replace("，", ",").split(",")]
                numbered = bool(opts) and all(p.isdigit() and 1 <= int(p) <= len(opts) for p in parts)
                picks = [int(p) for p in parts] if numbered else []
                one_of = len(picks) == 1 or (bool(q.get("multiSelect")) and len(picks) > 1)
                resolved = ", ".join(opts[n - 1] for n in picks) if numbered and one_of else text
                with self.argv.open("a", encoding="utf-8") as f:
                    f.write(_ans_rec(q, resolved) + "\n")

        self.patch(asks, "read_screen_text", lambda pid, lines=80: screen)
        self.patch(asks, "_send_answer_line", send_line)
        self.patch(asks, "_send_key", lambda pid, key: self.keys.append(key))

    def answer(self, q, labels=None, text=""):
        return asks._answer_guarded(PANE, {"tool_use_id": TID, "answers": [
            {"question": q["question"], "labels": labels or [], "text": text}]}, studio_main)


class TestCAnswer(_AnswerBase):
    def test_10_pending_question_gate_sees_self_engine_seat(self):
        self.tao_seat()
        self.patch(studio_main, "pane_meta", lambda pid: {"agent_session_value": ""})
        self.patch(studio_main, "_tao_pending_question", lambda pid: {"tool_use_id": TID, "questions": [Q_SINGLE]})
        pq = asks.pending_question(PANE)
        self.assertEqual((pq or {}).get("tool_use_id"), TID, "清场、发话的闸对自研席位也看得到这张卡")
        self.patch(studio_main, "_tao_pending_question", lambda pid: None)
        self.assertIsNone(asks.pending_question(PANE))

    def test_11_single_choice_types_option_number(self):
        self.arm()
        out = self._answer_guarded_ok(Q_SINGLE, ["米饭"])
        self.assertEqual(out, {"ok": True, "answers": {"晚饭吃啥": "米饭"}})
        self.assertEqual(self.sent, [(PANE, "1")], "单选：打所选项在选项里的序号")
        self.assertEqual(self.keys, [], "自研席位没有选择器：一个方向键都不发")

    def test_12_multi_choice_types_numbers_in_option_order(self):
        self.arm(Q_MULTI)
        out = self._answer_guarded_ok(Q_MULTI, ["睡觉", "跑步"])
        self.assertEqual(out, {"ok": True, "answers": {"周末干啥": "跑步, 睡觉"}}, "记录按选项顺序用「, 」拼")
        self.assertEqual(self.sent, [(PANE, "1,3")], "多选：按选项顺序的序号用逗号连")

    def test_13_free_text_types_the_sentence(self):
        self.arm()
        out = self._answer_guarded_ok(Q_SINGLE, [], "我 自己写的一句  答案\n换行也不要 ")
        self.assertEqual(out, {"ok": True, "answers": {"晚饭吃啥": "我 自己写的一句 答案 换行也不要"}}, "以记录为准")
        self.assertEqual(self.sent, [(PANE, "我 自己写的一句 答案 换行也不要")],
                         "自己写的：那句压成一行（空白收成单个空格、去首尾），与规矩 2 的期望同一个口径")

    def test_14_free_text_question_without_options(self):
        q = {"question": "叫什么名字", "multiSelect": False, "options": []}
        self.arm(q)
        self._answer_guarded_ok(q, [], "  小 Tao  ")

    def _answer_guarded_ok(self, q, labels, text=""):
        out = self.answer(q, labels, text)
        self.assertTrue(isinstance(out, dict) and out.get("ok") is True, out)
        self.assertEqual([a for a, _d in self.audit if a == "ask.answer" and _d.get("ok")],
                         ["ask.answer"], "成了一笔审计")
        self.assertEqual([a for a, _d in self.audit if a == "ask.key"], ["ask.key"], "打字记一笔 ask.key")
        return out

    def test_15_no_typing_when_card_not_on_screen(self):
        self.arm(screen="别的画面\n$ ", record=False)
        with self.assertRaises(Exception) as cm:
            self.answer(Q_SINGLE, ["米饭"])
        self.assertEqual(getattr(cm.exception, "status_code", None), 409)
        self.assertIn("没认出提问的画面", str(cm.exception.detail))
        self.assertEqual(self.sent, [], "认不出画面：一个字都不打")

    def test_16_504_when_record_does_not_update(self):
        self.arm(record=False)
        self.patch(asks, "SETTLE_TIMEOUT_S", 0)
        out = self.answer(Q_SINGLE, ["米饭"])
        self.assertEqual(getattr(out, "status_code", None), 504, "按了键（打了字），没等到对话记录更新")
        self.assertEqual(self.sent, [(PANE, "1")])

    def test_17_stale_record_is_denied_before_typing(self):
        self.arm(live=False)   # 半截记录（不是这一任进程的）／没有待答的提问
        with self.assertRaises(Exception) as cm:
            self.answer(Q_SINGLE, ["米饭"])
        self.assertEqual(getattr(cm.exception, "status_code", None), 409)
        self.assertIn("不在等回答", str(cm.exception.detail))
        self.assertEqual(self.sent, [])

    def test_17b_seat_not_waiting_is_denied_before_typing(self):
        self.arm(status="working")   # 记录里有卡、这一格却不是在等回答
        with self.assertRaises(Exception) as cm:
            self.answer(Q_SINGLE, ["米饭"])
        self.assertEqual(getattr(cm.exception, "status_code", None), 409)
        self.assertIn("不是在等回答", str(cm.exception.detail))
        self.assertEqual(self.sent, [])

    def test_18_declined_in_record_is_502(self):
        q = Q_SINGLE

        def send_line(pid, text):
            self.sent.append((pid, text))
            with self.argv.open("a", encoding="utf-8") as f:
                f.write(_ans_rec(q, "用户没有作答，这一轮已停下", declined=True) + "\n")

        self.arm(record=False)
        self.patch(asks, "_send_answer_line", send_line)
        out = self.answer(q, ["米饭"])
        self.assertEqual(getattr(out, "status_code", None), 502, "被记成拒答：按了键，但没答成")

    def test_19_answer_line_rules(self):
        f = asks._tao_answer_line
        self.assertEqual(f([Q_SINGLE], [{"question": "晚饭吃啥", "labels": ["面条"], "text": ""}]), "2")
        self.assertEqual(f([Q_MULTI], [{"question": "周末干啥", "labels": ["睡觉", "跑步"], "text": ""}]), "1,3")
        self.assertEqual(f([Q_SINGLE], [{"question": "晚饭吃啥", "labels": [], "text": "  随便 都行 "}]), "随便 都行")
        self.assertIsNone(f([Q_SINGLE, Q_MULTI], []), "引擎只做一道题")
        self.assertIsNone(f([Q_SINGLE], [{"question": "别的题", "labels": ["米饭"], "text": ""}]), "题对不上")
        self.assertIsNone(f([Q_SINGLE], [{"question": "晚饭吃啥", "labels": ["不在选项里"], "text": ""}]))
        self.assertIsNone(f([Q_SINGLE], [{"question": "晚饭吃啥", "labels": [], "text": ""}]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
