"""screen.py — 容器内桌面与网页看屏的服务端状态（v0.17，README 二十九 3 小节）.

只负责这几件事（全部标准库）：
- ControlRegistry：操作权注册表——观看路（cid）join／leave，操作权同一时刻至多
  一路持有（acquire／release），持有者 leave 自动释放，无权路被丢弃的帧计数；
- desktop_running()：探测 127.0.0.1:$STUDIO_VNC_PORT 的 VNC 是否可连（结果缓存 2 秒，
  探测失败也是结果，同样缓存）；
- vnc_port()／display()／geometry()：读环境变量（STUDIO_VNC_PORT、
  STUDIO_DESKTOP_DISPLAY、STUDIO_DESKTOP_GEOMETRY），每次调用现读（测试可改）；
- readonly_filter()：**只读观看者的上行过滤**——按 RFB 消息类型过滤，不按帧首字节
  （K1：整帧首字节判型会被「一帧里夹带点击」绕过，见函数注释）。

不碰任何网络长连接——VNC 桥在 main.py 的 /ws/screen。
"""

from __future__ import annotations

import os
import socket
import threading
import time

VNC_HOST = "127.0.0.1"          # Xvnc 只听回环（工单红线）
DESKTOP_PROBE_CACHE_S = 2.0     # 探测结果缓存


class ControlRegistry:
    """看屏操作权：同一时刻至多一路持有；cid 缺省或非法按坏参数处理（上层回 400）."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._holder: str | None = None
        self._viewers: set[str] = set()
        self._dropped = 0

    # ---- 观看路生命周期 -------------------------------------------------
    def join(self, cid: str) -> None:
        if not self._valid(cid):
            return
        with self._lock:
            self._viewers.add(cid)

    def leave(self, cid: str) -> None:
        if not self._valid(cid):
            return
        with self._lock:
            self._viewers.discard(cid)
            if self._holder == cid:      # 持有者离开自动释放
                self._holder = None

    # ---- 操作权 ----------------------------------------------------------
    def acquire(self, cid: str) -> bool:
        if not self._valid(cid):
            return False
        with self._lock:
            if self._holder is None or self._holder == cid:
                self._holder = cid
                return True
            return False

    def release(self, cid: str) -> bool:
        if not self._valid(cid):
            return False
        with self._lock:
            if self._holder == cid:
                self._holder = None
                return True
            return False

    # ---- 只读帧计数 ------------------------------------------------------
    def drop_frame(self) -> None:
        with self._lock:
            self._dropped += 1

    # ---- 状态 ------------------------------------------------------------
    @property
    def holder(self) -> str | None:
        with self._lock:
            return self._holder

    @property
    def viewers(self) -> int:
        """当前观看路数（人数）."""
        with self._lock:
            return len(self._viewers)

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    @staticmethod
    def _valid(cid: object) -> bool:
        return isinstance(cid, str) and bool(cid.strip())


_registry = ControlRegistry()


def registry() -> ControlRegistry:
    return _registry


# ---- 只读过滤（K1）：按 RFB 消息类型，不按帧首字节 -------------------------
#
# 客户端→服务端的上行消息类型（RFB 协议）：
RFB_SET_PIXEL_FORMAT = 0        # 20 字节
RFB_SET_ENCODINGS = 2           # 4 ＋ 4×编码个数
RFB_FB_UPDATE_REQUEST = 3       # 10 字节
RFB_KEY_EVENT = 4               # 8 字节
RFB_POINTER_EVENT = 5           # 6 字节
RFB_CLIENT_CUT_TEXT = 6         # 8 ＋ 文本长度
RFB_ENABLE_CONTINUOUS_UPDATES = 150   # 10 字节（noVNC 真实消息，见下）
RFB_FENCE = 248                 # 10 字节（clientFence；工单把 248 写成
#   「EnableContinuousUpdates」，但 vendored noVNC 源码实查：
#   enableContinuousUpdates 发的是 150，248 是 Fence——同为 10 字节，
#   都只控画面流／同步屏障、不含输入事件，照放行）
RFB_SET_DESKTOP_SIZE = 250      # 12 字节
RFB_EXTENDED_DESKTOP_SIZE = 251  # 15 字节

# 握手：版本回应 12 ＋ 安全类型选择 1 ＋ ClientInit 1 ＝ 14 字节（客户端上行）
RFB_HANDSHAKE_LEN = 14

# 只读观看者允许的上行消息：握手之外只放行这些（画面与编码协商必需）
RFB_READONLY_ALLOWED = frozenset({
    RFB_SET_PIXEL_FORMAT,
    RFB_SET_ENCODINGS,
    RFB_FB_UPDATE_REQUEST,
    RFB_ENABLE_CONTINUOUS_UPDATES,
    RFB_FENCE,
})

# 改桌面尺寸的请求——服务端分辨率定死，谁都不许改（含持有操作权的一路）
RFB_RESIZE_TYPES = frozenset({RFB_SET_DESKTOP_SIZE, RFB_EXTENDED_DESKTOP_SIZE})


def _message_length(data: bytes, i: int) -> int:
    """从 i 处起一条 RFB 消息的完整长度；类型未知或长度算不出时返回 0.

    SetEncodings 的编码个数取 data[i+2:i+4]（大端）；ClientCutText 的文本
    长度取 data[i+4:i+8]（大端）。
    """
    t = data[i]
    if t == RFB_SET_PIXEL_FORMAT:
        return 20
    if t == RFB_SET_ENCODINGS:
        if len(data) < i + 4:
            return 0
        return 4 + 4 * int.from_bytes(data[i + 2:i + 4], "big")
    if t == RFB_FB_UPDATE_REQUEST:
        return 10
    if t == RFB_KEY_EVENT:
        return 8
    if t == RFB_POINTER_EVENT:
        return 6
    if t == RFB_CLIENT_CUT_TEXT:
        if len(data) < i + 8:
            return 0
        ln = 8 + int.from_bytes(data[i + 4:i + 8], "big")
        if ln > 1_048_576:              # 长度非法（负数当无符号读出巨大值）
            return 0
        return ln
    if t == RFB_ENABLE_CONTINUOUS_UPDATES:
        return 10
    if t == RFB_FENCE:
        return 10
    if t == RFB_SET_DESKTOP_SIZE:
        return 12
    if t == RFB_EXTENDED_DESKTOP_SIZE:
        return 15
    return 0


def readonly_filter(data: bytes, handshake_done: int) -> tuple[bytes, int, int]:
    """只读观看者的上行过滤：按 RFB 消息类型放行／丢弃（K1）.

    返回 (可转发的字节, 新的握手字节数, 丢弃计数)：
    - 握手固定 14 字节原样放行；拆成 12／1／1 三帧送来也照样放行
      （handshake_done 跨帧累计）；
    - 握手之后只放行画面/编码协商必需的消息：SetPixelFormat(0,20)、
      FrameBufferUpdateRequest(3,10)、SetEncodings(2,4+4×个数)、
      EnableContinuousUpdates(150,10)、Fence(248,10)；
    - 其余类型一律丢弃：KeyEvent 4／PointerEvent 5／ClientCutText 6／
      SetDesktopSize 250／ExtendedDesktopSize 251／一切未知类型；
    - 长度不够（半包）或类型算不出长度 → 丢弃剩余。
    - **150 必须放行**：连续更新流是画面通道本身（工单的「拦了画面会停」），
      实测丢掉它 noVNC 会等不到任何画面（2026-12-05 补做实测：canvas 全黑、
      Xvnc 报 0 rects；vendored noVNC 源码 enableContinuousUpdates 发 150）。

    丢弃计数口径：**一帧里出现被拦内容即计 1**（工单实测清单 1：A 行是一帧
    夹带两次点击，期望 +1；B 行拆成三帧，期望 +2）。

    半包（消息长度算不出或不够）的记账细则：整帧第一条消息就这么短 → 计一次
    丢弃；已经解析出完整消息之后的零碎尾巴 → 不计（否则工单实测清单 1 的 C 行
    会多算一次——队长的 SetEncodings 帧按 4 字节计数写的，按 RFB 的 2 字节
    计数解析后剩下的尾巴解析不出消息）。

    为什么不能按帧首字节判型：只读连接把「刷帧请求＋右键按下＋抬起」塞进
    同一帧发出时，首字节是 3（刷帧请求），整帧放行 → 只读被绕过
    （队长 2026-12-05 20:50 原始协议实测）。
    """
    out = bytearray()
    i = 0
    n = len(data)
    handshake = handshake_done
    blocked = False
    complete_seen = False
    while i < n:
        if handshake < RFB_HANDSHAKE_LEN:
            take = min(RFB_HANDSHAKE_LEN - handshake, n - i)
            out += data[i:i + take]
            handshake += take
            i += take
            if handshake < RFB_HANDSHAKE_LEN:
                break                    # 握手还没收全
            continue
        t = data[i]
        ln = _message_length(data, i)
        if ln <= 0:
            blocked = True               # 未知类型：丢弃剩余
            break
        if i + ln > n:
            # 半包：丢弃剩余
            if t not in RFB_READONLY_ALLOWED or not complete_seen:
                blocked = True
            break
        if t in RFB_READONLY_ALLOWED:
            out += data[i:i + ln]
            complete_seen = True
        else:
            blocked = True
        i += ln
    return bytes(out), handshake, (1 if blocked else 0)


def contains_resize_request(data: bytes, handshake_done: int) -> tuple[bool, int]:
    """持有操作权的一路：改桌面尺寸的客户端请求（250／251）一律不放行.

    返回 (是否含改尺寸请求, 新的握手字节数)。握手之后的帧按消息类型逐条
    扫（比工单字面的「首字节判型」更严：夹带在同帧中间的改尺寸请求也拦得住）。
    """
    i = 0
    n = len(data)
    handshake = handshake_done
    while i < n:
        if handshake < RFB_HANDSHAKE_LEN:
            take = min(RFB_HANDSHAKE_LEN - handshake, n - i)
            handshake += take
            i += take
            if handshake < RFB_HANDSHAKE_LEN:
                break
            continue
        t = data[i]
        ln = _message_length(data, i)
        if ln <= 0 or i + ln > n:
            break                        # 解析不出来：按原样放行
        if t in RFB_RESIZE_TYPES:
            return True, handshake
        i += ln
    return False, handshake


# ---- 桌面探测与环境读取 ------------------------------------------------
_probe_lock = threading.Lock()
_probe_cache: dict = {"ts": 0.0, "ok": False}


def vnc_port() -> int:
    try:
        return int(os.environ.get("STUDIO_VNC_PORT") or "5999")
    except ValueError:
        return 5999


def display() -> str:
    return os.environ.get("STUDIO_DESKTOP_DISPLAY") or "99"


def geometry() -> str:
    return os.environ.get("STUDIO_DESKTOP_GEOMETRY") or "1280x800"


def desktop_running() -> bool:
    """TCP 探测 127.0.0.1:$STUDIO_VNC_PORT；结果（含失败）缓存 2 秒."""
    now = time.monotonic()
    with _probe_lock:
        if now - _probe_cache["ts"] < DESKTOP_PROBE_CACHE_S:
            return bool(_probe_cache["ok"])
    ok = False
    try:
        with socket.create_connection((VNC_HOST, vnc_port()), timeout=0.5):
            ok = True
    except OSError:
        ok = False
    with _probe_lock:
        _probe_cache["ts"] = time.monotonic()
        _probe_cache["ok"] = ok
    return ok
