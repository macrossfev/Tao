#!/usr/bin/env python3
"""test_controls_offline.py - offline self-test for backend.controls
(tao-control-1224 #1). Injectable offline driver only: no browser, no CDP,
no desktop. Runs the exact submit/guard code the real WebDriver uses.

Covers (contract.md):
  - submit confirmed only on same-session new full text + visible reply
  - empty-draft-only fill; whitespace draft stopped
  - identity match (page/seat/session), active, uniqueness, editable/enabled
  - focus guards; review mode; stale node rejection
  - duplicate request never re-sent; unclear receipt -> unknown
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

TAO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(TAO_ROOT) not in sys.path:
    sys.path.insert(0, str(TAO_ROOT))

from backend.controls import (  # noqa: E402
    Journal, OfflineDriver, OfflineElement, OfflinePage, submit,
)

TEXT = "帮我盘一下今天的作业"
REPLY = "收到，这就办。"


def make_driver(page=None, **kw):
    page = page if page is not None else OfflinePage()
    page.replies = [REPLY]
    drv = OfflineDriver(page=page, confirm_timeout=0.3, poll_interval=0.02)
    drv.__enter__()
    drv._entered = True
    return drv, page


def expected_of(page, sid="sess-0001"):
    return {"page": page.title, "seat": page.seat, "session": sid,
            "field": "#prompt-input", "button": "#send-btn"}


class ControlsOfflineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tao-controls-test-")
        self.jpath = pathlib.Path(self.tmp) / "journal.jsonl"

    def journal(self):
        return Journal(self.jpath)

    def test_happy_path_confirmed(self):
        drv, page = make_driver()
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual(out["status"], "confirmed", out)
        self.assertEqual(page.send_count, 1)
        self.assertEqual(page.bubbles[0],
                        {"user": True, "kind": "user", "text": TEXT, "visible": True})
        self.assertEqual(page.bubbles[1],
                        {"user": False, "kind": "agent", "text": REPLY, "visible": True})
        statuses = [e["op"] + ":" + e.get("status", "") for e in Journal(self.jpath).entries()]
        self.assertEqual(statuses, ["claim:", "finalize:confirmed"])

    def test_draft_not_empty_stopped(self):
        drv, page = make_driver()
        page.field.value = "上一条旧稿"
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out["status"], out["reason"]), ("stopped", "draft_not_empty"))
        self.assertEqual(page.send_count, 0)

    def test_whitespace_draft_stopped(self):
        drv, page = make_driver()
        page.field.value = "   \n\t "
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out["status"], out["reason"]), ("stopped", "draft_whitespace"))
        self.assertEqual(page.send_count, 0)

    def test_focus_elsewhere_stopped(self):
        drv, page = make_driver()
        other = OfflineElement("#other-input", "textarea#other-input")
        page.extras.append(("other", other))
        page.focus = other
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out["status"], out["reason"]), ("stopped", "focus_elsewhere"))
        self.assertEqual(page.send_count, 0)

    def test_identity_mismatches_stopped(self):
        for key, mutate in (
            ("page_mismatch", lambda p: setattr(p, "title", "Tao · other-pack")),
            ("seat_mismatch", lambda p: setattr(p, "seat", "别人")),
            ("session_mismatch", lambda p: p.rows.clear()),
            ("page_inactive", lambda p: setattr(p, "window_focused", False)),
        ):
            with self.subTest(key):
                drv, page = make_driver()
                exp = expected_of(page)  # expected stays at the original identity
                mutate(page)
                jpath = pathlib.Path(self.tmp) / ("j-" + key + ".jsonl")
                out = submit(drv, exp, TEXT, Journal(jpath))
                self.assertEqual((out["status"], out["reason"]), ("stopped", key))
                self.assertEqual(page.send_count, 0)

    def test_ambiguous_target_stopped(self):
        drv, page = make_driver()
        dup = OfflineElement("#send-btn", "button#send-btn-dup", tag="button")
        page.extras.append(("dup", dup))
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out["status"], out["reason"]), ("stopped", "ambiguous_target"))
        self.assertEqual(page.send_count, 0)

    def test_button_disabled_stopped(self):
        drv, page = make_driver()
        page.button.disabled = True
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out["status"], out["reason"]), ("stopped", "button_not_enabled"))
        self.assertEqual(page.send_count, 0)

    def test_review_mode_stopped(self):
        drv, page = make_driver()
        page.reviewing = True
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out["status"], out["reason"]), ("stopped", "review_mode"))
        self.assertEqual(page.send_count, 0)

    def test_duplicate_request_never_resent(self):
        drv, page = make_driver()
        exp = expected_of(page)
        out1 = submit(drv, exp, TEXT, self.journal())
        self.assertEqual(out1["status"], "confirmed")
        clicks = page.click_count
        out2 = submit(drv, exp, TEXT, self.journal())
        self.assertEqual((out2["status"], out2["reason"]), ("stopped", "duplicate_request"))
        self.assertEqual(page.send_count, 1)
        self.assertEqual(page.click_count, clicks)  # nothing was clicked again

    def test_unclear_receipt_unknown_then_locked(self):
        drv, page = make_driver()
        page.replies = []  # user bubble lands, no visible reply -> unclear
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual(out["status"], "unknown")
        self.assertEqual(out["reason"], "confirm_unresolved")
        self.assertEqual(out["detail"], "confirm_timeout")
        self.assertEqual(page.send_count, 1)
        statuses = [e["op"] + ":" + e.get("status", "") for e in Journal(self.jpath).entries()]
        self.assertEqual(statuses, ["claim:", "finalize:unknown"])
        out2 = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual((out2["status"], out2["reason"]), ("stopped", "duplicate_request"))
        self.assertEqual(page.send_count, 1)  # never re-sent

    def test_stale_node_rejected_between_relocates(self):
        page = OfflinePage()
        page.replies = [REPLY]
        drv = OfflineDriver(page=page, confirm_timeout=0.2, poll_interval=0.02)
        drv.__enter__()
        calls = {"n": 0}
        orig = page.snapshot

        def snapshot(field_sel, button_sel):
            calls["n"] += 1
            if calls["n"] == 6:  # press()s second re-fetch (1 read + 3 fill before it)
                page.field.stable_id = "textarea#prompt-input-replaced"
            return orig(field_sel, button_sel)

        page.snapshot = snapshot
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual(out["status"], "stopped", out)
        self.assertEqual(out["reason"], "preclick_stale_node")
        self.assertEqual(page.send_count, 0)

    def test_hit_guard_overlay_stopped(self):
        drv, page = make_driver()
        page.overlay = "button"
        out = submit(drv, expected_of(page), TEXT, self.journal())
        self.assertEqual(out["reason"], "fill_refused:button_hit_guard")
        self.assertEqual(page.send_count, 0)

    def test_read_contract_shape(self):
        drv, page = make_driver()
        r = drv.read(expected_of(page))
        for key in ("page", "seat", "session", "active", "focus", "fields",
                    "buttons", "editable", "enabled", "field_id", "button_id", "value"):
            self.assertIn(key, r)
        self.assertEqual(r["page"], page.title)
        self.assertEqual(r["session"], "sess-0001")
        self.assertEqual(r["field_id"], "textarea#prompt-input")
        self.assertEqual(r["button_id"], "button#send-btn")
        self.assertTrue(r["active"])
        self.assertTrue(r["editable"] and r["enabled"])
        self.assertEqual((r["fields"], r["buttons"]), (1, 1))


class ControlsCliTest(unittest.TestCase):
    """bin/tao-control: default is read-only; offline driver runs the flow."""

    def test_default_is_readonly_usage(self):
        import subprocess
        cli = str(TAO_ROOT / "bin" / "tao-control")
        r = subprocess.run([sys.executable, cli], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)  # no command -> usage only, nothing touched
        self.assertIn("read", r.stdout.lower())

    def test_cli_offline_submit_roundtrip(self):
        import subprocess
        cli = str(TAO_ROOT / "bin" / "tao-control")
        tmp = tempfile.mkdtemp(prefix="tao-controls-cli-")
        scen = pathlib.Path(tmp) / "scen.json"
        exp = pathlib.Path(tmp) / "exp.json"
        jpath = pathlib.Path(tmp) / "j.jsonl"
        scen.write_text(json.dumps({"replies": ["好的"]}), encoding="utf-8")
        exp.write_text(json.dumps({
            "page": "Tao · ntd-default", "seat": "veda", "session": "sess-0001",
            "field": "#prompt-input", "button": "#send-btn"}), encoding="utf-8")
        r = subprocess.run(
            [sys.executable, cli, "--driver", "offline", "--scenario", str(scen),
             "submit", "--expected", str(exp), "--text", "离线单测一条",
             "--journal", str(jpath)],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("confirmed", r.stdout)
        self.assertTrue(jpath.exists())


# ---- round-2: independent fake driver + core-driven gates -----------------

from backend.controls.web import _reply_after_text  # noqa: E402
from backend.controls.offline import FIELD_XY, BUTTON_XY  # noqa: E402


class FakeDriver:
    """Independent fake driver like the r1 adapted tests: actions performed
    with NO guards at all. The core must stop bad states on its own reads."""

    def __init__(self, page, after_fill=None):
        self.page = page
        self.fail_reason = ""
        self.fill_calls = 0
        self.press_calls = 0
        self.after_fill = after_fill  # callable(page) run at the end of fill

    def read(self, expected):
        snap = self.page.snapshot(expected["field"], expected["button"])
        f, b = snap.get("field") or {}, snap.get("button") or {}
        sids = snap.get("sids") or []
        return {
            "ok": True,
            "page": snap.get("page", ""), "seat": snap.get("seat", ""),
            "session": sids[0] if len(sids) == 1 else "",
            "session_ambiguous": len(sids) != 1,
            "active": snap.get("active"), "reviewing": snap.get("reviewing"),
            "focus": snap.get("focus", ""),
            "fields": f.get("count", 0), "buttons": b.get("count", 0),
            "editable": bool(f.get("id")) and not f.get("disabled") and not f.get("readOnly"),
            "enabled": bool(b.get("id")) and not b.get("disabled"),
            "field_id": f.get("id", ""), "button_id": b.get("id", ""),
            "field_fp": f.get("fp", ""), "button_fp": b.get("fp", ""),
            "value": f.get("value", ""),
        }

    def fill(self, expected, text):
        self.fill_calls += 1
        self.page.click(*FIELD_XY)
        self.page.insert_text(text)
        if self.after_fill is not None:
            self.after_fill(self.page)
        return True

    def press(self, expected, text):
        self.press_calls += 1
        self.page.click(*BUTTON_XY)
        return True

    def confirm(self, expected, text):
        return _reply_after_text(self.page.snapshot(expected["field"], expected["button"]),
                                 text, 0)


class Round2CoreGateTest(unittest.TestCase):
    """Core (not driver) owns the gates: a guard-free fake driver cannot
    make submit click into a bad state."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tao-controls-r2-")

    def test_path_journal_accepted(self):
        page = OfflinePage()
        page.replies = [REPLY]
        out = submit(FakeDriver(page), expected_of(page), TEXT,
                     pathlib.Path(self.tmp) / "j.jsonl")  # contract: pathlib.Path
        self.assertEqual(out["status"], "confirmed", out)
        recs = Journal(pathlib.Path(self.tmp) / "j.jsonl").entries()
        self.assertEqual([(e["op"], e.get("status", "")) for e in recs],
                         [("claim", ""), ("finalize", "confirmed")])

    def test_journal_object_still_accepted(self):
        page = OfflinePage()
        page.replies = [REPLY]
        out = submit(FakeDriver(page), expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j2.jsonl"))
        self.assertEqual(out["status"], "confirmed", out)

    def test_fake_driver_nonempty_draft_core_stops_before_fill(self):
        page = OfflinePage()
        page.field.value = "上一条旧稿"
        fake = FakeDriver(page)
        out = submit(fake, expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j3.jsonl"))
        self.assertEqual((out["status"], out["reason"]), ("stopped", "draft_not_empty"))
        self.assertEqual((fake.fill_calls, fake.press_calls), (0, 0))
        self.assertEqual(page.click_count, 0)  # nothing was clicked at all

    def test_fake_driver_focus_elsewhere_core_stops_before_fill(self):
        page = OfflinePage()
        other = OfflineElement("#other-input", "textarea#other-input")
        page.extras.append(("other", other))
        page.focus = other
        fake = FakeDriver(page)
        out = submit(fake, expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j4.jsonl"))
        self.assertEqual((out["status"], out["reason"]), ("stopped", "focus_elsewhere"))
        self.assertEqual((fake.fill_calls, fake.press_calls), (0, 0))

    def test_core_postfill_read_catches_focus_loss(self):
        page = OfflinePage()
        page.replies = [REPLY]

        def blur(page):  # driver typed the text but focus moved away
            page.focus = None

        fake = FakeDriver(page, after_fill=blur)
        out = submit(fake, expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j5.jsonl"))
        self.assertEqual(out["reason"], "fill_verify_focus_lost")
        self.assertEqual(fake.press_calls, 0)  # click forbidden
        self.assertEqual(page.send_count, 0)

    def test_same_id_changed_node_stopped(self):
        page = OfflinePage()
        page.replies = [REPLY]

        def swap_node(page):  # remount: same selector+id, fresh node (attrs differ)
            fresh = OfflineElement("#prompt-input", "textarea#prompt-input")
            fresh.value = page.field.value  # draft restored, node is new
            fresh.attrs = {"placeholder": "re-set"}
            page.field = fresh

        fake = FakeDriver(page, after_fill=swap_node)
        out = submit(fake, expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j6.jsonl"))
        self.assertEqual(out["reason"], "fill_verify_stale_node")
        self.assertEqual(fake.press_calls, 0)
        self.assertEqual(page.send_count, 0)


class Round2ConfirmPurityTest(unittest.TestCase):
    """confirm counts only a REAL visible assistant reply: hidden, system or
    empty placeholder bubbles never confirm."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tao-controls-r2c-")

    def _submit(self, replies):
        page = OfflinePage()
        page.replies = replies
        out = submit(OfflineDriver(page=page, confirm_timeout=0.2, poll_interval=0.02),
                     expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        return out, page

    def test_hidden_reply_not_confirmed(self):
        out, page = self._submit([{"text": "好的", "visible": False}])
        self.assertEqual((out["status"], out["reason"]), ("unknown", "confirm_unresolved"))
        self.assertEqual(out["detail"], "confirm_timeout")
        self.assertEqual(page.send_count, 1)  # sent, receipt unclear -> unknown

    def test_empty_system_bubble_not_confirmed(self):
        out, page = self._submit([{"text": "   ", "visible": True}])
        self.assertEqual((out["status"], out["reason"]), ("unknown", "confirm_unresolved"))

    def test_visible_reply_confirmed(self):
        out, page = self._submit([{"text": "好的", "visible": True}])
        self.assertEqual(out["status"], "confirmed", out)


class Round3AdapterTest(unittest.TestCase):
    """Web-adapter semantics (round 3): reply purity + real node identity."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tao-controls-r3-")

    def _drv(self, page):
        d = OfflineDriver(page=page, confirm_timeout=0.15, poll_interval=0.02)
        d.__enter__()
        return d

    def _submit(self, replies, bubbles=None):
        page = OfflinePage()
        page.replies = replies
        for kind, text, visible in (bubbles or []):
            page.bubbles.append({"user": kind == "user", "kind": kind,
                                 "text": text, "visible": visible})
        out = submit(self._drv(page), expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        return out, page

    def test_system_reply_not_confirmed(self):
        out, page = self._submit([], bubbles=[("user", TEXT, True),
                                              ("system", "系统提示：已收到", True)])
        self.assertEqual((out["status"], out["reason"]), ("unknown", "confirm_unresolved"))

    def test_live_draft_not_confirmed(self):
        out, page = self._submit([], bubbles=[("user", TEXT, True),
                                              ("agent_draft", "正在生成的临时草稿…", True)])
        self.assertEqual((out["status"], out["reason"]), ("unknown", "confirm_unresolved"))

    def test_ask_button_card_not_confirmed(self):
        out, page = self._submit([], bubbles=[("user", TEXT, True),
                                              ("ask", "确认 y / 拒绝 n", True)])
        self.assertEqual((out["status"], out["reason"]), ("unknown", "confirm_unresolved"))

    def test_old_reply_before_text_not_confirmed(self):
        out, page = self._submit([], bubbles=[("agent", "旧回复", True),
                                              ("user", TEXT, True)])
        self.assertEqual((out["status"], out["reason"]), ("unknown", "confirm_unresolved"))

    def test_committed_agent_after_text_confirmed(self):
        # old unrelated bubbles first; the send adds TEXT then the reply
        out, page = self._submit(["真实回复正文"],
                                 bubbles=[("agent", "旧回复", True),
                                          ("user", "别的旧话", True)])
        self.assertEqual(out["status"], "confirmed", out)

    def test_same_node_resize_allowed(self):
        # autoGrow: style height changes with content; same node must pass
        page = OfflinePage()
        page.replies = [REPLY]

        def grow(pg):  # multiline: style attr changes, geometry grows
            pg.field.attrs["style"] = "height: 56px"
            pg.field.rect = (10, 10, 200, 80)

        fake = FakeDriver(page, after_fill=grow)
        out = submit(fake, expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "confirmed", out)  # no stale_node

    def test_move_refetches_hit_point(self):
        # button moved between fill and press: press must click the NEW center
        page = OfflinePage()
        page.replies = [REPLY]
        calls = {"n": 0}
        orig = page.snapshot

        def snapshot(field_sel, button_sel):
            calls["n"] += 1
            if calls["n"] == 4:  # press()s first re-fetch: button has moved
                page.button.rect = (300, 200, 80, 24)
            return orig(field_sel, button_sel)

        page.snapshot = snapshot
        out = submit(self._drv(page) if False else OfflineDriver(
            page=page, confirm_timeout=0.3, poll_interval=0.02),
            expected_of(page), TEXT, Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "confirmed", out)  # fresh coords hit
        self.assertEqual(page.send_count, 1)

    def test_identity_signal_insufficient_stops(self):
        page = OfflinePage()
        page.replies = [REPLY]
        # matches the locator but has no id and no stable attrs
        page.field = OfflineElement("#prompt-input", "textarea")
        drv = self._drv(page)
        r = drv.read(expected_of(page))  # adapter-level signal (core untouched)
        self.assertFalse(r["ok"])
        self.assertIn("node_identity_insufficient", r.get("detail", ""))
        out = submit(drv, expected_of(page), TEXT,
                     Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "stopped", out)
        self.assertEqual(out["reason"], "unreadable")


if __name__ == "__main__":
    unittest.main()
