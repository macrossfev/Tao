"""cdp.py - CDP transport for backend.controls.

One persistent WebSocket session to one exact page target, driven by a
dedicated asyncio loop in a background thread (fixes r3 finding: per-call
asyncio.run opened a new event loop each time and cannot drive one session).

Timeout and protocol errors SHUT THE SESSION DOWN and raise - the caller
never retries the same request (no resend). Loopback DevTools traffic
bypasses ambient proxies. HTTP /json/list is used for exact target lookup
only; DOM.requestNode + DOM.describeNode provide the browser's real node
identity (backendNodeId).
"""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.error
import urllib.request

urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))

CDP_PORT_DEFAULT = "9333"


class CdpError(RuntimeError):
    pass


def http_base(port=None):
    port = str(port or os_port_default())
    return "http://127.0.0.1:" + port


def os_port_default():
    import os
    return os.environ.get("STUDIO_BROWSER_CDP_PORT", CDP_PORT_DEFAULT)


def fetch_json(port, path):
    url = http_base(port) + path
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.URLError as exc:
        raise CdpError("CDP unreachable at " + http_base(port) + ": " + str(exc))


def resolve_target(port, target_id):
    tabs = fetch_json(port, "/json/list")
    for t in tabs:
        if t.get("id") == target_id:
            if t.get("type") != "page":
                raise CdpError("target " + target_id + " is type=" + str(t.get("type")) + ", want page")
            return t
    raise CdpError("target " + target_id + " not found (exact match)")


class Cdp:
    """Persistent WS session on a private event loop; sync call() bridge."""

    def __init__(self, port, target_id, call_timeout=5.0):
        self.port = port
        self.target_id = target_id
        self.call_timeout = float(call_timeout)
        self._loop = None
        self._thread = None
        self._conn = None
        self._seq = 0
        self._dead = False

    # -- session lifecycle ---------------------------------------------------
    def connect(self):
        entry = resolve_target(self.port, self.target_id)
        ws_url = entry.get("webSocketDebuggerUrl")
        if not ws_url:
            raise CdpError("target has no webSocketDebuggerUrl (held by another debugger?)")
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True,
                                        name="cdp-loop-" + str(self.target_id))
        self._thread.start()
        fut = asyncio.run_coroutine_threadsafe(self._connect(ws_url), self._loop)
        try:
            fut.result(self.call_timeout + 5)
        except Exception:
            self.close()
            raise
        return self

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def _connect(self, ws_url):
        import websockets
        self._conn = await websockets.connect(ws_url, max_size=50 * 1024 * 1024,
                                              open_timeout=self.call_timeout)

    def close(self):
        conn, loop = self._conn, self._loop
        self._conn, self._loop = None, None
        self._dead = True
        if conn is not None and loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(conn.close(), loop).result(2)
            except Exception:
                pass
        if loop is not None:
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    # -- request/response ----------------------------------------------------
    def call(self, method, params=None):
        """One protocol request. Timeout / protocol error -> session down."""
        if self._dead or self._loop is None or self._conn is None:
            raise CdpError("session closed")
        fut = asyncio.run_coroutine_threadsafe(
            self._call_async(method, params or {}), self._loop)
        try:
            return fut.result(self.call_timeout * 2 + 5)
        except CdpError:
            self.close()  # 停机：协议错误/超时后不再复用会话
            raise
        except Exception as exc:
            self.close()
            raise CdpError("call failed: " + type(exc).__name__ + ": " + str(exc)[:200])

    async def _call_async(self, method, params):
        self._seq += 1
        mid = self._seq
        await self._conn.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            raw = await asyncio.wait_for(self._conn.recv(), self.call_timeout)
            msg = json.loads(raw)
            if msg.get("id") != mid:
                continue  # events: ignore
            if "error" in msg:
                raise CdpError("protocol error from " + method + ": "
                               + json.dumps(msg["error"], ensure_ascii=False)[:200])
            return msg

    # -- CDP domain helpers --------------------------------------------------
    def eval_read(self, expression):
        """Runtime.evaluate returnByValue=true (read-only snapshot values)."""
        msg = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": False,
        })
        res = msg.get("result", {})
        if "exceptionDetails" in res:
            raise CdpError("eval failed: " + json.dumps(res["exceptionDetails"], ensure_ascii=False)[:400])
        return res.get("result", {}).get("value")

    def node_backend_id(self, selector):
        """Browser's real node identity for a selector, or CdpError (停).

        Runtime.evaluate(returnByValue=false) -> objectId ->
        DOM.requestNode -> nodeId -> DOM.describeNode -> backendNodeId.
        """
        expr = ("(function(){var el=document.querySelector("
                + json.dumps(selector) + "); return el || null;})()")
        msg = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": False, "awaitPromise": False,
        })
        res = msg.get("result", {})
        if "exceptionDetails" in res:
            raise CdpError("element eval failed: " + selector)
        object_id = res.get("result", {}).get("objectId")
        if not object_id:
            raise CdpError("no objectId for " + selector)
        msg2 = self.call("DOM.requestNode", {"objectId": object_id})
        node_id = msg2.get("result", {}).get("nodeId")
        if node_id is None:
            raise CdpError("DOM.requestNode returned no nodeId for " + selector)
        msg3 = self.call("DOM.describeNode", {"nodeId": node_id, "depth": 0})
        backend = (msg3.get("result", {}).get("node") or {}).get("backendNodeId")
        if not backend:
            raise CdpError("backendNodeId unavailable for " + selector)
        return int(backend)

    def native_click(self, x, y):
        self.call("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": int(x), "y": int(y),
            "button": "left", "clickCount": 1, "buttons": 1,
        })
        self.call("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": int(x), "y": int(y),
            "button": "left", "clickCount": 1, "buttons": 0,
        })

    def native_text(self, text):
        self.call("Input.insertText", {"text": text})
