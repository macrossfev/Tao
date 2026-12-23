#!/usr/bin/env python3
"""v0.11 飞书通道：长连接收发＋按钮提问＋主人绑定＋席位任务转值班席。

设计要点（README 第二十二节 2 小节）：
- 配置落盘 /share/config/feishu.json（随 /share 持久化）；绑定码与 ask 状态在内存。
- 长连接线程跑官方 SDK lark.ws.Client（auto_reconnect 默认开；外层 5 秒退避重启），
  ws_state 的可观测信号＝SDK「Lark」logger 的「connected to / connect failed /
  receive message loop exit」日志行 + on_reconnecting/on_reconnected 钩子。
- 出站三件（text/file/interactive）＋限流 30 条/分钟（超出排队到下一分钟）。
- ask 状态机 pending→answered|expired（内存）；卡片回调仅接受已绑定主人。
- 入站 im.message.receive_v1 只入队即返回（飞书要求 3 秒内 ACK），处理在工作线程。
- 任务转值班席一律走本机回环 HTTP 调既有接口（/api/snapshot、/api/panes/*/prompt、
  /api/panes/*/read?clean=1），不改 main.py 这些接口的实现。
- 审计动作：feishu.bind/unbind/send/send_file/ask/ask_answer/inbound_task/
  inbound_done/reject_unbound；不记 Secret、不记完整消息体（只记前 80 字）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import random
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

STUDIO_PORT = int(os.environ.get("STUDIO_PORT", "8410"))
CONFIG_PATH = Path("/share/config/feishu.json")
AUDIT_PATH = Path(__file__).resolve().parent.parent / "data" / "audit.jsonl"

SEND_RATE_PER_MIN = 30          # 出站限流：每分钟 30 条
REPLY_MAX_CHARS = 4000          # 任务结果回帖截断
POLL_INTERVAL_S = 4.0           # 任务结果轮询间隔
TASK_TIMEOUT_S = 1800           # 任务超时（可被 ask 覆盖；任务默认 1800）
WS_BACKOFF_S = 5.0              # SDK 停止后的外层退避
WS_STOP_JOIN_S = 10.0           # v0.14 停 ws 旧线程的 join 上限（补做 F2）
BIND_CODE_TTL_S = 600           # 绑定码 10 分钟有效
UNBOUND_WARN_INTERVAL_S = 60    # 未绑定提醒：每发送者每分钟最多一次
ASK_MAX_OPTIONS = 4             # 一题最多 4 个按钮
ASK_MAX_TIMEOUT_S = 3600        # REST 层 ask 上限
NOTIFY_POLL_INTERVAL_S = 5.0    # v0.12 提醒线程：每 5 秒取一次本机 snapshot
NOTIFY_DEDUP_S = 600.0          # 同席位 10 分钟内最多提醒一次

# 上传 file_type 映射（按扩展名；映射之外的扩展名一律拒发）
FILE_TYPE_MAP = {
    ".opus": "opus", ".mp4": "mp4", ".pdf": "pdf",
    ".doc": "doc", ".docx": "docx", ".xls": "xls", ".xlsx": "xlsx",
    ".ppt": "ppt", ".pptx": "pptx",
    ".txt": "stream", ".md": "stream", ".csv": "stream", ".json": "stream",
    ".log": "stream", ".png": "stream", ".jpg": "stream", ".jpeg": "stream",
    ".gif": "stream", ".webp": "stream", ".svg": "stream", ".zip": "stream",
}


class FeishuError(Exception):
    """带 HTTP 语义的通道错误：status 供 REST 层映射（409/400/503/502）。"""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# ---------------------------------------------------------------- 状态与配置

_lock = threading.RLock()
_app_id = ""
_app_secret = ""
_running = False
_started = False
_ws_state = "idle"            # idle | connecting | up | error
_last_event_at = 0.0
_last_error = ""
_rest_client: Any = None
_ws_thread: threading.Thread | None = None
_worker_thread: threading.Thread | None = None
_ws_client: Any = None          # v0.14：当前 ws 客户端（stop() 真停要用）
_ws_generation = 0              # v0.14：连接代次；滞留旧 loop 的停令协程凭它失效
_inbound: "queue.Queue[dict]" = queue.Queue()
_seen_events: deque = deque(maxlen=256)
_outbound_ts: deque = deque()                    # 出站时间戳（限流窗口）
_bind_code = {"code": "", "expires_at": 0.0}
_unbound_warned: dict[str, float] = {}
_asks: dict[str, dict] = {}
_task: dict | None = None     # {pane_id, seat_name, message_id, started_at, baseline, question}
# v0.12 提醒线程状态
_notify_thread: threading.Thread | None = None
_notify_first = True                          # 容器启动后第一拍只建基线不发
_last_statuses: dict[str, str] = {}           # pane_id → 上一拍 agent_status
_last_blocked_notify: dict[str, float] = {}   # pane_id → 上次提醒时刻（10 分钟去重）

_default_config = {
    "bound_open_id": "",
    "bound_name": "",
    "bound_at": "",
    "duty_ws": "cap1",
    "duty_label": "cap1",
    "public_base_url": "",
    "notify_blocked": True,
}
_config: dict = dict(_default_config)


def load_config() -> None:
    global _config
    data: dict = {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    with _lock:
        cfg = dict(_default_config)
        for k in _default_config:
            if k in data:
                cfg[k] = data[k]
        _config = cfg


# v0.13.1：模块导入即读盘一次——绑定关系与设置（值班席位/网址/提醒开关）不再依赖
# 凭据解锁；未解锁时面板照常显示已有绑定，主人可先行预配置（load_config 只读盘，无副作用）。
load_config()


def save_config() -> None:
    with _lock:
        cfg = dict(_config)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def set_config(patch: dict) -> dict:
    allowed = ("duty_ws", "duty_label", "public_base_url", "notify_blocked")
    with _lock:
        for k in allowed:
            if k in patch:
                if k == "notify_blocked":
                    _config[k] = bool(patch[k])
                else:
                    _config[k] = str(patch[k] or "")
        cfg = dict(_config)
    save_config()
    return cfg


def config_snapshot() -> dict:
    with _lock:
        return dict(_config)


# ---------------------------------------------------------------- 审计

def audit(action: str, detail: Any = None) -> None:
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "action": action,
               "pane_id": "feishu", "detail": detail}
        with AUDIT_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _clip(s: str, n: int = 80) -> str:
    s = (s or "").replace("\n", " ")
    return s[:n]


# ---------------------------------------------------------------- v0.14 向导「先测一下」

TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"


def probe_credentials(app_id: str, app_secret: str) -> dict:
    """直接向飞书取一次 tenant_access_token 验凭据真伪；只回 {ok, code, msg}.

    令牌随响应丢弃、不落盘不进日志（README 第二十六节 2/3 小节）；code=0 才算通。
    """
    body = json.dumps({"app_id": app_id or "", "app_secret": app_secret or ""}).encode("utf-8")
    req = urllib.request.Request(
        TOKEN_URL, data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            return {"ok": False, "code": e.code, "msg": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001 — 网络不通／超时
        return {"ok": False, "code": -1, "msg": f"网络错误: {type(e).__name__}"}
    try:
        code = int(data.get("code", -1))
    except (TypeError, ValueError):
        code = -1
    msg = _clip(str(data.get("msg", "")), 120) or ("ok" if code == 0 else "失败")
    return {"ok": code == 0, "code": code, "msg": msg}


# ---------------------------------------------------------------- 启停与长连接

def enabled() -> bool:
    return bool(_app_id and _app_secret)


def init(app_id: str, app_secret: str) -> None:
    global _app_id, _app_secret
    _app_id = app_id or ""
    _app_secret = app_secret or ""
    load_config()


def start() -> None:
    """凭据齐备时由 main.py lifespan 调用；幂等。

    v0.14 补做 F2：SDK 的 ws 事件循环是模块级单例，旧线程没退出绝不起新线程
    （两线程先后 run_until_complete 必撞「This event loop is already running」）。
    """
    global _started, _running, _ws_generation, _ws_thread, _worker_thread
    if _started or not enabled():
        return
    _attach_lark_log_observer()
    if not _retire_ws_thread():
        return                    # 旧线程 10 秒还没退：报 error，不起新连接
    _retire_worker_thread()
    with _lock:
        if _started:              # 并发双进：先到者已起好
            return
        _started = True
        _running = True
        _ws_generation += 1       # 新连接一代；滞留旧 loop 的停令协程由此失效
        _set_ws("idle")
        _worker_thread = threading.Thread(target=_worker_loop, name="feishu-worker", daemon=True)
        _worker_thread.start()
        _ws_thread = threading.Thread(target=_ws_loop, name="feishu-ws", daemon=True)
        _ws_thread.start()
    start_notify()


# ---------------------------------------------------------------- 等待确认提醒线程（v0.12）

def start_notify() -> None:
    """启动「等待确认」提醒守护线程；幂等（测试可直接调它复位）。

    v0.15 顺带修复「提醒线程一次性」：_notify_loop 退出时自清 _notify_thread——
    此前 stop() 后线程随 _running 退出但句柄仍在，start_notify() 见句柄非空
    不再重建，上锁再解锁后提醒直到进程重启都不工作。
    """
    global _notify_thread, _notify_first, _last_statuses, _last_blocked_notify
    with _lock:
        if _notify_thread is not None:
            return
        _notify_first = True
        _last_statuses = {}
        _last_blocked_notify = {}
        t = threading.Thread(target=_notify_loop, name="feishu-notify", daemon=True)
        _notify_thread = t
    t.start()


def _notify_loop() -> None:
    global _notify_thread
    try:
        while _running:
            time.sleep(NOTIFY_POLL_INTERVAL_S)
            if not _running:
                break
            try:
                snap = _api("GET", "/api/snapshot", timeout=8)
            except Exception:  # noqa: BLE001
                continue  # 控制面没起来/重启中：本拍放弃，下一拍再取
            try:
                _notify_tick(snap.get("panes") or [])
            except Exception as e:  # noqa: BLE001
                audit("feishu.notify_error", {"err": _clip(f"{type(e).__name__}: {e}", 120)})
    finally:
        # v0.15：退出时把句柄还回去（只清自己的），下次 start_notify() 才能重建
        with _lock:
            if _notify_thread is threading.current_thread():
                _notify_thread = None


def _notify_tick(panes: list[dict]) -> None:
    """对一拍 snapshot 做一次检查（测试入口：fake snapshot 序列直接喂它）。
    第一拍只建基线不发；此后「非 blocked→blocked」且 notify_blocked 为真且已绑定
    主人、且同席位距上次提醒 ≥10 分钟 → 发提醒卡片。"""
    global _notify_first
    now = time.time()
    with _lock:
        first = _notify_first
        _notify_first = False
    for p in panes:
        pid = p.get("pane_id") or ""
        st = (p.get("agent_status") or "").lower()
        with _lock:
            was = _last_statuses.get(pid, "")
            _last_statuses[pid] = st
        if first or st != "blocked" or was == "blocked":
            continue
        cfg = config_snapshot()
        if not cfg.get("notify_blocked") or not (cfg.get("bound_open_id") or ""):
            continue
        with _lock:
            last = _last_blocked_notify.get(pid, 0.0)
            if now - last < NOTIFY_DEDUP_S:
                continue
            _last_blocked_notify[pid] = now
        try:
            send_card(_blocked_card(p))
            audit("feishu.notify_blocked",
                  {"seat": f"{p.get('ws_label')}/{p.get('label')}"})
        except Exception:  # noqa: BLE001
            pass


def _blocked_card(pane: dict) -> dict:
    """提醒卡片：标题「⚠ {ws}/{label} 等待确认」；public_base_url 非空时附「打开网页」按钮。"""
    seat_name = f"{pane.get('ws_label')}/{pane.get('label')}"
    base = (config_snapshot().get("public_base_url") or "").rstrip("/")
    elements: list[dict] = [
        {"tag": "div", "text": {"tag": "lark_md",
                                "content": "席位停下等你拍板，处理完会继续。"}},
    ]
    if base:
        elements.append({"tag": "action", "actions": [
            {"tag": "button",
             "text": {"tag": "plain_text", "content": "打开网页"},
             "type": "primary",
             "url": f"{base}?pane={pane.get('pane_id') or ''}"}]})
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": f"⚠ {seat_name} 等待确认"},
                   "template": "orange"},
        "elements": elements,
    }


def stop() -> None:
    """停通道：翻标志位＋真停 SDK 长连接（v0.14 补做 F2）。

    旧 ws 线程若卡在 SDK 的 run_until_complete 里，往其事件循环投「取消全部任务」
    协程：CancelledError 穿透 SDK 的 except Exception（不会触发 _reconnect），
    run_until_complete 直接上抛，旧线程随即退出；然后 join（上限 WS_STOP_JOIN_S）。
    不持 _lock：旧线程退出路径要经 _set_ws 抢同一把锁，持锁 join 会互相等死。
    """
    global _running, _started
    _running = False
    _started = False
    th = _ws_thread
    if th is not None and th.is_alive():
        _halt_ws_client(_ws_client)
        th.join(timeout=WS_STOP_JOIN_S)


def reset_credentials() -> None:
    """v0.13 保险箱上锁：停连接并清内存凭据（enabled() 随即 False；绑定关系仍留在配置文件）。"""
    global _app_id, _app_secret, _last_error
    stop()                    # 先停（不持锁，见 stop() 注）；旧线程退出要抢 _set_ws 的 _lock
    with _lock:
        _app_id = ""
        _app_secret = ""
        _set_ws("idle")
        _last_error = ""


def status_snapshot() -> dict:
    with _lock:
        cfg = dict(_config)
        task_running = _task is not None
        task_started = (_task or {}).get("started_at") or 0.0
    return {
        "enabled": enabled(),
        "app_id_present": bool(_app_id),
        "ws_state": _ws_state,
        "last_event_at": _last_event_at,
        "last_error": _last_error,
        "bound": bool(cfg.get("bound_open_id")),
        "bound_name": cfg.get("bound_name") or "",
        "bound_at": cfg.get("bound_at") or "",
        "duty": {"ws": cfg.get("duty_ws"), "label": cfg.get("duty_label")},
        "public_base_url": cfg.get("public_base_url") or "",
        "notify_blocked": bool(cfg.get("notify_blocked")),
        "in_flight": task_running,
        "in_flight_seconds": round(time.time() - task_started, 1) if task_running else 0,
        "outbound_count_1m": _outbound_count(),
    }


def _set_ws(state: str, err: str = "") -> None:
    global _ws_state, _last_error
    with _lock:
        _ws_state = state
        if err:
            _last_error = err[:200]


def _default_ws_factory() -> Any:
    import lark_oapi as lark
    from lark_oapi.core.enum import LogLevel
    client = lark.ws.Client(
        _app_id, _app_secret,
        event_handler=_build_dispatcher(),
        log_level=LogLevel.INFO,       # 不低于 INFO，防 DEBUG 打出请求体
        auto_reconnect=True,
    )
    client.on_reconnecting = lambda: _set_ws("connecting")
    client.on_reconnected = lambda: _set_ws("up")
    return client


# 测试接缝：测试用 fake 传输层替换这两个工厂（先占位，工厂函数在下方定义后回填）
ws_factory: Callable[[], Any] = lambda: _default_ws_factory()
rest_factory: Callable[[], Any] = lambda: _default_rest_factory()


class _WsStateLogObserver(logging.Handler):
    """SDK「Lark」logger 的状态观察：connected to→up；connect failed/loop exit→error。
    这是 ws_state 的第一手可观测信号（SDK 1.9.0 源码，ws/client.py）。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if "connected to" in msg:
            _set_ws("up")
        elif "connect failed" in msg or "receive message loop exit" in msg:
            _set_ws("error", msg)


_lark_observer_attached = False


def _attach_lark_log_observer() -> None:
    global _lark_observer_attached
    if _lark_observer_attached:
        return
    _lark_observer_attached = True
    h = _WsStateLogObserver()
    h.setLevel(logging.INFO)
    logging.getLogger("Lark").addHandler(h)


def _bind_sdk_loop() -> None:
    """v0.14 补做 F2 附带修复：把 ws 线程的事件循环绑到 SDK 的模块级 loop。

    SDK 的 ExpiringCache（ws/client.py:173，每个客户端一个）在构造里
    get_event_loop() 建 cron 任务——ws 线程本无 loop，会新建一个永不运行的
    线程私有 loop，cron 任务成死胎，客户端被 GC 时 __del__.cancel() 打出
    「Task was destroyed but it is pending」。绑定同源后 cron 任务随连接一起
    被 stop() 正常取消，不再产生死胎任务。fake 工厂（宿主单测）无 SDK，跳过。
    """
    try:
        import lark_oapi.ws.client as lark_ws
        sdk_loop = getattr(lark_ws, "loop", None)
        if sdk_loop is not None:
            asyncio.set_event_loop(sdk_loop)
    except Exception:  # noqa: BLE001 — 无 SDK 的环境（宿主单测）
        pass


def _ws_loop() -> None:
    global _ws_client
    _bind_sdk_loop()
    while _running:
        try:
            _ws_client = ws_factory()
            _set_ws("connecting")
            _ws_client.start()  # SDK 内部 auto_reconnect；正常情况下一直阻塞
        except asyncio.CancelledError:
            pass  # stop() 的主动停经 SDK 事件循环冒出：不算 error（lock/reset 随后置 idle）
        except Exception as e:  # noqa: BLE001
            _set_ws("error", f"{type(e).__name__}: {e}")
        if not _running:
            break
        time.sleep(WS_BACKOFF_S)  # SDK 不自动重连则外层 5 秒退避重启
    _ws_client = None


def _halt_ws_client(client: Any) -> None:
    """v0.14 补做 F2：真停 SDK 长连接——往其模块级事件循环投「取消全部任务」协程。

    只对真实 lark_oapi ws 客户端生效（fake 客户端走 _running 标志退出，测试接缝行为不变）；
    loop 没在跑时协程排在就绪队列里，loop 下次一跑即生效。只取消、不 loop.stop()：
    被 await 的任务收 CancelledError 后 run_until_complete 直接上抛——SDK 的
    except Exception 拦不住 CancelledError；若改投 RuntimeError（loop.stop()）反而
    会在 _connect 段被 SDK 当「connect failed」吞掉而进无限重连。
    generation 哨兵防陈旧协程：停令滞留过久时，新连接的 loop 周期里它一律空转。
    """
    if client is None:
        return
    try:
        import lark_oapi.ws.client as lark_ws
    except Exception:  # noqa: BLE001 — 无 SDK 的环境（宿主单测）：无可停
        return
    if not isinstance(client, lark_ws.Client):
        return
    ws_loop = getattr(lark_ws, "loop", None)
    if ws_loop is None or ws_loop.is_closed():
        return
    gen = _ws_generation

    async def _cancel_all() -> None:
        if gen != _ws_generation:
            return  # 停令滞留到新连接的 loop 周期里才执行：不取消任何任务
        cur = asyncio.current_task()
        victims = [t for t in asyncio.all_tasks(ws_loop) if t is not cur]
        for t in victims:
            t.cancel()
        if victims:
            await asyncio.gather(*victims, return_exceptions=True)

    try:
        asyncio.run_coroutine_threadsafe(_cancel_all(), ws_loop)
    except Exception:  # noqa: BLE001
        pass


def _retire_ws_thread() -> bool:
    """旧 ws 线程收尾：活着就补一次停令并 join（上限 WS_STOP_JOIN_S）。
    返回 True＝已退出（可起新线程）；False＝仍未退出（不得再起，防共用模块级 loop）。"""
    global _ws_thread
    th = _ws_thread
    if th is not None and th.is_alive():
        _halt_ws_client(_ws_client)
        th.join(timeout=WS_STOP_JOIN_S)
    if th is not None and th.is_alive():
        _set_ws("error", "旧 ws 线程未退出，暂不起新连接")
        return False
    _ws_thread = None
    return True


def _retire_worker_thread() -> None:
    """旧入站工作线程收尾：_running 已为 False，它一拍（≤1 秒）内自退；join 兜底防攒线程。"""
    global _worker_thread
    th = _worker_thread
    if th is not None and th.is_alive():
        th.join(timeout=3.0)


# ---------------------------------------------------------------- 事件分发

def _build_dispatcher() -> Any:
    import lark_oapi as lark
    return (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(_on_event_message)
        .register_p2_card_action_trigger(_on_card_action)
        .build()
    )


def _on_event_message(data: Any) -> None:
    """飞书要求 3 秒内返回：只取字段、去重、入队，处理全在工作线程。"""
    global _last_event_at
    try:
        _last_event_at = time.time()
        ev = getattr(data, "event", None)
        msg = getattr(ev, "message", None)
        header = getattr(data, "header", None)
        if msg is None:
            return
        eid = (getattr(header, "event_id", "") or "") + "|" + (msg.message_id or "")
        with _lock:
            if eid in _seen_events:
                return
            _seen_events.append(eid)
        _inbound.put({
            "open_id": getattr(getattr(ev, "sender", None), "sender_id", None).open_id
            if getattr(ev, "sender", None) and getattr(ev.sender, "sender_id", None) else "",
            "message_id": msg.message_id or "",
            "chat_type": msg.chat_type or "",
            "msg_type": msg.message_type or "",
            "content": msg.content or "",
            "mentions": [
                {"key": m.get("key") if isinstance(m, dict) else getattr(m, "key", ""),
                 "name": m.get("name") if isinstance(m, dict) else getattr(m, "name", "")}
                for m in (msg.mentions or [])
            ] if msg.mentions else [],
            "event_id": getattr(header, "event_id", "") or "",
        })
    except Exception as e:  # noqa: BLE001
        _set_ws("error", f"inbound parse: {type(e).__name__}: {e}")


def _on_card_action(data: Any):
    """卡片按钮回调：仅已绑定主人可答；返回 SDK toast 响应。"""
    global _last_event_at
    _last_event_at = time.time()
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        CallBackToast,
        P2CardActionTriggerResponse,
    )
    ev = getattr(data, "event", None)
    op = getattr(ev, "operator", None)
    act = getattr(ev, "action", None)
    open_id = getattr(op, "open_id", "") or ""
    value = dict(getattr(act, "value", None) or {})
    ask_id = str(value.get("ask_id") or "")
    opt = str(value.get("opt") or "")
    rec = _answer_ask(ask_id, opt, open_id)
    if rec is None:
        return P2CardActionTriggerResponse(
            toast=CallBackToast(type="info", content="该提问已结束或不是你的提问"))
    audit("feishu.ask_answer", {"ask_id": ask_id, "opt": _clip(opt), "by": open_id})
    _patch_card_answered(rec.get("message_id") or "", opt)  # 尽力而为，失败不报错
    return P2CardActionTriggerResponse(
        toast=CallBackToast(type="success", content=f"已选择：{opt}"))


def _answer_ask(ask_id: str, opt: str, open_id: str) -> dict | None:
    now = time.time()
    with _lock:
        rec = _asks.get(ask_id)
        if not rec or rec["status"] != "pending":
            return None
        if rec["expires_at"] <= now:
            rec["status"] = "expired"
            return None
        if not open_id or open_id != (_config.get("bound_open_id") or ""):
            return None
        rec["status"] = "answered"
        rec["answer"] = opt
        rec["answered_by"] = open_id
        rec["answered_at"] = now
        return dict(rec)


def ask_snapshot(ask_id: str) -> dict | None:
    now = time.time()
    with _lock:
        rec = _asks.get(ask_id)
        if not rec:
            return None
        if rec["status"] == "pending" and rec["expires_at"] <= now:
            rec["status"] = "expired"
        return {k: rec.get(k) for k in (
            "ask_id", "status", "answer", "answered_by", "answered_at", "question", "expires_at",
            "options", "pane_id", "feishu")}


# ---------------------------------------------------------------- 出站（REST 客户端）

def _default_rest_factory() -> Any:
    import lark_oapi as lark
    from lark_oapi.core.enum import LogLevel
    return (lark.Client.builder()
            .app_id(_app_id).app_secret(_app_secret)
            .log_level(LogLevel.INFO)
            .build())


def _rest() -> Any:
    global _rest_client
    with _lock:
        if _rest_client is None:
            _rest_client = rest_factory()
        return _rest_client


def _outbound_count() -> int:
    now = time.time()
    with _lock:
        while _outbound_ts and now - _outbound_ts[0] >= 60.0:
            _outbound_ts.popleft()
        return len(_outbound_ts)


def _outbound_gate() -> None:
    """每分钟最多 30 条；满员则排队等到下一分钟（锁外 sleep）。"""
    while True:
        now = time.time()
        with _lock:
            while _outbound_ts and now - _outbound_ts[0] >= 60.0:
                _outbound_ts.popleft()
            if len(_outbound_ts) < SEND_RATE_PER_MIN:
                _outbound_ts.append(now)
                return
            wait = 60.0 - (now - _outbound_ts[0]) + 0.05
        time.sleep(max(wait, 0.1))


def _require_master() -> str:
    with _lock:
        oid = _config.get("bound_open_id") or ""
    if not oid:
        raise FeishuError(409, "未绑定主人：先在网页『飞书』取绑定码，由主人在飞书发送完成绑定")
    return oid


def _api_call(fn: Callable[[Any], Any]) -> Any:
    resp = fn(_rest())
    ok = bool(getattr(resp, "success", lambda: False)())
    if not ok:
        msg = ""
        try:
            msg = str(getattr(resp, "msg", "") or getattr(resp, "raw", lambda: "")())
        except Exception:  # noqa: BLE001
            msg = "unknown"
        raise FeishuError(502, f"飞书 API 失败: {_clip(msg, 120)}")
    return resp


def send_text(text: str) -> str:
    """发给主人，返回 message_id。未绑定 409。"""
    oid = _require_master()
    return _send_message(oid, "text", json.dumps({"text": text}, ensure_ascii=False))


def _send_message(receive_id: str, msg_type: str, content_json: str) -> str:
    import lark_oapi as lark
    import lark_oapi.api.im.v1 as imv1
    _outbound_gate()
    req = (imv1.CreateMessageRequest.builder()
           .receive_id_type("open_id")
           .request_body(imv1.CreateMessageRequestBody.builder()
                         .receive_id(receive_id)
                         .msg_type(msg_type)
                         .content(content_json)
                         .build())
           .build())
    resp = _api_call(lambda c: c.im.v1.message.create(req))
    mid = ""
    try:
        mid = resp.data.message_id or ""
    except Exception:  # noqa: BLE001
        pass
    audit("feishu.send", {"msg_type": msg_type, "len": len(content_json)})
    return mid


def send_card(card: dict) -> str:
    oid = _require_master()
    return _send_message(oid, "interactive", json.dumps(card, ensure_ascii=False))


def send_file(path: str, caption: str = "") -> str:
    """上传 /share 内文件并推给主人；映射外扩展名拒发；caption 以文本跟发。
    v0.12 收紧校验顺序：先验路径（不在 /share 内 → 400），再验主人绑定（未绑定 → 409），
    之后才查存在与扩展名——未绑定状态下传 /share 外路径也必须报 400。"""
    import lark_oapi.api.im.v1 as imv1
    p = Path(path or "").resolve()
    root = Path("/share").resolve()
    if p != root and root not in p.parents:
        raise FeishuError(400, f"路径必须在 /share 内：{p}")
    oid = _require_master()
    if not p.is_file():
        raise FeishuError(400, f"文件不存在：{p}")
    ftype = FILE_TYPE_MAP.get(p.suffix.lower())
    if not ftype:
        raise FeishuError(400, f"不支持的扩展名（{p.suffix or '无'}），已拒发")
    _outbound_gate()
    with p.open("rb") as f:
        req = (imv1.CreateFileRequest.builder()
               .request_body(imv1.CreateFileRequestBody.builder()
                             .file_type(ftype)
                             .file_name(p.name)
                             .file(f)
                             .duration(0)
                             .build())
               .build())
        resp = _api_call(lambda c: c.im.v1.file.create(req))
    try:
        file_id = resp.data.file_id
    except Exception:  # noqa: BLE001
        raise FeishuError(502, "上传成功但未返回 file_id")  # noqa: B904
    mid = _send_message(oid, "file", json.dumps({"file_id": file_id}, ensure_ascii=False))
    audit("feishu.send_file", {"name": _clip(p.name), "file_type": ftype, "bytes": p.stat().st_size})
    if caption:
        send_text(caption)
    return mid


# ---------------------------------------------------------------- 提问（ask）

def _ask_card(ask_id: str, question: str, options: list[str], timeout_s: int) -> dict:
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": "❓ 需要主人拍板"},
                   "template": "blue"},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": question}},
            {"tag": "action", "actions": [
                {"tag": "button",
                 "text": {"tag": "plain_text", "content": opt},
                 "type": "primary",
                 "value": {"ask_id": ask_id, "opt": opt}}
                for opt in options
            ]},
            {"tag": "note", "elements": [
                {"tag": "plain_text", "content": f"{timeout_s} 秒内不点视为过期"}]},
        ],
    }


def create_ask(question: str, options: list[str], timeout_s: int = 600,
               pane_id: str = "") -> dict:
    """登记一题多按钮提问；飞书配了就发卡片（第 44 班 15.5）。
    没配飞书、没绑主人、发卡片失败：照常登记、不发卡片、不撤销提问（feishu=false）。
    返回 ask 记录（ask_id/expires_at/feishu）。"""
    if not (1 <= len(options) <= ASK_MAX_OPTIONS):
        raise FeishuError(400, f"选项数量须在 1~{ASK_MAX_OPTIONS} 之间")
    timeout_s = max(5, min(int(timeout_s), ASK_MAX_TIMEOUT_S))
    ask_id = f"ask_{int(time.time() * 1000):x}_{random.randint(1000, 9999)}"
    expires_at = time.time() + timeout_s
    with _lock:
        _asks[ask_id] = {
            "ask_id": ask_id, "question": question, "options": list(options),
            "status": "pending", "answer": None, "answered_by": None,
            "answered_at": None, "expires_at": expires_at, "message_id": "",
            "pane_id": pane_id or "", "feishu": False,
        }
    sent = False
    if enabled():
        try:
            mid = send_card(_ask_card(ask_id, question, options, timeout_s))
            sent = True
            with _lock:
                if ask_id in _asks:
                    _asks[ask_id]["message_id"] = mid
                    _asks[ask_id]["feishu"] = True
        except Exception:  # noqa: BLE001 —— 发不出去不撤销提问（15.5）
            pass
    audit("feishu.ask", {"ask_id": ask_id, "options": len(options), "timeout_s": timeout_s,
                         "pane_id": pane_id or "", "feishu": sent})
    return {"ask_id": ask_id, "expires_at": expires_at, "feishu": sent}


def answer_from_web(ask_id: str, opt: str) -> dict:
    """网页作答（15.5）：登录着的人就是主人，不走「仅已绑定主人可答」。
    不存在 404；已答或过期 409（到期的顺手落状态）；opt 与登记选项逐字不符 400。
    成：改状态、尽力把飞书卡片改成「已选择」、审计 by=web。"""
    with _lock:
        rec = _asks.get(ask_id)
        if not rec:
            raise FeishuError(404, f"ask 不存在: {ask_id}")
        if rec["status"] != "pending":
            raise FeishuError(409, "该提问已结束")
        if rec["expires_at"] <= time.time():
            rec["status"] = "expired"
            raise FeishuError(409, "提问已过期")
        if opt not in rec["options"]:
            raise FeishuError(400, "opt 与提问登记的选项不符")
        rec["status"] = "answered"
        rec["answer"] = opt
        rec["answered_by"] = "web"
        rec["answered_at"] = time.time()
        mid = rec.get("message_id") or ""
    audit("feishu.ask_answer", {"ask_id": ask_id, "opt": _clip(opt), "by": "web"})
    if mid:
        _patch_card_answered(mid, opt)   # 尽力而为，失败不报错
    return {"ok": True, "ask_id": ask_id, "answer": opt}


def pending_asks_for(pane_id: str) -> list[dict]:
    """这一格登记的、还没答也没过期的提问（15.5：网页待答清单跟着格数据走）。
    到期的顺手落成 expired。"""
    now = time.time()
    out: list[dict] = []
    with _lock:
        for rec in _asks.values():
            if rec.get("pane_id") != pane_id or rec["status"] != "pending":
                continue
            if rec["expires_at"] <= now:
                rec["status"] = "expired"
                continue
            out.append({"ask_id": rec["ask_id"], "question": rec["question"],
                        "options": list(rec["options"]), "expires_at": rec["expires_at"],
                        "feishu": bool(rec.get("feishu"))})
    return out


def _patch_card_answered(message_id: str, opt: str) -> None:
    """回答后尽力把卡片改成「已回答」态；失败不报错。"""
    if not message_id:
        return
    try:
        import lark_oapi.api.im.v1 as imv1
        card = {
            "config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "✅ 已回答"},
                       "template": "green"},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md",
                                        "content": f"主人已选择：**{opt}**"}},
            ],
        }
        req = (imv1.PatchMessageRequest.builder()
               .message_id(message_id)
               .request_body(imv1.PatchMessageRequestBody.builder()
                             .content(json.dumps(card, ensure_ascii=False))
                             .build())
               .build())
        _api_call(lambda c: c.im.v1.message.patch(req))
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 绑定码

def new_bind_code() -> dict:
    with _lock:
        code = f"{random.randint(0, 999999):06d}"
        _bind_code["code"] = code
        _bind_code["expires_at"] = time.time() + BIND_CODE_TTL_S
    return {"code": code, "expires_in_s": BIND_CODE_TTL_S}


def _bind_code_valid(code: str) -> bool:
    with _lock:
        return (bool(_bind_code["code"]) and _bind_code["code"] == code
                and _bind_code["expires_at"] > time.time())


def bind_master(open_id: str, name: str = "主人") -> None:
    with _lock:
        _config["bound_open_id"] = open_id
        _config["bound_name"] = name or "主人"
        _config["bound_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    save_config()
    audit("feishu.bind", {"open_id": open_id})


def unbind() -> None:
    with _lock:
        had = bool(_config.get("bound_open_id"))
        _config["bound_open_id"] = ""
        _config["bound_name"] = ""
        _config["bound_at"] = ""
    save_config()
    if had:
        audit("feishu.unbind", {})


# ---------------------------------------------------------------- 本机回环调用

def _api(method: str, path: str, body: dict | None = None, timeout: int = 10) -> Any:
    url = f"http://127.0.0.1:{STUDIO_PORT}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json",
                                          "Host": f"127.0.0.1:{STUDIO_PORT}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("detail", "")
        except Exception:  # noqa: BLE001
            pass
        raise FeishuError(e.code, f"{path} -> {e.code}: {detail}") from None
    except (urllib.error.URLError, OSError) as e:
        raise FeishuError(502, f"控制面不可达 {path}: {e}") from None


def _find_duty_pane(snap: dict) -> dict | None:
    cfg = config_snapshot()
    panes = snap.get("panes") or []
    for p in panes:
        if p.get("ws_label") == cfg.get("duty_ws") and p.get("label") == cfg.get("duty_label"):
            return p
    for p in panes:
        if p.get("role_type") == "captain":
            return p
    return None


HELP_TEXT = (
    "我能这样为你服务：\n"
    "· 直接发一句话＝派任务给值班席，做完在这里回结果；\n"
    "· 「状态」＝看各席位在忙什么；\n"
    "· 「帮助」＝本说明。\n"
    "席位也会主动用按钮向你提问，点按钮即可拍板。"
)


def _status_summary() -> str:
    snap = _api("GET", "/api/snapshot")
    lines = []
    for p in snap.get("panes") or []:
        st = p.get("agent_status") or "?"
        lines.append(f"· {p.get('ws_label')}/{p.get('label')}：{st}")
    return "各席位状态：\n" + "\n".join(lines[:12])


# ---------------------------------------------------------------- 入站工作线程

def _worker_loop() -> None:
    while _running:
        try:
            item = _inbound.get(timeout=1.0)
        except queue.Empty:
            continue
        try:
            _process_inbound(item)
        except Exception as e:  # noqa: BLE001
            audit("feishu.inbound_error", {"err": _clip(f"{type(e).__name__}: {e}", 120)})


def _strip_mention(text: str, mentions: list[dict]) -> str:
    for m in mentions:
        key = m.get("key") or ""
        if key:
            text = text.replace(key, " ")
    # 个别端会在正文里带原始 <at ...></at> 标签
    text = re.sub(r"</?at[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _process_inbound(item: dict) -> None:
    if item.get("msg_type") != "text":
        return
    try:
        text = json.loads(item.get("content") or "{}").get("text", "")
    except ValueError:
        return
    text = _strip_mention(text, item.get("mentions") or [])
    if not text:
        return
    open_id = item.get("open_id") or ""
    message_id = item.get("message_id") or ""
    chat_type = item.get("chat_type") or ""
    # 群聊未 @机器人 不理（平台只推 @bot 消息；防御性再查 mentions）
    if chat_type == "group" and not (item.get("mentions") or []):
        return
    bound_oid = (config_snapshot().get("bound_open_id") or "")

    if open_id != bound_oid:
        if _bind_code_valid(text):
            bind_master(open_id)
            _reply(message_id, "绑定成功 🎉 以后直接发话就行；「帮助」看用法。")
            return
        now = time.time()
        last = _unbound_warned.get(open_id, 0.0)
        if now - last >= UNBOUND_WARN_INTERVAL_S:
            _unbound_warned[open_id] = now
            audit("feishu.reject_unbound", {"open_id": open_id, "text": _clip(text)})
            _reply(message_id, "未绑定，请到网页『飞书』取绑定码，把码发给我完成绑定。")
        return

    # ---- 已绑定主人 ----
    if text in ("帮助", "help", "Help"):
        _reply(message_id, HELP_TEXT)
        return
    if text in ("状态", "status", "Status"):
        try:
            _reply(message_id, _status_summary())
        except FeishuError as e:
            _reply(message_id, f"查状态失败：{e.detail}")
        return

    _dispatch_task(text, message_id)


def _reply(message_id: str, text: str) -> None:
    """reply 回在原消息下；失败降级为主动推文本（都计限流）。"""
    if not message_id:
        send_text(text)
        return
    try:
        import lark_oapi.api.im.v1 as imv1
        _outbound_gate()
        req = (imv1.ReplyMessageRequest.builder()
               .message_id(message_id)
               .request_body(imv1.ReplyMessageRequestBody.builder()
                             .msg_type("text")
                             .content(json.dumps({"text": text}, ensure_ascii=False))
                             .build())
               .build())
        _api_call(lambda c: c.im.v1.message.reply(req))
    except Exception:  # noqa: BLE001
        try:
            send_text(text)
        except Exception:  # noqa: BLE001
            pass


def _dispatch_task(text: str, message_id: str) -> None:
    global _task
    with _lock:
        if _task is not None:
            elapsed = int(time.time() - (_task.get("started_at") or time.time()))
            _reply(message_id, f"上一个任务还在跑（已 {elapsed} 秒），稍后再发。")
            return
    snap = _api("GET", "/api/snapshot")
    pane = _find_duty_pane(snap)
    if not pane:
        _reply(message_id, "没有可接单的队长（值班席不在线）。")
        return
    pane_id = pane.get("pane_id") or ""
    seat_name = f"{pane.get('ws_label')}/{pane.get('label')}"
    payload = pane_payload_baseline(pane_id)
    cfg = config_snapshot()
    with _lock:
        _task = {
            "pane_id": pane_id, "seat_name": seat_name, "message_id": message_id,
            "started_at": time.time(), "baseline": payload,
            "timeout_s": TASK_TIMEOUT_S, "notify_blocked": bool(cfg.get("notify_blocked")),
            "question": text,
        }
    audit("feishu.inbound_task", {"seat": seat_name, "text": _clip(text)})
    _api("POST", f"/api/panes/{pane_id}/prompt",
         {"text": f"【飞书·{config_snapshot().get('bound_name') or '主人'}】{text}"}, timeout=30)
    _reply(message_id, f"已交给 {seat_name}，完成后在这里回复。")
    threading.Thread(target=_task_wait_result, name="feishu-task", daemon=True).start()


def pane_payload_baseline(pane_id: str) -> dict:
    """派单前的消息基线：assistant 消息条数＋最后一条文本。"""
    try:
        d = _api("GET", f"/api/panes/{pane_id}/read?clean=1")
        msgs = [m for m in (d.get("messages") or []) if m.get("role") == "assistant"]
        return {"count": len(msgs), "last": msgs[-1].get("text", "") if msgs else ""}
    except Exception:  # noqa: BLE001
        return {"count": 0, "last": ""}


def _task_new_assistant(payload: dict, baseline: dict) -> str:
    msgs = [m for m in (payload.get("messages") or []) if m.get("role") == "assistant"]
    if len(msgs) > int(baseline.get("count") or 0):
        return msgs[-1].get("text", "")
    last = (msgs[-1].get("text", "") if msgs else "")
    if msgs and baseline.get("last") and last != baseline.get("last"):
        return last
    return ""


def _task_wait_result() -> None:
    global _task
    task = _task or {}
    pane_id = task.get("pane_id") or ""
    deadline = time.time() + float(task.get("timeout_s") or TASK_TIMEOUT_S)
    result_text = ""
    final_status = "timeout"
    while time.time() < deadline:
        time.sleep(POLL_INTERVAL_S)
        try:
            d = _api("GET", f"/api/panes/{pane_id}/read?clean=1")
        except Exception:  # noqa: BLE001
            continue
        new_text = _task_new_assistant(d, task.get("baseline") or {})
        st = (d.get("agent_status") or "").lower()
        if new_text and st in ("idle", "done", "blocked"):
            result_text = new_text
            final_status = st
            break
    with _lock:
        _task = None
    if not result_text:
        _reply(task.get("message_id") or "", f"{task.get('seat_name')} 超时（{task.get('timeout_s')} 秒）还没回结果，可稍后在网页里看。")
        return
    if len(result_text) > REPLY_MAX_CHARS:
        result_text = result_text[:REPLY_MAX_CHARS] + "…\n（完整内容见网页）"
    _reply(task.get("message_id") or "", result_text)
    audit("feishu.inbound_done", {"seat": task.get("seat_name"), "status": final_status,
                                  "len": len(result_text)})
    # v0.12 任务流去重：飞书派来的任务席位进入 blocked 时，只在原消息下回一句文字，
    # 不再自己发卡片（卡片统一由提醒线程发）。
    if final_status == "blocked":
        try:
            _reply(task.get("message_id") or "",
                   f"{task.get('seat_name')} 进入等待确认，已另发提醒卡片。")
        except Exception:  # noqa: BLE001
            pass
