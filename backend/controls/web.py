"""web.py - WebDriver: real web page driver over CDP.

Reads are pure-DOM snapshots via Runtime.evaluate (contract: read-only control
state, no page functions). All actions are native browser input via the CDP
Input domain: mouse clicks and IME-style text insertion. Locators come from
expected['field']/expected['button'] (generic core); identity anchors (seat,
session rail, stream) come from the page template.
"""

from __future__ import annotations

import json
import time

from .cdp import Cdp, CdpError
from .selectors import TAO_TEMPLATE


def build_read_expression(template, field_sel, button_sel):
    """Pure read-only snapshot expression (no mutation, no page calls)."""
    t_json = json.dumps(template["selectors"], ensure_ascii=False)
    f_json = json.dumps(field_sel, ensure_ascii=False)
    b_json = json.dumps(button_sel, ensure_ascii=False)
    return (
        "(() => {\n"
        "  const T = " + t_json + ";\n"
        "  const FIELD = " + f_json + ";\n"
        "  const BUTTON = " + b_json + ";\n"
        "  const idOf = (el) => {\n"
        "    if (!el) return '';\n"
        "    if (el === document.documentElement) return 'html';\n"
        "    if (el === document.body) return '';\n"
        "    if (el.id) return el.tagName.toLowerCase() + '#' + el.id;\n"
        "    const parts = [];\n"
        "    let n = el;\n"
        "    while (n && n !== document.body) {\n"
        "      if (n.id) { parts.unshift(n.tagName.toLowerCase() + '#' + n.id); break; }\n"
        "      let i = 1, s = n;\n"
        "      while ((s = s.previousElementSibling)) i++;\n"
        "      parts.unshift(n.tagName.toLowerCase() + ':nth-of-type(' + i + ')');\n"
        "      n = n.parentElement;\n"
        "    }\n"
        "    return parts.join('>');\n"
        "  };\n"
        "  const fpOf = (el) => {\n    if (!el) return '';\n    const parts = [];\n    let n = el;\n    while (n && n !== document.body) {\n      let i = 1, s = n;\n      while ((s = s.previousElementSibling)) i++;\n      parts.unshift(n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') + ':nth-of-type(' + i + ')');\n      n = n.parentElement;\n    }\n    const stableAttrs = Array.from(el.attributes || []).filter((a) => a.name !== 'style');\n    const attrs = stableAttrs.map((a) => a.name + '=' + a.value).sort().join(';');\n    const cls = (el.getAttribute && el.getAttribute('class')) || '';\n    return parts.join('>') + '|' + el.tagName + '|' + cls + '|' + attrs;\n  };\n  const sigOf = (el) => {\n    if (!el) return 'none';\n    if (el.id) return 'id';\n    const stable = Array.from(el.attributes || []).filter((a) => a.name !== 'style' && a.name !== 'class');\n    return stable.length ? 'attrs' : 'none';\n  };\n  const q = (sel) => document.querySelector(sel);\n"
        "  const nAll = (sel) => document.querySelectorAll(sel).length;\n"
        "  const hittable = (el) => {\n"
        "    const r = el.getBoundingClientRect();\n"
        "    if (!(r.width > 0 && r.height > 0)) return {ok: false, x: 0, y: 0};\n"
        "    const cx = Math.round(r.left + r.width / 2), cy = Math.round(r.top + r.height / 2);\n"
        "    const h = document.elementFromPoint(cx, cy);\n"
        "    return {ok: !!h && (h === el || el.contains(h)), x: cx, y: cy};\n"
        "  };\n"
        "  const fe = q(FIELD), be = q(BUTTON);\n"
        "  const fh = fe ? hittable(fe) : null;\n"
        "  const bh = be ? hittable(be) : null;\n"
        "  const rows = Array.from(document.querySelectorAll(T.conv_row)).map((r) => ({\n"
        "    sid: r.getAttribute(T.conv_state_attr === 'data-ui-state' ? 'data-ui-sid' : 'data-ui-sid') || '',\n"
        "    state: r.getAttribute(T.conv_state_attr) || '',\n"
        "    title: (r.querySelector(T.conv_title) || {textContent: ''}).textContent || '',\n"
        "  }));\n"
        "  const currents = rows.filter((r) => r.state === T.conv_state_current && r.sid);\n"
        "  const sids = Array.from(new Set(currents.map((r) => r.sid)));\n"
        "  const stream = q(T.stream);\n"
        "  const kindOf = (b) => b.classList.contains('user') ? 'user'\n"
        "    : b.classList.contains('agent') ? (b.classList.contains('live-draft') ? 'agent_draft' : 'agent')\n"
        "    : b.classList.contains('ask') ? 'ask'\n"
        "    : 'system';\n"
        "  const bubbles = stream ? Array.from(stream.querySelectorAll(T.bubble)).map((b) => ({\n"
        "    user: b.classList.contains('user'),\n"
        "    kind: kindOf(b),\n"
        "    visible: !!(b.offsetParent || (b.getClientRects && b.getClientRects().length)),\n"
        "    text: b.textContent || '',\n"
        "  })) : [];\n"
        "  return {\n"
        "    ok: true,\n"
        "    page: document.title || '',\n"
        "    seat: (q(T.seat) || {textContent: ''}).textContent.trim(),\n"
        "    reviewing: !!q(T.review_head),\n"
        "    sids: sids,\n"
        "    session_title: currents.length ? currents[0].title : '',\n"
        "    field: fe ? {\n"
        "      count: nAll(FIELD), id: idOf(fe), value: fe.value || '', fp: fpOf(fe), sig: sigOf(fe),\n"
        "      disabled: !!fe.disabled, readOnly: !!fe.readOnly,\n"
        "      hitOk: fh.ok, x: fh.x, y: fh.y,\n"
        "    } : {count: nAll(FIELD)},\n"
        "    button: be ? {\n"
        "      count: nAll(BUTTON), id: idOf(be), disabled: !!be.disabled, fp: fpOf(be), sig: sigOf(be),\n"
        "      hitOk: bh.ok, x: bh.x, y: bh.y,\n"
        "    } : {count: nAll(BUTTON)},\n"
        "    focus: idOf(document.activeElement),\n"
        "    active: (document.visibilityState === 'visible') && document.hasFocus(),\n"
        "    bubbles: bubbles,\n"
        "  };\n"
        "})()\n"
    )


class WebDriver:
    """Real web page driver. One CDP session to one exact target."""

    def __init__(self, template=None, port=None, target_id=None,
                 confirm_timeout=20.0, poll_interval=0.5, call_timeout=5.0):
        self.template = template or TAO_TEMPLATE
        self.port = port
        self.target_id = target_id
        self.confirm_timeout = float(confirm_timeout)
        self.poll_interval = float(poll_interval)
        self.call_timeout = float(call_timeout)
        self.fail_reason = ""
        self._cdp = None

    # context manager: hold one CDP session for the whole submit flow
    def __enter__(self):
        self._cdp = Cdp(self.port, self.target_id,
                        call_timeout=self.call_timeout).connect()
        return self

    def __exit__(self, *exc):
        if self._cdp is not None:
            self._cdp.close()
            self._cdp = None
        return False

    def _bind_nodes(self, expected):
        """Real node identity (backendNodeId) for (field, button)."""
        return (self._cdp.node_backend_id(expected["field"]),
                self._cdp.node_backend_id(expected["button"]))

    def _dispatch_click(self, x, y):
        self._cdp.native_click(x, y)

    def _dispatch_text(self, text):
        self._cdp.native_text(text)

    def _fail(self, reason):
        self.fail_reason = reason
        return False

    def _snapshot(self, expected):
        expr = build_read_expression(self.template, expected["field"], expected["button"])
        snap = self._cdp.eval_read(expr)
        if not isinstance(snap, dict) or not snap.get("ok"):
            raise CdpError("snapshot not ok")
        return snap

    def _identity(self, snap):
        sids = snap.get("sids") or []
        session = sids[0] if len(sids) == 1 else ""
        return snap.get("page", ""), snap.get("seat", ""), session

    def read(self, expected):
        """Contract read: identity + control state, all from one snapshot."""
        snap = self._snapshot(expected)
        fsig = (snap.get("field") or {}).get("sig", "id")
        bsig = (snap.get("button") or {}).get("sig", "id")
        if fsig == "none" or bsig == "none":
            return {"ok": False,
                    "detail": "node_identity_insufficient:"
                              + ("field" if fsig == "none" else "button")}
        try:
            fbn, bbn = self._bind_nodes(expected)
        except CdpError as exc:
            return {"ok": False,
                    "detail": "node_identity_unavailable:" + str(exc)[:150]}
        page, seat, session = self._identity(snap)
        f = snap.get("field") or {}
        b = snap.get("button") or {}
        return {
            "ok": True,
            "page": page,
            "seat": seat,
            "session": session,
            "session_ambiguous": len(snap.get("sids") or []) != 1,
            "active": bool(snap.get("active")),
            "reviewing": bool(snap.get("reviewing")),
            "focus": snap.get("focus", ""),
            "fields": int(f.get("count", 0)),
            "buttons": int(b.get("count", 0)),
            "editable": bool(f.get("id")) and not f.get("disabled") and not f.get("readOnly"),
            "enabled": bool(b.get("id")) and not b.get("disabled"),
            "field_id": f.get("id", ""),
            "button_id": b.get("id", ""),
            "field_fp": "bn:" + str(fbn),
            "button_fp": "bn:" + str(bbn),
            "value": f.get("value", ""),
        }

    def _guards(self, expected, snap, want_value=None):
        """Shared pre-action guards. Returns None or a failure reason."""
        page, seat, session = self._identity(snap)
        if page != expected["page"]:
            return "page_mismatch"
        if not snap.get("active"):
            return "page_inactive"
        if seat != expected["seat"]:
            return "seat_mismatch"
        if session != expected["session"]:
            return "session_mismatch"
        if len(snap.get("sids") or []) != 1:
            return "session_ambiguous"
        if snap.get("reviewing"):
            return "review_mode"
        f = snap.get("field") or {}
        b = snap.get("button") or {}
        if f.get("count") != 1 or b.get("count") != 1:
            return "ambiguous_target"
        field_id, button_id = f.get("id", ""), b.get("id", "")
        if not field_id or not button_id:
            return "control_unidentified"
        if f.get("disabled") or f.get("readOnly"):
            return "field_not_editable"
        if b.get("disabled"):
            return "button_not_enabled"
        if not f.get("hitOk"):
            return "field_hit_guard"
        if not b.get("hitOk"):
            return "button_hit_guard"
        if want_value is not None and f.get("value", "") != want_value:
            return "draft_mismatch"
        return None

    def fill(self, expected, text):
        """Empty-draft atomic re-check then fill (native input only)."""
        self.fail_reason = ""
        snap = self._snapshot(expected)
        why = self._guards(expected, snap)
        if why:
            return self._fail(why)
        f = snap.get("field") or {}
        if f.get("value", "") != "":
            return self._fail("draft_whitespace" if f.get("value", "").strip() == ""
                              else "draft_not_empty")
        focus = snap.get("focus", "")
        if focus not in ("", f.get("id", "")):
            return self._fail("focus_elsewhere")
        try:
            pre_bn = self._bind_nodes(expected)
        except CdpError:
            return self._fail("identity_unavailable")
        # click into the field (native), then re-check focus + still empty
        self._dispatch_click(f.get("x"), f.get("y"))
        try:
            if self._bind_nodes(expected) != pre_bn:
                return self._fail("stale_node")
        except CdpError:
            return self._fail("identity_unavailable")
        snap2 = self._snapshot(expected)
        f2 = snap2.get("field") or {}
        if snap2.get("focus", "") != f2.get("id", ""):
            return self._fail("focus_lost")
        if f2.get("value", "") != "":
            return self._fail("draft_not_empty")
        # native text insertion, then read-back: value == text, focus kept
        self._dispatch_text(text)
        try:
            if self._bind_nodes(expected) != pre_bn:
                return self._fail("stale_node")
        except CdpError:
            return self._fail("identity_unavailable")
        snap3 = self._snapshot(expected)
        f3 = snap3.get("field") or {}
        if snap3.get("focus", "") != f3.get("id", ""):
            return self._fail("focus_lost")
        if f3.get("value", "") != text:
            return self._fail("fill_mismatch")
        return True

    def press(self, expected, text):
        """Re-locate, re-check, then click the send button exactly once."""
        self.fail_reason = ""
        snap1 = self._snapshot(expected)
        why = self._guards(expected, snap1, want_value=text)
        if why:
            return self._fail(why)
        if snap1.get("focus", "") != (snap1.get("field") or {}).get("id", ""):
            return self._fail("focus_lost")
        try:
            bn1 = self._bind_nodes(expected)
        except CdpError:
            return self._fail("identity_unavailable")
        self._baseline = _bubble_baseline(snap1, text)
        # stale_target rejection: re-fetch controls right before the click
        snap2 = self._snapshot(expected)
        why2 = self._guards(expected, snap2, want_value=text)
        if why2:
            return self._fail(why2)
        try:
            bn2 = self._bind_nodes(expected)
        except CdpError:
            return self._fail("identity_unavailable")
        if bn2 != bn1:
            return self._fail("stale_node")  # real node identity, incl. same-id swap
        if snap2.get("focus", "") != (snap2.get("field") or {}).get("id", ""):
            return self._fail("focus_lost")
        self._dispatch_click((snap2.get("button") or {}).get("x"),
                             (snap2.get("button") or {}).get("y"))
        return True

    def confirm(self, expected, text):
        """Read-only wait: same-session new full text + visible reply."""
        self.fail_reason = ""
        deadline = time.monotonic() + self.confirm_timeout
        while True:
            snap = self._snapshot(expected)
            page, seat, session = self._identity(snap)
            if (page, seat, session) != (expected["page"], expected["seat"], expected["session"]):
                return self._fail("confirm_target_changed")
            if snap.get("reviewing"):
                return self._fail("confirm_review_mode")
            if _reply_after_text(snap, text, self._baseline):
                return True
            if time.monotonic() >= deadline:
                return self._fail("confirm_timeout")
            time.sleep(self.poll_interval)


def _bubble_baseline(snap, text):
    """Count of exact-text user bubbles at press time (for new-addition test)."""
    bubbles = snap.get("bubbles") or []
    return sum(1 for b in bubbles
            if b.get("kind", "user" if b.get("user") else "") == "user"
            and b.get("text", "") == text)


def _reply_after_text(snap, text, baseline):
    """True when exact-text user bubbles grew AND a visible reply follows."""
    bubbles = snap.get("bubbles") or []
    def _committed_user(b):
        kind = b.get("kind", "user" if b.get("user") else "")
        return kind == "user"

    def _committed_agent(b):
        return b.get("kind", "agent") == "agent"

    hits = [i for i, b in enumerate(bubbles) if _committed_user(b)
            and b.get("text", "") == text and b.get("visible", True)]
    if len(hits) <= baseline:
        return False
    last = hits[-1]
    return any(_committed_agent(b) and (b.get("text", "").strip() != "")
               and b.get("visible", True)
               for b in bubbles[last + 1:])
