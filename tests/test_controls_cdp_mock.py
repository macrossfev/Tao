#!/usr/bin/env python3
"""test_controls_cdp_mock.py - round-4 transport integration (tao-control-1224 #4).

Runs the REAL websockets client (project dependency) against a loopback mock
CDP endpoint: handshake, continuous reads, native input with click response,
timeout / protocol-error shutdown, no resend, and browser-real node binding
(DOM.requestNode -> DOM.describeNode -> backendNodeId). No real window, no
network beyond 127.0.0.1, no new dependencies.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from copy import deepcopy

TAO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(TAO_ROOT) not in sys.path:
    sys.path.insert(0, str(TAO_ROOT))

from backend.controls import Journal, WebDriver, submit  # noqa: E402

TEXT = "帮我盘一下今天的作业"
REPLY = "收到，这就办。"
FIELD_SEL, BUTTON_SEL = "#prompt-input", "#send-btn"


def fresh_snapshot():
    return {
        "ok": True, "page": "Tao · ntd-default", "seat": "veda",
        "reviewing": False, "sids": ["sess-0001"], "session_title": "当前对话",
        "field": {"count": 1, "id": "textarea#prompt-input", "value": "",
                  "disabled": False, "readOnly": False, "hitOk": True,
                  "x": 110, "y": 22, "sig": "id"},
        "button": {"count": 1, "id": "button#send-btn", "disabled": False,
                   "hitOk": True, "x": 340, "y": 22, "sig": "id"},
        "focus": "", "active": True, "bubbles": [],
    }


class MockCdpServer:
    """Loopback DevTools mock: /json/list over HTTP + WS method dispatch."""

    def __init__(self):
        self.snapshot = fresh_snapshot()
        self.replies = [REPLY]
        self.bn = {"field": 101, "button": 202}
        self.swap_field_after_insert = False
        self.delay_for = {}
        self.error_for = {}
        self.counts = {}
        self.events = []
        self.ws_connections = 0
        self._inserted = False
        self.server = None
        self.port = None
        self.loop = None
        self.thread = None
        self._ready = threading.Event()

    # -- lifecycle -----------------------------------------------------------
    def start(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name="mock-cdp")
        self.thread.start()
        self._ready.wait(5)
        if self.port is None:
            raise RuntimeError("mock cdp failed to start")

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    async def _main(self):
        from websockets.asyncio.server import serve
        self.server = await serve(self._handler, "127.0.0.1", 0,
                                  process_request=self._http)
        self.port = self.server.sockets[0].getsockname()[1]
        self._ready.set()
        async with self.server:
            try:
                await self.server.serve_forever()
            except (asyncio.CancelledError, RuntimeError):
                pass  # loop stopped during shutdown

    async def _http(self, connection, request):
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return None  # let the WS handler take it
        if request.path == "/json/list":
            body = json.dumps([{
                "id": "T1", "type": "page",
                "url": "http://127.0.0.1/tao-fixture",
                "webSocketDebuggerUrl": "ws://127.0.0.1:%d/devtools/page/T1" % self.port,
            }])
            return connection.respond(200, body)
        return connection.respond(404, "not found")

    def stop(self):
        if self.loop is not None and self.server is not None:
            async def _shutdown():
                self.server.close()
                await self.server.wait_closed()
            asyncio.run_coroutine_threadsafe(_shutdown(), self.loop).result(3)
            self.loop.call_soon_threadsafe(self.loop.stop)

    def log(self, entry):
        entry["t"] = round(time.time(), 6)
        self.events.append(entry)

    # -- protocol ------------------------------------------------------------
    async def _handler(self, ws):
        self.ws_connections += 1
        async for raw in ws:
            msg = json.loads(raw)
            method, mid = msg.get("method"), msg.get("id")
            self.counts[method] = self.counts.get(method, 0) + 1
            self.log({"dir": "req", "method": method})
            if method in self.delay_for:
                await asyncio.sleep(self.delay_for[method])
            if method in self.error_for:
                await ws.send(json.dumps({"id": mid, "error": self.error_for[method]}))
                continue
            reply = self._dispatch(method, msg.get("params") or {})
            await ws.send(json.dumps({"id": mid, "result": reply}))

    def _dispatch(self, method, params):
        if method == "Runtime.evaluate":
            expr = params.get("expression", "")
            if params.get("returnByValue"):
                self.log({"dir": "eval", "returnByValue": True})
                return {"result": {"type": "object", "value": deepcopy(self.snapshot)}}
            which = "button" if BUTTON_SEL in expr else "field"
            self.log({"dir": "eval", "returnByValue": False, "which": which})
            return {"result": {"type": "object", "objectId": "obj-" + which}}
        if method == "DOM.requestNode":
            which = params.get("objectId", "").rsplit("-", 1)[-1]
            self.log({"dir": "requestNode", "which": which})
            return {"nodeId": 7 if which == "field" else 8}
        if method == "DOM.describeNode":
            which = "field" if params.get("nodeId") == 7 else "button"
            bn = self.bn[which]
            if which == "field" and self.swap_field_after_insert and self._inserted:
                bn += 1  # remounted node: fresh backendNodeId, same everything else
            self.log({"dir": "describeNode", "which": which, "backendNodeId": bn})
            return {"node": {"nodeId": params.get("nodeId"), "backendNodeId": bn}}
        if method == "Input.insertText":
            text = params.get("text", "")
            self.snapshot["field"]["value"] += text
            self._inserted = True
            self.log({"dir": "input", "kind": "insertText", "len": len(text)})
            return {}
        if method == "Input.dispatchMouseEvent":
            x, y = params.get("x"), params.get("y")
            self.log({"dir": "input", "kind": params.get("type"), "x": x, "y": y})
            if params.get("type") == "mousePressed":
                f, b = self.snapshot["field"], self.snapshot["button"]
                if (x, y) == (f.get("x"), f.get("y")):
                    self.snapshot["focus"] = f.get("id", "")
                elif (x, y) == (b.get("x"), b.get("y")):
                    self._send()
            return {}
        return {}

    def _send(self):
        snap = self.snapshot
        text = snap["field"]["value"]
        if not text or snap["field"].get("disabled") or snap["field"].get("readOnly"):
            return
        snap["bubbles"].append({"user": True, "kind": "user", "text": text,
                                "visible": True})
        snap["field"]["value"] = ""
        if self.replies:
            snap["bubbles"].append({"user": False, "kind": "agent",
                                    "text": self.replies.pop(0), "visible": True})


EXPECTED = {"page": "Tao · ntd-default", "seat": "veda", "session": "sess-0001",
            "field": FIELD_SEL, "button": BUTTON_SEL}


class CdpMockTest(unittest.TestCase):
    def setUp(self):
        self.srv = MockCdpServer()
        self.srv.start()
        self.tmp = tempfile.mkdtemp(prefix="tao-cdp-mock-")

    def tearDown(self):
        self.srv.stop()

    def driver(self, **kw):
        d = WebDriver(port=self.srv.port, target_id="T1", template=None,
                      confirm_timeout=kw.pop("confirm_timeout", 1.0),
                      poll_interval=0.02, **kw)
        d.template = {"selectors": {k: v for k, v in {
            "seat": "#seat-title", "conv_row": ".ui-conv[data-ui-sid]",
            "conv_state_attr": "data-ui-state", "conv_state_current": "current",
            "conv_title": ".ui-conv-title", "review_head": ".ui-review-head",
            "field": FIELD_SEL, "button": BUTTON_SEL,
            "stream": "#chat-stream", "bubble": ".bubble"}.items()}}
        d.__enter__()
        return d

    def test_handshake_and_persistent_reads(self):
        d = self.driver()
        for _ in range(3):
            r = d.read(EXPECTED)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["field_fp"], "bn:101")
            self.assertEqual(r["button_fp"], "bn:202")
        self.assertEqual(self.srv.ws_connections, 1)  # one session, many reads
        d.__exit__(None, None, None)

    def test_submit_confirmed_over_real_ws(self):
        d = self.driver()
        out = submit(d, EXPECTED, TEXT, Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "confirmed", out)
        self.assertEqual(self.srv.snapshot["bubbles"][0]["text"], TEXT)
        self.assertEqual(self.srv.snapshot["bubbles"][1]["text"], REPLY)
        pressed = [e for e in self.srv.events
                   if e.get("kind") == "mousePressed" and e.get("x") == 340]
        self.assertEqual(len(pressed), 1)  # exactly one send click
        inserts = [e for e in self.srv.events if e.get("kind") == "insertText"]
        self.assertEqual(len(inserts), 1)
        d.__exit__(None, None, None)
        (pathlib.Path(self.tmp) / "events.jsonl").write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.srv.events),
            encoding="utf-8")

    def test_same_position_node_swap_intercepted_before_click(self):
        self.srv.swap_field_after_insert = True
        d = self.driver()
        out = submit(d, EXPECTED, TEXT, Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "stopped", out)
        self.assertIn("stale_node", out["reason"])
        self.assertEqual(self.srv.snapshot["bubbles"], [])  # never sent
        pressed = [e for e in self.srv.events
                   if e.get("kind") == "mousePressed" and e.get("x") == 340]
        self.assertEqual(pressed, [])  # 临点拦截：发送键一次都没点

    def test_timeout_shuts_down_without_resend(self):
        self.srv.delay_for["Runtime.evaluate"] = 0.5
        d = self.driver(call_timeout=0.15)
        out = submit(d, EXPECTED, TEXT, Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "unknown", out)
        self.assertTrue(out["reason"].startswith("read_failed") or
                        out["reason"].startswith("fill_failed"))
        self.assertLessEqual(self.srv.counts.get("Runtime.evaluate", 0), 3)
        self.assertTrue(d._cdp._dead and d._cdp._conn is None,
                    msg="session must be shut down after timeout")

    def test_protocol_error_stops_unreadable(self):
        self.srv.error_for["DOM.describeNode"] = {"code": -32000, "message": "no such node"}
        d = self.driver()
        out = submit(d, EXPECTED, TEXT, Journal(pathlib.Path(self.tmp) / "j.jsonl"))
        self.assertEqual(out["status"], "stopped", out)
        self.assertEqual(out["reason"], "unreadable")
        self.assertIn("node_identity_unavailable", self.srv_snapshot_detail(out))

    def srv_snapshot_detail(self, out):
        d = self.driver()
        r = d.read(EXPECTED)
        d.__exit__(None, None, None)
        return json.dumps(r.get("detail", "")) + json.dumps(out.get("detail", ""))

    def test_identity_unavailable_request_node(self):
        self.srv.error_for["DOM.requestNode"] = {"code": -32000, "message": "no object"}
        d = self.driver()
        r = d.read(EXPECTED)
        self.assertFalse(r["ok"])
        self.assertIn("node_identity_unavailable", r.get("detail", ""))


if __name__ == "__main__":
    unittest.main()
