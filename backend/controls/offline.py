"""offline.py - injectable offline driver (in-memory page, no browser).

Mirrors the real page semantics the contract depends on: identity reads,
unique-match counts, editable/enabled, focus tracking, hit-point guard,
drafts, bubbles and scripted replies. Subclasses WebDriver so offline tests
exercise the exact guard code the real driver runs.
"""

from __future__ import annotations

from .web import WebDriver
from .selectors import TAO_TEMPLATE

# hit-point constants = default geometry centers (offline tests/FakeDriver)
FIELD_XY = (110, 22)
BUTTON_XY = (340, 22)

# simulated browser node registry: each constructed element is a fresh node
_NODE_SEQ = iter(range(1, 1 << 30))


class OfflineElement:
    def __init__(self, selector, stable_id, tag="textarea"):
        self.selector = selector
        self.stable_id = stable_id
        self.tag = tag
        self.value = ""
        self.disabled = False
        self.readOnly = False
        self.hidden = False
        self.attrs = {}   # {"placeholder": "..."} etc.
        self.rect = (10, 10, 200, 24)  # page sets real geometry
        self.node_id = next(_NODE_SEQ)  # stands in for backendNodeId

    def center(self):
        return (self.rect[0] + self.rect[2] // 2,
                self.rect[1] + self.rect[3] // 2)

    def fingerprint(self):
        # structural identity only: style and geometry excluded
        # (autoGrow/resize/move are same-node events)
        attrs = ";".join(k + "=" + v for k, v in sorted(self.attrs.items())
                         if k != "style")
        return self.stable_id + "|" + self.tag + "|" + attrs


class OfflinePage:
    """In-memory Tao page. Tests mutate state directly between steps."""

    def __init__(self, title="Tao · ntd-default", seat="veda",
                 sid="sess-0001", conv_title="当前对话"):
        self.title = title
        self.seat = seat
        self.rows = [{"sid": sid, "state": "current", "title": conv_title}]
        self.field = OfflineElement("#prompt-input", "textarea#prompt-input")
        self.button = OfflineElement("#send-btn", "button#send-btn", tag="button")
        self.field.rect = (10, 10, 200, 24)     # left composer
        self.button.rect = (300, 10, 80, 24)   # right send
        self.extras = []  # extra elements registered under any selector
        self.focus = None  # OfflineElement or None
        self.window_focused = True
        self.tab_visible = True
        self.reviewing = False
        self.overlay = None  # "field" | "button" | None (click thief)
        self.replies = []  # scripted assistant replies, one per send
        self.bubbles = []  # list of {"user": bool, "text": str}
        self.send_count = 0
        self.click_count = 0

    # -- element resolution -------------------------------------------------
    def _match(self, sel):
        found = []
        if self.field.selector == sel:
            found.append(("field", self.field))
        if self.button.selector == sel:
            found.append(("button", self.button))
        for kind, el in self.extras:
            if el.selector == sel:
                found.append((kind, el))
        return found

    # -- snapshot: same shape the real JS snapshot returns -------------------
    def snapshot(self, field_sel, button_sel):
        fmatch = self._match(field_sel)
        bmatch = self._match(button_sel)
        fe = fmatch[0][1] if len(fmatch) == 1 else None
        be = bmatch[0][1] if len(bmatch) == 1 else None
        sids = [r["sid"] for r in self.rows if r.get("state") == "current" and r.get("sid")]
        sids = list(dict.fromkeys(sids))
        currents = [r for r in self.rows if r.get("state") == "current"]
        active = self.window_focused and self.tab_visible

        def elinfo(el, xy, cover_key, count):
            hit_ok = (self.overlay != cover_key) and not el.hidden
            return {
                "count": count,
                "id": el.stable_id,
                "fp": el.fingerprint(),
                "sig": ("id" if "#" in el.stable_id else
                        ("attrs" if [k for k in el.attrs if k not in ("style", "class")] else "none")),
                "value": el.value,
                "disabled": el.disabled,
                "readOnly": el.readOnly,
                "hitOk": hit_ok,
                "x": xy[0], "y": xy[1],
            }

        f_info = (elinfo(fe, fe.center(), "field", len(fmatch))
                  if fe is not None else {"count": len(fmatch)})
        b_info = (elinfo(be, be.center(), "button", len(bmatch))
                  if be is not None else {"count": len(bmatch)})

        return {
            "ok": True,
            "page": self.title,
            "seat": self.seat,
            "reviewing": self.reviewing,
            "sids": sids,
            "session_title": currents[0]["title"] if currents else "",
            "field": f_info,
            "button": b_info,
            "focus": self.focus.stable_id if self.focus is not None else "",
            "active": active,
            "bubbles": [dict(b, visible=b.get("visible", True),
                             kind=b.get("kind", "agent" if not b.get("user") else "user"))
                        for b in self.bubbles],
        }

    # -- native input model --------------------------------------------------
    def click(self, x, y):
        """Route a native click by coordinate (synthetic viewport points)."""
        self.click_count += 1
        if self.overlay is not None:
            return  # stolen by the overlay
        if (x, y) == self.field.center() and not self.field.disabled:
            self.focus = self.field
            return
        if (x, y) == self.button.center() and not self.button.disabled:
            self._send()

    def _send(self):
        if self.field.disabled or self.field.readOnly:
            return
        text = self.field.value
        if text == "":
            return
        self.bubbles.append({"user": True, "kind": "user", "text": text,
                             "visible": True})
        self.field.value = ""
        self.send_count += 1
        if self.replies:
            r = self.replies.pop(0)
            if isinstance(r, dict):
                self.bubbles.append({"user": False,
                                     "kind": r.get("kind", "agent"),
                                     "text": r.get("text", ""),
                                     "visible": bool(r.get("visible", True))})
            else:
                self.bubbles.append({"user": False, "kind": "agent", "text": r,
                                     "visible": True})

    def insert_text(self, text):
        """Native text insertion lands only in the focused editable element."""
        if self.focus is self.field and not self.field.disabled and not self.field.readOnly:
            self.field.value += text


    # -- scenario loading (CLI/tests inject page state as plain JSON) --------
    @classmethod
    def from_scenario(cls, sc):
        page = cls(
            title=sc.get("title", "Tao · ntd-default"),
            seat=sc.get("seat", "veda"),
            sid=sc.get("sid", "sess-0001"),
            conv_title=sc.get("conv_title", "当前对话"),
        )
        page.field.value = sc.get("field_value", "")
        page.field.disabled = bool(sc.get("field_disabled", False))
        page.field.readOnly = bool(sc.get("field_readonly", False))
        page.button.disabled = bool(sc.get("button_disabled", False))
        page.field.hidden = bool(sc.get("field_hidden", False))
        page.window_focused = bool(sc.get("window_focused", True))
        page.tab_visible = bool(sc.get("tab_visible", True))
        page.reviewing = bool(sc.get("reviewing", False))
        page.overlay = sc.get("overlay")  # "field" | "button" | None
        page.replies = list(sc.get("replies", []))
        for text in sc.get("bubbles", []):
            page.bubbles.append({"user": True, "text": text})
        for text in sc.get("assistant_bubbles", []):
            page.bubbles.append({"user": False, "text": text})
        return page

class OfflineDriver(WebDriver):
    """Same driver logic as the real one; state injected, no browser."""

    def __init__(self, page=None, **kw):
        super().__init__(template=TAO_TEMPLATE, **kw)
        self.page = page if page is not None else OfflinePage()

    def __enter__(self):
        return self  # no CDP session needed

    def __exit__(self, *exc):
        return False

    def _snapshot(self, expected):
        return self.page.snapshot(expected["field"], expected["button"])

    def _dispatch_click(self, x, y):
        self.page.click(x, y)

    def _dispatch_text(self, text):
        self.page.insert_text(text)

    def _bind_nodes(self, expected):
        """Injected node identity: each OfflineElement is its own node."""
        return (self.page.field.node_id, self.page.button.node_id)
