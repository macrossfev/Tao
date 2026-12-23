#!/usr/bin/env python3
"""v0.17 系列单测：版本真源＋看屏控制权注册表＋VNC 桥转发策略＋只读过滤
（按 RFB 消息类型）＋门禁＋静态检查＋产品基底新鲜度闸
（README 二十九节；工单实测清单 7 的七条＋补做 K1/K3/K4/K5）.

纪律（同 test_v0152.py）：
- 全部文件操作在临时目录，绝不碰真实 /share/llmwiki、真实保险箱、真实审计（哨兵守护）；
- 转发策略用假 VNC（本机回环临时 TCP 服务）与假 WebSocket 直接调路由函数，
  不起真实桌面、不占 5999；
- 门禁用打桩（auth_required／check_token），不打真实审计；
- **本文件不钉死版本号**：版本每班前进，钉死就每班必挂（补做 K4）。

跑法（容器内或宿主）：python3 tests/test_v0170.py   （标准库 unittest）
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_DIR", str(ROOT))

# ---------------------------------------------------------------- 真实 /share 哨兵
_REAL_WIKI = ROOT / "share" / "llmwiki"


def _share_snapshot() -> "dict[str, str] | None":
    if not _REAL_WIKI.is_dir():
        return None
    snap: dict[str, str] = {}
    for p in sorted(_REAL_WIKI.rglob("*")):
        try:
            rel = str(p.relative_to(_REAL_WIKI))
        except ValueError:
            continue
        try:
            st = p.stat()
            snap[rel] = f"file:{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            snap[rel] = "unreadable"
    return snap


_SHARE_SNAPSHOT: "dict[str, str] | None" = None


def setUpModule() -> None:
    global _SHARE_SNAPSHOT
    _SHARE_SNAPSHOT = _share_snapshot()


def tearDownModule() -> None:
    if _SHARE_SNAPSHOT is None:
        return
    after = _share_snapshot()
    if after != _SHARE_SNAPSHOT:
        changed = sorted(set(after.items()) ^ set((_SHARE_SNAPSHOT or {}).items()))
        raise AssertionError(f"测试运行改变了真实 { _REAL_WIKI }/（红线）：{changed[:6]}")


# ---- RFB 上行消息的构造器（只读过滤的单测用） ----------------------------

def _handshake() -> bytes:
    """客户端上行握手 14 字节：版本回应 12 ＋ 安全类型选择 1 ＋ ClientInit 1."""
    return bytes(12) + bytes([1]) + bytes([1])


def _fb_req(w=640, h=480) -> bytes:
    """FrameBufferUpdateRequest（类型 3，10 字节）——只读刷帧必需."""
    return bytes([3, 0]) + struct.pack(">HHHH", 0, 0, w, h)


def _key(down=True, keysym=0xFF1B) -> bytes:
    """KeyEvent（类型 4，8 字节）——操作类，只读须拦."""
    return bytes([4, 1 if down else 0, 0, 0]) + struct.pack(">I", keysym)


def _ptr(mask=0, x=100, y=100) -> bytes:
    """PointerEvent（类型 5，6 字节）——操作类，只读须拦."""
    return bytes([5, mask]) + struct.pack(">HH", x, y)


def _set_encodings(n=2) -> bytes:
    """SetEncodings（类型 2，4＋4×编码个数）."""
    return bytes([2, 0]) + struct.pack(">H", n) + bytes(4 * n)


def _continuous(enable=1, w=1280, h=800) -> bytes:
    """EnableContinuousUpdates（客户端类型 150，10 字节）——vendored noVNC
    的 enableContinuousUpdates 实发 150（工单写 248 是 Fence，见 _fence）."""
    return bytes([150, 1 if enable else 0]) + struct.pack(">HHHH", 0, 0, w, h)


def _fence(flags=0x80000000, payload=b"\x00") -> bytes:
    """ClientFence（类型 248，10 字节：type＋3 pad＋flags4＋len1＋payload1）."""
    return bytes([248, 0, 0, 0]) + struct.pack(">I", flags) + bytes([len(payload)]) + payload


def _set_desktop_size(w=1000, h=600) -> bytes:
    """SetDesktopSize（类型 250，12 字节）——改分辨率，谁都不许放行."""
    return bytes([250, 0]) + struct.pack(">HH", w, h) + bytes([0]) + bytes(5)


def _extended_desktop_size(w=1000, h=600) -> bytes:
    """ExtendedDesktopSize（类型 251，16 字节）——改分辨率，谁都不许放行."""
    return (bytes([251, 0]) + struct.pack(">HH", w, h) + bytes([0])
            + struct.pack(">HH", w, h) + bytes(4))


class TestV0170VersionSources(unittest.TestCase):
    """① VERSION＝app.version＝app_version＝徽章：四处相等，且不钉死具体数字（K4）."""

    def test_three_version_sources_equal(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(ver, r"^\d+\.\d+\.\d+$", "VERSION 应是 X.Y.Z")
        main = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        # RENAME-2a：接口自述版本改读 APP_VERSION（＝VERSION 文件，README 四十二.5）
        m = re.search(r'FastAPI\([^)]*?version=APP_VERSION', main, re.S)
        self.assertIsNotNone(m, "main.py 里找不到 FastAPI(version=…)")
        self.assertIsNotNone(re.search(r'APP_VERSION\s*=\s*\(APP_DIR / "VERSION"\)\.read_text', main),
                             "main.py APP_VERSION 应读 VERSION 文件")
        m2 = re.search(r'"app_version":\s*"([^"]+)"', main)
        self.assertIsNotNone(m2, "main.py 里找不到 app_version 字段")
        self.assertEqual(m2.group(1), ver, "app_version 应与 VERSION 一致")
        badge = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        m3 = re.search(r"v(\d+\.\d+\.\d+)", badge)
        self.assertIsNotNone(m3, "index.html 徽章里找不到 vX.Y.Z")
        self.assertEqual(m3.group(1), ver, "徽章版本应与 VERSION 一致")

    def test_this_file_has_no_hardcoded_version(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        src = (ROOT / "tests" / "test_v0170.py").read_text(encoding="utf-8")
        self.assertNotIn(ver, src, "本文件不得钉死版本号（版本每班前进，钉死就每班必挂）")
        self.assertNotRegex(src, r"v\d+\.\d+\.\d+", "本文件不得出现 vX.Y.Z 字面量")


class TestControlRegistry(unittest.TestCase):
    """② ControlRegistry：互斥、释放后可接管、持有者 leave 自动释放、dropped 计数."""

    def setUp(self):
        from backend.screen import ControlRegistry
        self.reg = ControlRegistry()

    def test_mutex_and_release_and_leave_and_dropped(self):
        self.assertTrue(self.reg.acquire("c1"))          # c1 拿到操作权
        self.assertEqual(self.reg.holder, "c1")
        self.assertFalse(self.reg.acquire("c2"))         # 两路互斥
        self.assertEqual(self.reg.holder, "c1")
        self.assertFalse(self.reg.release("c2"))         # 非持有者不能释放
        self.assertTrue(self.reg.release("c1"))          # 释放
        self.assertIsNone(self.reg.holder)
        self.assertTrue(self.reg.acquire("c2"))          # 释放后另一路可接管
        self.assertEqual(self.reg.holder, "c2")
        self.reg.join("c2")
        self.assertEqual(self.reg.viewers, 1)
        self.reg.join("c3")
        self.assertEqual(self.reg.viewers, 2)
        self.reg.leave("c2")                             # 持有者 leave 自动释放
        self.assertIsNone(self.reg.holder)
        self.assertEqual(self.reg.viewers, 1)
        self.assertEqual(self.reg.dropped, 0)
        for _ in range(3):
            self.reg.drop_frame()
        self.assertEqual(self.reg.dropped, 3)
        # 坏参数：空 cid 一律不动状态
        self.assertFalse(self.reg.acquire(""))
        self.assertFalse(self.reg.release(None))
        self.assertIsNone(self.reg.holder)


class _FakeWS:
    """假 WebSocket：记录 accept／close 调用；receive 按脚本吐消息."""

    def __init__(self, cid="", cookies=None, frames=None):
        self.query_params = {"cid": cid} if cid is not None else {}
        self.cookies = cookies or {}
        self._frames = list(frames or [])
        self.accepted = False
        self.closed: list[int] = []
        self.sent_bytes: list[bytes] = []
        self.sent_json: list[dict] = []

    async def accept(self):
        self.accepted = True

    async def close(self, code=1000):
        self.closed.append(code)

    async def send_json(self, obj):
        self.sent_json.append(obj)

    async def send_bytes(self, b: bytes):
        self.sent_bytes.append(b)

    async def receive(self):
        if not self._frames:
            return {"type": "websocket.disconnect", "code": 1000}
        return self._frames.pop(0)


class _FakeVncServer:
    """假 VNC：握手行 + 回显收到的帧（记录收到的全部字节）."""

    def __init__(self):
        self.received: list[bytes] = []
        self.server = None
        self.port = 0

    async def start(self):
        async def handle(reader, writer):
            writer.write(b"RFB 003.008\n")
            await writer.drain()
            try:
                while True:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    self.received.append(chunk)
                    writer.write(chunk)          # 回显，让 vnc_to_ws 方向也有数据
                    await writer.drain()
            except Exception:
                pass
            try:
                writer.close()
            except Exception:
                pass
        self.server = await asyncio.start_server(handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()


class TestBridgeForwardPolicy(unittest.TestCase):
    """③ 转发策略：无操作权的 cid 不转发（丢弃计数），持有者转发."""

    def setUp(self):
        from backend import auth                  # noqa: PLC0415
        from backend import main as studio_main   # noqa: PLC0415
        from backend import screen as scr         # noqa: PLC0415
        self.main = studio_main
        self.scr = scr
        self._old_running = scr.desktop_running
        self._old_port_env = os.environ.get("STUDIO_VNC_PORT")
        self._old_req = auth.auth_required        # 宿主上未设 STUDIO_AUTH_REQUIRED 时门禁真开，打桩放行
        auth.auth_required = lambda: False

    def tearDown(self):
        from backend import auth                  # noqa: PLC0415
        auth.auth_required = self._old_req
        self.scr.desktop_running = self._old_running
        if self._old_port_env is None:
            os.environ.pop("STUDIO_VNC_PORT", None)
        else:
            os.environ["STUDIO_VNC_PORT"] = self._old_port_env

    def test_forward_policy(self):
        async def scenario():
            vnc = _FakeVncServer()
            await vnc.start()
            os.environ["STUDIO_VNC_PORT"] = str(vnc.port)
            self.scr.desktop_running = lambda: True    # 探测打桩（不真连两次）
            try:
                # 两路都 join；操作权在 c1
                self.scr.registry().join("c1")
                self.scr.registry().join("c2")
                self.assertTrue(self.scr.registry().acquire("c1"))

                # c2（无操作权）：KeyEvent（type=4）必须被丢弃计数；
                # FBUpdateRequest（type=3，只读刷帧必需）应照常转发
                # （补做 K1 起，帧内容按 RFB 消息格式构造——旧版用的
                #   b"\x03fb-update-req" 是假字节，长度对不上消息类型，
                #   新的按消息类型过滤会把它当半包丢弃）
                key_ev = _key()
                fb_req = _fb_req()
                frames_c2 = [
                    {"type": "websocket.receive", "bytes": _handshake()},
                    {"type": "websocket.receive", "bytes": key_ev},
                    {"type": "websocket.receive", "bytes": fb_req},
                    {"type": "websocket.disconnect"},
                ]
                ws2 = _FakeWS(cid="c2", frames=frames_c2)
                await asyncio.wait_for(self.main.ws_screen(ws2), timeout=5)
                dropped_after_c2 = self.scr.registry().dropped
                self.assertGreaterEqual(dropped_after_c2, 1, "无权的输入事件应被丢弃计数")
                got2 = b"".join(vnc.received)
                self.assertNotIn(key_ev, got2, "无权输入事件不得到达 VNC")
                self.assertIn(fb_req, got2,
                              "只读观看者的刷帧请求应照常转发（否则画面收不到）")

                frames_c1 = [
                    {"type": "websocket.receive", "bytes": _handshake()},
                    {"type": "websocket.receive", "bytes": _ptr(mask=1)},
                    {"type": "websocket.disconnect"},
                ]
                ws1 = _FakeWS(cid="c1", frames=frames_c1)
                await asyncio.wait_for(self.main.ws_screen(ws1), timeout=5)
                self.assertIn(_ptr(mask=1), b"".join(vnc.received),
                              "持有者的操作事件应转发到 VNC")
                # 持有者断开 → 自动释放
                self.assertIsNone(self.scr.registry().holder,
                                  "持有者的画面连接断开应自动释放")
            finally:
                await vnc.stop()
                for cid in ("c1", "c2", "c3"):
                    self.scr.registry().leave(cid)

        asyncio.run(scenario())


class TestScreenStatus(unittest.TestCase):
    """④ /api/screen/status：VNC 端口指向没人听的端口 → desktop_running:false，字段齐."""

    def setUp(self):
        from backend import main as studio_main   # noqa: PLC0415
        from backend import screen as scr         # noqa: PLC0415
        self.main = studio_main
        self.scr = scr
        self._old = os.environ.get("STUDIO_VNC_PORT")
        os.environ["STUDIO_VNC_PORT"] = "59990"   # 宿主/容器内大概率没人听
        scr._probe_cache["ts"] = 0.0              # 清探测缓存，强制真探

    def tearDown(self):
        if self._old is None:
            os.environ.pop("STUDIO_VNC_PORT", None)
        else:
            os.environ["STUDIO_VNC_PORT"] = self._old
        self.scr._probe_cache["ts"] = 0.0

    def test_status_fields_and_dead_port(self):
        data = self.main.api_screen_status(request=None, cid="cx")
        self.assertFalse(data["desktop_running"])
        for key in ("desktop_running", "display", "vnc_port", "geometry",
                    "viewers", "dropped_frames"):
            self.assertIn(key, data)
        self.assertTrue(data["controller_self"] is False)
        self.assertEqual(data["vnc_port"], 59990)
        # 不带 cid：无 controller_self 键
        data2 = self.main.api_screen_status(request=None, cid="")
        self.assertNotIn("controller_self", data2)


class TestWsScreenGate(unittest.TestCase):
    """⑤ WS 门禁：门禁开＋无 Cookie → accept() 后 close(4401)，不去连 VNC."""

    def setUp(self):
        from backend import auth                  # noqa: PLC0415
        from backend import main as studio_main   # noqa: PLC0415
        self.main = studio_main
        self.auth = auth
        self._old_req = auth.auth_required
        self._old_tok = auth.check_token

    def tearDown(self):
        self.auth.auth_required = self._old_req
        self.auth.check_token = self._old_tok

    def test_gate_closes_4401_before_vnc(self):
        self.auth.auth_required = lambda: True
        self.auth.check_token = lambda cookie: False

        async def scenario():
            ws = _FakeWS(cid="cgate")
            await asyncio.wait_for(self.main.ws_screen(ws), timeout=5)
            return ws

        ws = asyncio.run(scenario())
        self.assertTrue(ws.accepted, "门禁拒绝也要先 accept（前端才能拿到 4401）")
        self.assertEqual(ws.closed, [4401])
        self.assertEqual(ws.sent_bytes, [], "门禁拒绝不得转发任何 VNC 数据")


class TestScreenStaticChecks(unittest.TestCase):
    """⑥ 静态检查：桌面三件套与前端的关键字面."""

    def test_scripts_and_frontend_keywords(self):
        wrapper = (ROOT / "bin" / "studio-herdr").read_text(encoding="utf-8")
        self.assertIn("HERDR_SOCKET_PATH", wrapper)
        self.assertIn("exec herdr", wrapper)
        xstartup = (ROOT / "scripts" / "desktop.xstartup").read_text(encoding="utf-8")
        self.assertIn("fluxbox", xstartup)
        self.assertIn("studio-herdr", xstartup)
        ep = (ROOT / "scripts" / "entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn("Xvnc", ep)
        self.assertIn("-localhost", ep)
        self.assertIn("DISPLAY", ep)
        dockerfile = (ROOT / "Dockerfile.deps").read_text(encoding="utf-8")
        self.assertIn("tigervnc-standalone-server", dockerfile)
        js = (ROOT / "frontend" / "screen.js").read_text(encoding="utf-8")
        self.assertIn("viewOnly: true", js)
        self.assertIn("resizeSession: false", js)
        self.assertNotIn("resizeSession: true", js)


class TestScreenControlErrMap(unittest.TestCase):
    """⑦ /api/screen/control 错误码映射表：有 400、409，没有 401."""

    def test_err_map_explicit(self):
        from backend import main as studio_main   # noqa: PLC0415
        table = studio_main._SCREEN_ERR_CODE
        self.assertEqual(sorted(set(table.values())), [400, 409])
        self.assertIn("bad_params", table)
        self.assertIn("held_by_other", table)
        self.assertIn("not_holder", table)
        self.assertNotIn(401, set(table.values()))
        self.assertNotIn(500, set(table.values()))


class TestReadonlyFilter(unittest.TestCase):
    """补做 K1：只读过滤按 RFB 消息类型走（不按帧首字节）."""

    def setUp(self):
        from backend import screen as scr         # noqa: PLC0415
        self.scr = scr

    # ---- 工单补做第 7 条的七组 --------------------------------------------
    def test_handshake_allowed_in_one_or_three_frames(self):
        """① 握手 14 字节一帧放行；拆成 12／1／1 三帧也放行."""
        hs = _handshake()
        out, done, dropped = self.scr.readonly_filter(hs, 0)
        self.assertEqual(out, hs, "握手 14 字节应原样放行")
        self.assertEqual(done, 14)
        self.assertEqual(dropped, 0)

        out, done, dropped = self.scr.readonly_filter(hs[:12], 0)
        self.assertEqual(out, hs[:12])
        self.assertEqual(done, 12)
        out, done, dropped = self.scr.readonly_filter(hs[12:13], done)
        self.assertEqual(out, hs[12:13])
        self.assertEqual(done, 13)
        out, done, dropped = self.scr.readonly_filter(hs[13:14], done)
        self.assertEqual(out, hs[13:14])
        self.assertEqual(done, 14)
        self.assertEqual(dropped, 0)

    def test_fb_update_request_allowed(self):
        """② 握手后一条 10 字节 FrameBufferUpdateRequest 放行."""
        req = _fb_req()
        out, done, dropped = self.scr.readonly_filter(req, 14)
        self.assertEqual(out, req)
        self.assertEqual(dropped, 0)

    def test_key_event_dropped(self):
        """③ 单独一条 KeyEvent（8 字节）丢弃 1."""
        out, done, dropped = self.scr.readonly_filter(_key(), 14)
        self.assertEqual(out, b"", "只读观看者的按键不得放行")
        self.assertEqual(dropped, 1)

    def test_coalesced_frame_only_prefix_forwarded(self):
        """④ 同一帧＝FBUpdateRequest＋PointerEvent＋PointerEvent（22 字节）
        → 只放行前 10 字节、丢弃 1（队长原始协议实测的绕过手法）."""
        req, ptr = _fb_req(), _ptr()
        frame = req + ptr + ptr
        self.assertEqual(len(frame), 22)
        out, done, dropped = self.scr.readonly_filter(frame, 14)
        self.assertEqual(out, req, "只应放行前 10 字节的刷帧请求")
        self.assertEqual(dropped, 1, "一帧里的被拦内容计一次丢弃")

    def test_set_encodings_allowed_and_short_dropped(self):
        """⑤ SetEncodings 带 2 个编码（12 字节）放行；长度不足丢弃 1."""
        msg = _set_encodings(2)
        self.assertEqual(len(msg), 12)
        out, done, dropped = self.scr.readonly_filter(msg, 14)
        self.assertEqual(out, msg)
        self.assertEqual(dropped, 0)
        short = msg[:8]                       # 声称 2 个编码却只给 8 字节
        out, done, dropped = self.scr.readonly_filter(short, 14)
        self.assertEqual(out, b"", "长度不足的半包应丢弃")
        self.assertEqual(dropped, 1)

    def test_blocked_types_and_continuous_updates(self):
        """⑥ 类型 251、250、7 各丢弃 1；EnableContinuousUpdates(150) 与
        Fence(248) 的 10 字节放行、6 字节丢弃 1."""
        for msg in (_extended_desktop_size(), _set_desktop_size(), bytes([7, 0, 0, 0])):
            out, done, dropped = self.scr.readonly_filter(msg, 14)
            self.assertEqual(out, b"", f"类型 {msg[0]} 应被丢弃")
            self.assertEqual(dropped, 1)
        # 画面流控制：150（noVNC 真发的 EnableContinuousUpdates）与 248（Fence）
        # 都是 10 字节、都不含输入事件——拦了画面会停（补做实测：丢 150 则
        # Xvnc 0 rects、canvas 全黑）
        for msg in (_continuous(), _fence()):
            self.assertEqual(len(msg), 10)
            out, done, dropped = self.scr.readonly_filter(msg, 14)
            self.assertEqual(out, msg, f"类型 {msg[0]} 必须放行（拦了画面会停）")
            self.assertEqual(dropped, 0)
            out, done, dropped = self.scr.readonly_filter(msg[:6], 14)
            self.assertEqual(out, b"")
            self.assertEqual(dropped, 1)

    def test_handshake_plus_key_in_one_frame(self):
        """⑦ 握手 14 字节后同一帧里紧跟一条 KeyEvent → 前 14 字节放行、那条丢弃."""
        hs = _handshake()
        frame = hs + _key()
        out, done, dropped = self.scr.readonly_filter(frame, 0)
        self.assertEqual(out, hs, "握手部分应放行")
        self.assertEqual(done, 14)
        self.assertEqual(dropped, 1)

    # ---- 持有操作权的一路：改桌面尺寸同样不放行 --------------------------
    def test_holder_resize_request_blocked(self):
        """持有者照常转发，但 SetDesktopSize(250)／ExtendedDesktopSize(251) 不放行."""
        self.assertFalse(self.scr.contains_resize_request(_fb_req(), 14)[0])
        self.assertTrue(self.scr.contains_resize_request(_set_desktop_size(), 14)[0])
        self.assertTrue(self.scr.contains_resize_request(_extended_desktop_size(), 14)[0])
        # 夹带在同帧中间也拦得住（比工单字面的「首字节判型」更严）
        self.assertTrue(self.scr.contains_resize_request(_fb_req() + _set_desktop_size(), 14)[0])
        # 握手帧不算改尺寸
        self.assertFalse(self.scr.contains_resize_request(_handshake(), 0)[0])


def _load_product_assets():
    """按路径加载 scripts/product_assets.py（测试里改它的 APP_DIR 用临时目录）."""
    spec = importlib.util.spec_from_file_location(
        "product_assets_mod", ROOT / "scripts" / "product_assets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestStaleCheck(unittest.TestCase):
    """补做 K5：产品构建的「基底比源码旧就拦下」闸."""

    def setUp(self):
        self.mod = _load_product_assets()
        self.tmp = tempfile.mkdtemp(prefix="stale-check-")
        self.old_app_dir = self.mod.APP_DIR
        self.mod.APP_DIR = Path(self.tmp)

    def tearDown(self):
        self.mod.APP_DIR = self.old_app_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, rel, mtime):
        p = Path(self.tmp) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n", encoding="utf-8")
        os.utime(p, (mtime, mtime))
        return p

    def _run(self, base_created):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                self.mod.stale_check(base_created)
            except SystemExit as e:
                return int(e.code or 0), buf.getvalue()
        return 0, buf.getvalue()

    def test_newer_source_is_rejected(self):
        """有文件比基底新 → 退出 2，并提示先重建基底."""
        self._make("backend/main.py", 2_000_000_000)
        code, out = self._run(1_000_000_000)
        self.assertEqual(code, 2)
        self.assertIn("基底镜像比源码旧", out)
        self.assertIn("scripts/build_dev_image.sh", out)   # DEPS-3a：提示指到构建入口
        self.assertNotIn("scripts/up.sh", out)              # 不再提示 up.sh（那一跑会删开发容器、重写凭据文件）

    def test_older_source_passes(self):
        """都比基底旧 → 退出 0."""
        self._make("backend/main.py", 500_000_000)
        self._make("frontend/index.html", 500_000_000)
        code, out = self._run(1_000_000_000)
        self.assertEqual(code, 0)
        self.assertNotIn("基底镜像比源码旧", out)


if __name__ == "__main__":
    unittest.main()
