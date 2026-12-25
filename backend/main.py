"""tao v0.3 · FastAPI 入口（REST + WS /ws/live + 静态资源）。

硬红线自证：本服务只操作容器内沙箱 socket
HERDR_SOCKET_PATH=/tmp/herdr-sandbox-home/herdr.sock，绝不触碰宿主 herdr。

v0.3：norm_snapshot 完整透传 agent_session/scroll/terminal_title 等；seats.json
按 ws_label/pane_label 注册（role_type/engine/model/effort）；telemetry 合并；
多战队拓扑 API；工单板；事件缓存；TrueColor 前端配套。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth
from . import asks
from . import conversation_preview as cpv
from . import conversations as cv
from .engine_norm import norm_engine, normalize_seats  # UX20-2b1：engine 归一唯一入口
from . import feishu as fs
from . import git_store as gs
from . import herdr_client as hc
from . import llm_launcher as llm_launcher
from . import network_proxy as npx
from . import packs as pk
from . import qr as qrmod
from . import sandbox_docs as sd
from . import screen as scr
from . import seat_foreground as sf
from . import secrets as sec
from . import skills as sk
from . import sync as sy
from . import telemetry as tm
from . import transcript as tr
from . import ui_config as uic
from . import uploads
from . import vault_redact as vr
from . import webdav as wd
from . import workorders as wo, team_orders
from . import media as md  # tao-media-1224 影音中心（回退＝删本行、下方 md 接线块与 AUTH_WHITELIST 两项）
from .parser import parse

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
FRONTEND_DIR = APP_DIR / "frontend"
INSTALLERS_DIR = APP_DIR / "static" / "installers"
AUDIT_PATH = APP_DIR / "data" / "audit.jsonl"

KEY_WHITELIST = {
    "enter", "ctrl-c", "ctrl-d", "ctrl-l", "esc", "escape", "tab", "shift+tab",
    "up", "down", "left", "right", "backspace", "space", "y", "n",
    "1", "2", "3",
}
INPUT_KEYS = KEY_WHITELIST | {"ctrl+up", "ctrl+down", "pageup", "pagedown", "home", "end"}
SNAPSHOT_TTL = 0.6
TICK_INTERVAL = 0.45
SEATS_PATH = APP_DIR / "data" / "seats.json"
WORKSPACES_PATH = APP_DIR / "data" / "workspaces.json"

WS_TYPES = ("team", "solo", "resident", "shell")
WS_GROUPS = {"team": "core", "solo": "core", "resident": "utility", "shell": "utility"}
RESIDENT_DEFAULT_TABS = ["vnc", "wiki", "mechanics"]

CAPTAIN_MODELS = ["glm-5.4[1m]", "glm-5.3-flash[1m]", "glm-4.7"]
EFFORTS = ["low", "medium", "high", "max"]

# v0.5 席位注册表：key = "工作区label/席位label"；精准 3 空间 7 窗体全真引擎（零假人）
# v0.7：cwd 全部改指 /share/<组>（与 Syncthing 双向同步的用户数据区）
SEAT_DEFAULTS: dict[str, dict] = {
    "cap1/cap1": {
        "role_type": "captain", "engine": "tao", "model": "glm-5.4[1m]",
        "effort": "high", "permission_mode": "acceptEdits",
        "cwd": "/share/cap1", "hot": True,
    },
    "cap1/footman1": {
        "role_type": "footman", "engine": "tao", "model": "glm-5.3-flash[1m]",
        "effort": "max", "permission_mode": "acceptEdits",
        "cwd": "/share/cap1", "hot": True,
    },
    "cap1/footman2": {
        "role_type": "footman", "engine": "tao", "model": "glm-5.3-flash[1m]",
        "effort": "max", "permission_mode": "acceptEdits",
        "cwd": "/share/cap1", "hot": True,
    },
    "solo1/solo1": {
        "role_type": "solo", "engine": "tao", "model": "glm-5.4[1m]",
        "effort": "high", "permission_mode": "acceptEdits",
        "cwd": "/share/solo1", "hot": True,
    },
    "Resident/vnc": {
        "role_type": "resident", "engine": "tao", "model": "glm-5.3-flash[1m]",
        "effort": "high", "permission_mode": "acceptEdits",
        "cwd": "/share/resident", "hot": True,
    },
    "Resident/wiki": {
        "role_type": "resident", "engine": "tao", "model": "glm-5.3-flash[1m]",
        "effort": "high", "permission_mode": "acceptEdits",
        "cwd": "/share/resident", "hot": True,
    },
    "Resident/mechanics": {
        "role_type": "resident", "engine": "tao", "model": "glm-5.3-flash[1m]",
        "effort": "high", "permission_mode": "acceptEdits",
        "cwd": "/share/resident", "hot": True,
    },
}


# ---------------------------------------------------------------- 席位注册表

def load_seats() -> dict:
    try:
        # UX20-2b1：旧 seats.json 的 claude/standby 读时内存归一（tao/stopped），
        # 正常写回时落规范值；不在开机批量重写用户文件，其余字段原样保留。
        return normalize_seats(json.loads(SEATS_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return json.loads(json.dumps(SEAT_DEFAULTS))


def save_seats(seats: dict) -> None:
    SEATS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEATS_PATH.write_text(json.dumps(seats, ensure_ascii=False, indent=1), encoding="utf-8")


def load_ws_meta() -> dict:
    """空间模式持久化：ws_label -> {ws_type, group}（v0.4）。"""
    try:
        return json.loads(WORKSPACES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_ws_meta(meta: dict) -> None:
    WORKSPACES_PATH.parent.mkdir(parents=True, exist_ok=True)
    WORKSPACES_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def ws_meta_of(label: str, panes: list[dict] | None = None) -> dict:
    """取空间模式；无记录按成员角色回落推断：有 captain→team，全 resident→resident，
    全 shell→shell，否则 solo。"""
    meta = load_ws_meta().get(label)
    if isinstance(meta, dict) and meta.get("ws_type") in WS_TYPES:
        return {"ws_type": meta["ws_type"], "group": meta.get("group") or WS_GROUPS[meta["ws_type"]]}
    roles = [(p.get("role_type") or "").lower() for p in (panes or [])]
    if "captain" in roles:
        ws_type = "team"
    elif roles and all(r == "resident" for r in roles):
        ws_type = "resident"
    elif roles and all(r == "shell" for r in roles):
        ws_type = "shell"
    else:
        ws_type = "solo"
    return {"ws_type": ws_type, "group": WS_GROUPS[ws_type]}


_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def seat_cmd(seat: dict, display_name: str = "", session_id: str = "", seat_key: str = "") -> list[str]:
    """v0.5＋UX20-2b1：engine 值域 tao|stopped；旧 claude 输入兼容归一为 tao——
    规范值与旧值都走 scripts/tao_seat.sh（原生唯一拉起器）；stopped（休眠 0 内存）
    与 shell 都是空 bash 占位；假人（mock_agent.py）彻底退役。
    第 44 班（README 四十.15.3）：session_id 非空时经拉起器第三参数带 --resume 恢复旧会话；
    进命令之前再校验一次是完整 UUID（短号会弹选择页），不合格当没传。"""
    engine = norm_engine(seat.get("engine"), "stopped")
    if engine == "tao":
        model = seat.get("model") or "glm-5.3-flash[1m]"
        # v0.21 首页启动器：单一模型模式下换成启动器登记的模型（auto／未就绪原样）
        model = llm_launcher.effective_model(model)
        effort = seat.get("effort") or "high"
        # 拉起器脚本转发 model/effort：pane run 把 argv 拼一行敲进 shell，嵌套引号会被吞（实测坑）
        sid = (session_id or "").strip()
        cmd = ["bash", "/app/scripts/tao_seat.sh", model, effort]
        if _UUID_RE.match(sid):
            cmd.append(sid)
        # T-RUST-9（2026-12-14）：追加角色类型——tao 引擎按它＋座位绑定表解析
        # 座位 id（cap1:cap1 这类），自动装配职能＋人格两类技能；停泊占位不读。
        # DEV-TAO-3（2026-12-15）：角色/座位标签改走旗标 --role/--seat-label——
        # 原位置参数与第 3 位的会话号冲突：开机新拉没有会话号时整体左移一位，
        # T-RUST-9 的座位解析在开机路径从未生效（实测六席 --seat 全是目录名）。
        if (seat.get("role_type") or "").strip():
            cmd.append("--role")
            cmd.append(seat["role_type"].strip())
            label = (seat_key or "").rsplit("/", 1)[-1].strip()
            if label:
                cmd.append("--seat-label")
                cmd.append(label)
        return cmd
    return ["bash"]


def seat_engine_of(pane: dict, seats: dict) -> str:
    seat = match_seat(pane, seats)
    if seat:
        return (seat.get("engine") or "").lower()
    return "claude" if pane.get("agent") == "claude" else "other"


def match_seat(pane: dict, seats: dict | None = None) -> dict | None:
    seats = seats if seats is not None else load_seats()
    pid = pane.get("pane_id")
    key = f"{pane.get('ws_label')}/{pane.get('label')}"
    for k, s in seats.items():
        if s.get("pane_id") == pid:
            return {"key": k, **s}
    s = seats.get(key)
    if s:
        return {"key": key, **s}
    return None


# ---------------------------------------------------------------- utilities

_snap_cache: tuple[float, dict] | None = None
_herdr_version: str | None = None


def get_snapshot(force: bool = False) -> dict:
    global _snap_cache
    now = time.monotonic()
    if not force and _snap_cache and now - _snap_cache[0] < SNAPSHOT_TTL:
        return _snap_cache[1]
    snap = hc.snapshot()
    _snap_cache = (now, snap)
    return snap


def audit(action: str, pane_id: str = "", detail: Any = None) -> None:
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    rec: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "action": action,
        "pane_id": pane_id,
    }
    if detail is not None:
        rec["detail"] = detail
    with AUDIT_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# 会话路径与遥测缓存（避免 ticker 高频 glob）
_sess_path_cache: dict[str, tuple[Path | None, float]] = {}
_tel_cache: dict[str, tuple[str, int, float, dict]] = {}
_SESS_MISS_RETRY = 4.0
_TEL_TTL = 1.5


def _session_path_cached(sid: str) -> Path | None:
    hit = _sess_path_cache.get(sid)
    now = time.monotonic()
    if hit and (hit[0] is not None or now - hit[1] < _SESS_MISS_RETRY):
        return hit[0]
    path = tr.session_path_by_id(sid)
    _sess_path_cache[sid] = (path, now)
    return path


def _tao_turn_active(pane_id: str) -> bool:
    """DEV-TAO-4：tao 席位「正在生成」判据——引擎写 turn 心跳标记文件
    （/app/runtime/tao-state/tao-turn-<座位>.json，轮内存在、结束即删），
    按 pane 前台 tao-agent 进程 argv 的 --seat 定位；10 分钟内的文件才算
    （防进程被杀残留误报）。非 tao 席恒 False。"""
    for p in pane_fg_processes(pane_id):
        if (p.get("name") or "") == "tao-agent":
            seat = ""
            argv = p.get("argv") or []
            for i, a in enumerate(argv):
                if a == "--seat" and i + 1 < len(argv):
                    seat = str(argv[i + 1] or "")
                    break
            if not seat:
                return False
            tag = "".join(
                c if (c.isascii() and (c.isalnum() or c in "._-")) else "_" for c in seat
            )
            marker = Path("/app/runtime/tao-state") / f"tao-turn-{tag}.json"
            try:
                return time.time() - marker.stat().st_mtime < 600
            except OSError:
                return False
    return False


def _tao_marker_path(agent: dict) -> Path:
    """前台 tao-agent 进程这一席的本轮心跳标记文件路径（与 _tao_turn_active 读同一个文件：
    座位取 argv 的 --seat）。"""
    argv = agent.get("argv") or []
    seat = ""
    for i, a in enumerate(argv):
        if a == "--seat" and i + 1 < len(argv):
            seat = str(argv[i + 1] or "")
            break
    tag = "".join(c if (c.isascii() and (c.isalnum() or c in "._-")) else "_" for c in seat)
    return Path("/app/runtime/tao-state") / f"tao-turn-{tag}.json"


def _tao_seat_status(pane_id: str) -> str:
    """MATCH-3：自研席位的状态。herdr 不认 tao-agent，快照里 agent_status 恒 unknown；按前台进程＋
    本轮心跳补出——该格前台有 tao-agent：心跳在＝working、不在＝idle；前台没有 tao-agent 回空串
    （调用方保留 herdr 的值）。心跳沿用 _tao_turn_active；另认一道进程号：标记是哪个引擎进程写的
    要就是前台这个（引擎被杀后重拉留下的残留标记不算在忙）。"""
    agent = None
    for p in pane_fg_processes(pane_id):
        if (p.get("name") or "") == "tao-agent":
            agent = p
            break
    if agent is None:
        return ""
    if not _tao_turn_active(pane_id):
        return "idle"
    try:
        wrote = json.loads(_tao_marker_path(agent).read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return "idle"
    return "working" if str(wrote) == str(agent.get("pid")) else "idle"


_ask_tao_cache: dict[str, tuple[str, int, float, dict | None]] = {}   # 格 →（会话文件, 改动时间, 上回解析的时刻, 在等的那张卡或 None）
_ASK_TAO_MIN_GAP = 0.5


def _tao_session_path(pane_id: str, sid: str = "") -> Path | None:
    """ASK-1：自研席位当前会话文件——前台 tao-agent 的 argv 文件沿清场轮换链走到的那一份
    （与读接口、快照里的自研会话锚同一个来源，走 transcript 那层短缓存）。
    调用方已经拿到会话号的 sid 传进来，不再问走链一遍（快照每次都问，次数不变）。
    拿不到、文件还没建回 None。"""
    f = _tao_argv_session_file(pane_id)
    if not f:
        return None
    sid = sid or tr.tao_current_session_id(f, _tao_not_before(pane_id))
    if not sid:
        return None
    p = Path(f).parent / (sid + ".jsonl")
    return p if p.is_file() else None


def _tao_ask_is_live(pane_id: str, pq: dict | None) -> bool:
    """ASK-1：这张待答的提问卡是不是这一任 tao-agent 进程记下的——记录时间不早于进程启动时间。
    上一任进程被杀时留下的半截记录不算在等；这一格前台不是 tao-agent、记录没有时间也算不在等。"""
    if not pq or pane_fg_engine(pane_id) != "tao":
        return False
    try:
        ts = datetime.fromisoformat(str(pq.get("ts") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False
    nb = _tao_not_before(pane_id)
    return ts >= nb - 1.0 if nb is not None else True


def _tao_pending_question(pane_id: str, sid: str = "") -> dict | None:
    """ASK-1：自研席位此刻在等的那张提问卡（当前会话文件里最后一个还没拿到结果的 AskUserQuestion，
    且是这一任进程记下的——见 _tao_ask_is_live）；没有回 None。快照每次都问：按（会话文件、改动时间）
    短缓存，文件在变时最多每 _ASK_TAO_MIN_GAP 秒整份解析一回。sid＝调用方已拿到的自研会话号（可空）。"""
    path = _tao_session_path(pane_id, sid)
    if path is None:
        return None
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return None
    now = time.monotonic()
    hit = _ask_tao_cache.get(pane_id)
    if hit and hit[0] == str(path) and (
            (hit[1] == mtime and now - hit[2] < _TAO_ARGV_TTL) or now - hit[2] < _ASK_TAO_MIN_GAP):
        return hit[3]
    _pq = tr.parse_session(path)[2]
    pq = _pq if _tao_ask_is_live(pane_id, _pq) else None
    _ask_tao_cache[pane_id] = (str(path), mtime, now, pq)
    return pq


def pane_telemetry(pane: dict, seat: dict | None) -> dict:
    """席位级遥测：seats 配置(model/effort) ＋ JSONL 真实 usage ＋ 欢迎屏解析。"""
    seat = seat or {}
    # DEV-TAO-3：engine 按前台进程实判（tao-agent→tao、claude→claude），
    # 判不出保留 seats 配置值——注册表里的 engine 是「槽位」口径，页面上报的是
    # 「实际在跑什么」。只对注册席位做（省 rpc）；shell／无主格不变。
    engine = seat.get("engine") or ""
    if seat:
        engine = pane_fg_engine(pane.get("pane_id") or "") or engine
    out: dict = {
        "model": seat.get("model") or "",
        "effort": seat.get("effort") or "",
        "permission_mode": seat.get("permission_mode") or "",
        "role_type": seat.get("role_type") or "",
        "engine": engine,
    }
    # DEV-TAO-4：正在生成标记（tao 席位按引擎心跳文件；停下按钮据此亮起）
    if seat and engine == "tao":
        out["turn_active"] = _tao_turn_active(pane.get("pane_id") or "")
    # MATCH-3：herdr 没给出可用状态时（unknown／空），按前台进程＋本轮心跳补出自研席位的 idle／working
    # （该格前台不是 tao-agent 就不补，claude 席位不受影响）；herdr 给了别的值一律不动。
    if seat and (pane.get("agent_status") or "unknown") in ("unknown", ""):
        _st = _tao_seat_status(pane.get("pane_id") or "")
        if _st:
            out["agent_status"] = _st
    # ANCHOR-1（量尺会话锚班）：自研席位 herdr 恒不报会话号——快照给一个新键 self_session_id
    # （前台 tao-agent 的会话文件沿清场轮换链走到的当前会话号，与读接口 session_id 同源）。
    # 不覆盖 agent_session_value：它是「herdr 权威会话号」的信号，多处靠「空＝自研」分支。
    _anchor = ""
    if seat and engine == "tao" and not (pane.get("agent_session_value") or ""):
        _anchor_pane = pane.get("pane_id") or ""
        # ENG-3：走链按这一任 tao-agent 进程的启动时间滤掉旧后继（带会话号重拉后 argv 是旧对话的文件）
        _anchor = tr.tao_current_session_id(_tao_argv_session_file(_anchor_pane), _tao_not_before(_anchor_pane))
        if _anchor:
            out["self_session_id"] = _anchor
    # ASK-1：自研席位在等回答（当前会话文件里有这一任进程记下的、还没拿到结果的提问卡）→ blocked，
    # 比心跳补出的 idle／working 优先；页面出提问卡、清场与发话的闸、作答口都看它。
    if _anchor and _tao_pending_question(pane.get("pane_id") or "", _anchor) is not None:
        out["agent_status"] = "blocked"
    sid = pane.get("agent_session_value") or ""
    engine = out["engine"] or ("claude" if pane.get("agent") == "claude" else "")
    if sid and engine == "claude":
        now = time.monotonic()
        path = _session_path_cached(sid)
        if path is not None:
            try:
                mtime = int(path.stat().st_mtime)
            except OSError:
                mtime = 0
            cached = _tel_cache.get(pane.get("pane_id") or "")
            if cached and cached[0] == sid and cached[1] == mtime and now - cached[2] < _TEL_TTL:
                tel = cached[3]
            else:
                _, tel, _pending_q = tr.parse_session(path)   # 三元组（第 44 班 15.4 起带待答提问）
                _tel_cache[pane.get("pane_id") or ""] = (sid, mtime, now, tel)
            if tel:
                ctx_limit = tel.get("context_limit")
                ctx_pct = tel.get("context_pct")
                # [1m] seat 模型统一按 1M 上限口径（JSONL actual_model 不带 [1m] 后缀，
                # snapshot 与 read 两端都必须同一口径）
                if "[1m]" in (seat.get("model") or "") and tel.get("context_tokens") is not None:
                    ctx_limit = 1_000_000
                    ctx_pct = round(tel["context_tokens"] / 1_000_000 * 100, 1)
                out.update({
                    "actual_model": tel.get("actual_model"),
                    "context_tokens": tel.get("context_tokens"),
                    "context_limit": ctx_limit,
                    "context_pct": ctx_pct,
                    "total_output_tokens": tel.get("total_output_tokens"),
                    "cache_read_tokens": tel.get("cache_read_tokens"),
                    "turns": tel.get("turns"),
                })
                if not out["model"]:
                    out["model"] = tel.get("actual_model") or ""
        else:
            out["session_state"] = "fresh"
    if sid:
        out["session_short_id"] = sid[:8]
    return out


def norm_snapshot(snap: dict) -> dict:
    """规范化快照：透传 agent_session/scroll/terminal_title/tokens ＋ seats/telemetry 合并。"""
    seats = load_seats()
    ws_label = {w.get("workspace_id"): w.get("label") for w in snap.get("workspaces", [])}
    tab_label = {t.get("tab_id"): t.get("label") for t in snap.get("tabs", [])}
    tab_ws = {t.get("tab_id"): t.get("workspace_id") for t in snap.get("tabs", [])}
    panes = []
    for p in snap.get("panes", []):
        label = p.get("label") or tab_label.get(p.get("tab_id"))
        wsl = ws_label.get(p.get("workspace_id")) or ""
        asess = p.get("agent_session") if isinstance(p.get("agent_session"), dict) else None
        pane = {
            "pane_id": p.get("pane_id"),
            "tab_id": p.get("tab_id"),
            "workspace_id": p.get("workspace_id"),
            "ws_label": wsl,
            "label": label,
            "agent_status": p.get("agent_status", "unknown"),
            "agent": p.get("agent"),
            "agent_name": (asess or {}).get("agent") or p.get("agent") or "",
            "agent_session": asess,
            "agent_session_value": (asess or {}).get("value") or "",
            "scroll": p.get("scroll"),
            "terminal_title": p.get("terminal_title") or "",
            "tokens": p.get("tokens"),
            "title": p.get("title") or p.get("terminal_title_stripped") or "",
            "cwd": p.get("cwd") or p.get("foreground_cwd") or "",
            "revision": p.get("revision", 0),
            "focused": bool(p.get("focused")),
        }
        pane["seat_key"] = f"{wsl}/{label}"
        seat = match_seat(pane, seats)
        if seat:
            pane["seat_key"] = seat["key"]
        pane.update(pane_telemetry(pane, seat))
        panes.append(pane)
    keys_t = ("tab_id", "workspace_id", "label", "number", "pane_count", "agent_status", "focused")
    keys_w = (
        "workspace_id", "label", "number", "tab_count", "pane_count",
        "agent_status", "focused", "active_tab_id",
    )
    ws_out = []
    for w in snap.get("workspaces", []):
        row = {k: w.get(k) for k in keys_w}
        wl = w.get("label") or ""
        row.update(ws_meta_of(wl, [p for p in panes if p.get("ws_label") == wl]))
        ws_out.append(row)
    return {
        "version": snap.get("version"),
        "protocol": snap.get("protocol"),
        "workspaces": ws_out,
        "tabs": [{k: t.get(k) for k in keys_t} for t in snap.get("tabs", [])],
        "panes": panes,
    }


def sandbox_isolated() -> bool:
    return hc.socket_is_sandbox() and not Path("/root/.config/herdr").exists()


def herdr_version() -> str:
    global _herdr_version
    if _herdr_version is None:
        try:
            _herdr_version = hc.version()
        except hc.HerdrError:
            _herdr_version = "unknown"
    return _herdr_version


def pane_meta(pane_id: str) -> dict:
    snap = norm_snapshot(get_snapshot())
    for p in snap.get("panes", []):
        if p.get("pane_id") == pane_id:
            return p
    raise HTTPException(status_code=404, detail=f"pane 不存在: {pane_id}")


_tao_argv_cache: dict[str, tuple[str, float]] = {}
_TAO_ARGV_TTL = 2.0
_fg_proc_cache: dict[str, tuple[list, float]] = {}
_FG_PROC_TTL = 2.0


def pane_fg_processes(pane_id: str) -> list:
    """pane 前台进程列表（DEV-TAO-3：tao_argv 锚与实际引擎判定共用一次 rpc；
    短 TTL 缓存，herdr 异常回空表不抛）。"""
    now = time.monotonic()
    hit = _fg_proc_cache.get(pane_id)
    if hit and now - hit[1] < _FG_PROC_TTL:
        return hit[0]
    out: list = []
    try:
        info = hc.pane_process_info(pane_id)
        out = ((info or {}).get("process_info") or {}).get("foreground_processes") or []
    except Exception:  # noqa: BLE001 — 进程信息不可用就空表，调用方走各自原逻辑
        out = []
    _fg_proc_cache[pane_id] = (out, now)
    return out


def pane_fg_engine(pane_id: str) -> str:
    """按前台进程判实际引擎（DEV-TAO-3）：tao-agent→tao、claude→claude；
    判不出（shell／拉起中／进程信息拿不到）回空串，调用方保留 seats 配置值。"""
    for p in pane_fg_processes(pane_id):
        name = (p.get("name") or "").strip()
        if name == "tao-agent":
            return "tao"
        if name == "claude":
            return "claude"
    return ""


def _tao_argv_session_file(pane_id: str) -> str:
    """DEV-TAO-2：tao 席位前台 tao-agent 进程 argv 里的 --session-file（herdr 不认
    tao-agent，快照恒无会话号，网页气泡流靠它＋/clear 轮换链定位会话文件）。
    拿不到（非 tao／shell 前台／herdr 异常）回空串，调用方走原逻辑；短 TTL 缓存省 rpc。"""
    now = time.monotonic()
    hit = _tao_argv_cache.get(pane_id)
    if hit and now - hit[1] < _TAO_ARGV_TTL:
        return hit[0]
    out = ""
    for p in pane_fg_processes(pane_id):
        if (p.get("name") or "") == "tao-agent":
            argv = p.get("argv") or []
            for i, a in enumerate(argv):
                if a == "--session-file" and i + 1 < len(argv):
                    out = str(argv[i + 1] or "")
                    break
            break
    _tao_argv_cache[pane_id] = (out, now)
    return out


def _tao_argv_pid(pane_id: str) -> int | None:
    """这一格前台 tao-agent 进程的 pid（ENG-3：走链按这一任进程的启动时间滤旧后继要用）。
    与 _tao_argv_session_file 共用同一份前台进程表缓存，不多发 rpc；拿不到回 None。"""
    for p in pane_fg_processes(pane_id):
        if (p.get("name") or "") == "tao-agent":
            pid = p.get("pid")
            return pid if isinstance(pid, int) and pid > 0 else None
    return None


def _proc_start_epoch(pid: int | None) -> float | None:
    """进程启动的纪元秒（ENG-3）：/proc/<pid>/stat 右括号后第 20 个字段是启动以来的时钟滴答
    （stat 第 22 字段），加 /proc/stat 的 btime、除 CLK_TCK。读不到（进程没了／不在同一个
    命名空间／不是容器内）回 None——调用方照旧走链，行为不比不带这一步差。"""
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            line = fh.read()
        with open("/proc/stat", encoding="utf-8", errors="replace") as fh:
            btime = next(int(l.split()[1]) for l in fh if l.startswith("btime"))
        rest = line[line.rfind(")") + 1:].split()
        start_ticks = int(rest[19])
        hz = os.sysconf("SC_CLK_TCK") or 100
    except (OSError, ValueError, IndexError, StopIteration):
        return None
    if btime <= 0 or start_ticks < 0 or hz <= 0:
        return None
    return btime + start_ticks / hz


def _tao_not_before(pane_id: str) -> float | None:
    """这一格这一任 tao-agent 进程的启动时间（纪元秒）；拿不到回 None（走链不滤，照旧）。"""
    return _proc_start_epoch(_tao_argv_pid(pane_id))


def pane_payload(pane_id: str, lines: int = 150, source: str = "recent") -> dict:
    meta = pane_meta(pane_id)
    raw = hc.read_pane(pane_id, lines=min(max(lines, 1), 1000), fmt="ansi", source=source)
    raw_ansi, plain, pty_messages = parse(raw)
    revision = meta.get("revision", 0)
    payload: dict[str, Any] = {
        "type": "pane",
        "pane_id": pane_id,
        "label": meta.get("label"),
        "ws_label": meta.get("ws_label"),
        "raw_ansi": raw_ansi,
        "plain_text": plain,
        "messages": pty_messages,
        "source": "pty",
        "revision": revision,
        "agent_status": meta.get("agent_status"),
        "telemetry": {k: meta.get(k) for k in (
            "model", "effort", "permission_mode", "role_type", "engine",
            "actual_model", "context_tokens", "context_limit", "context_pct",
            "total_output_tokens", "cache_read_tokens", "turns", "turn_active",
            "session_short_id", "session_state") if meta.get(k) is not None},
    }
    try:
        t = tr.build({
            "agent_session": meta.get("agent_session_value"),
            "engine": meta.get("engine") or ("claude" if meta.get("agent") == "claude" else ""),
            "cwd": meta.get("cwd"),
            "tao_session_file": _tao_argv_session_file(pane_id),  # DEV-TAO-2：tao 席位会话锚
            "tao_not_before": _tao_not_before(pane_id),  # ENG-3：走链按这一任进程的启动时间滤旧后继
        })
    except Exception as e:  # noqa: BLE001
        print(f"[transcript] 解析失败 pane={pane_id}: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
        t = None
    if t:
        payload["messages"] = t["messages"]
        payload["source"] = t["source"]
        payload["session_file"] = t["session_file"]
        payload["session_id"] = t.get("session_id")
        payload["session_short_id"] = t.get("session_short_id")
        payload["session_state"] = t.get("session_state")
        if t.get("telemetry"):
            payload["telemetry"].update(t["telemetry"])
        # 第 44 班（README 四十.15.4／15.5）：待答的原生提问与待答的 feishu 提问
        # （有才带键，没有就不带；拿不到不拦格数据）
        if t.get("pending_question"):
            payload["pending_question"] = t["pending_question"]
        # ASK-1：自研席位在等回答 → blocked（与快照 pane_telemetry 同一个判据；不是这一任进程
        # 记下的半截记录不算）。这一份待答卡是当场解析的：卡已经答掉了就别沿用快照里最多晚
        # 半秒的 blocked——否则页面会出一下「等您处理」的提醒卡（在等回答却没有提问卡）。
        if (meta.get("engine") or "") == "tao":
            if t.get("pending_question") and _tao_ask_is_live(pane_id, t["pending_question"]):
                payload["agent_status"] = "blocked"
            elif payload.get("agent_status") == "blocked":
                payload["agent_status"] = _tao_seat_status(pane_id) or "idle"
        try:
            asks = fs.pending_asks_for(pane_id)
            if asks:
                payload["pending_asks"] = asks
        except Exception as e:  # noqa: BLE001
            print(f"[asks] pending_asks 失败 pane={pane_id}: {type(e).__name__}: {e}",
                  file=sys.stderr, flush=True)
        # [1m] seat 模型最终按 1M 口径定稿（JSONL update 会带 200k 默认值，
        # 必须在其后重算，保证 read 与 snapshot 的 context_limit/context_pct 完全一致）
        seat_model = (meta.get("model") or "")
        tel2 = payload["telemetry"]
        if "[1m]" in seat_model and tel2.get("context_tokens") is not None:
            tel2["context_limit"] = 1_000_000
            tel2["context_pct"] = round(tel2["context_tokens"] / 1_000_000 * 100, 1)
    tmeta = tm.parse_terminal_meta(plain[:3000])
    if tmeta:
        payload["terminal_meta"] = tmeta
    return payload


# ---------------------------------------------------------------- WebSocket

class LiveHub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.watch: dict[WebSocket, str | None] = {}

    def drop(self, ws: WebSocket) -> None:
        self.clients.discard(ws)
        self.watch.pop(ws, None)

    async def broadcast(self, payload: dict) -> None:
        for ws in list(self.clients):
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                self.drop(ws)


hub = LiveHub()
_last_snap_hash: str | None = None
_last_pane_hash: dict[str, str] = {}
_last_status: dict[str, str] = {}
_pane_events: dict[str, deque] = {}
EVENTS_CAP = 50


def push_event(pane_id: str, event: dict) -> None:
    q = _pane_events.setdefault(pane_id, deque(maxlen=EVENTS_CAP))
    q.append(event)


def _digest(*parts: Any) -> str:
    return hashlib.md5("|".join(str(p) for p in parts).encode()).hexdigest()


async def ticker() -> None:
    global _last_snap_hash
    while True:
        try:
            snap = await asyncio.to_thread(get_snapshot, True)
            data = norm_snapshot(snap)
            h = hashlib.md5(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
            if h != _last_snap_hash:
                _last_snap_hash = h
                await hub.broadcast({"type": "snapshot", "snapshot": data})
            now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            for p in data.get("panes", []):
                pid = p.get("pane_id") or ""
                st = p.get("agent_status") or "unknown"
                if _last_status.get(pid) != st:
                    ev = {"ts": now, "type": "status", "pane_id": pid,
                          "label": p.get("label"), "from": _last_status.get(pid), "to": st}
                    push_event(pid, ev)
                    if st in ("blocked", "done"):
                        push_event(pid, {**ev, "type": "notify", "level": "warn" if st == "blocked" else "ok"})
                    _last_status[pid] = st
            watched = {pid for pid in hub.watch.values() if pid}
            for pid in watched:
                try:
                    payload = await asyncio.to_thread(pane_payload, pid)
                except Exception:  # noqa: BLE001
                    continue
                ph = _digest(
                    payload["raw_ansi"], payload["revision"],
                    _digest(json.dumps(payload["messages"], ensure_ascii=False, default=str)),
                    _digest(json.dumps(payload.get("telemetry", {}), ensure_ascii=False, default=str)),
                )
                if _last_pane_hash.get(pid) != ph:
                    _last_pane_hash[pid] = ph
                    push_event(pid, {"ts": now, "type": "output", "pane_id": pid,
                                     "digest": ph, "source": payload.get("source"),
                                     "session_state": payload.get("session_state")})
                for cw, wpid in list(hub.watch.items()):
                    if wpid != pid:
                        continue
                    try:
                        await cw.send_json(payload)
                    except Exception:  # noqa: BLE001
                        hub.drop(cw)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"[ws-ticker] 轮询异常: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        await asyncio.sleep(TICK_INTERVAL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(ticker())
    # v0.13：启动不再从环境变量读飞书凭据——密文文件存在则飞书置「待解锁」（locked），
    # 主人在网页输入 passphrase 热加载；无密文则 unconfigured，通道停用，服务照常。
    try:
        if sec.sops_ready():
            print("[secrets] 凭据保险箱已配置，飞书待解锁（secrets_state=locked）",
                  file=sys.stderr, flush=True)
        else:
            print("[secrets] 凭据保险箱未配置（secrets_state=unconfigured）",
                  file=sys.stderr, flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[secrets] 状态检查失败（服务照常）: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
    # v0.13：/share 内置 git——幂等补齐仓库与 commit.sh，启动 30 分钟定时快照线程
    git_stop = threading.Event()
    # v0.25.0 第 43 班（README 四十.12.2）：会话归属记录线程——每 5 秒记各席位当前会话号
    conv_stop = threading.Event()
    cv.start_thread(conv_stop)
    # v0.25.0 第 45 班（README 四十.16.3 规则 3）：启动时顺手清一次过期暂存上传
    try:
        uploads.sweep_stale()
    except Exception as e:  # noqa: BLE001
        print(f"[uploads] 暂存清理失败（服务照常）: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
    # v0.15.1：提交前替换闸（把 wiki 里的密钥换成代码）——快照与网页提交共用
    gs.set_pre_commit_hook(_redact_before_commit)
    try:
        if gs.ensure_repo():
            gs.ensure_commit_sh()
            gs.start_snapshot_thread(git_stop)
            print("[git] /share 内置版本库就绪", file=sys.stderr, flush=True)
        else:
            print("[git] /share git 仓库不可用，历史版本功能降级", file=sys.stderr, flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[git] 初始化失败（服务照常）: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    # 网络与代理（J 2026-12-24 批首班）：探测与模型调用共用 route_for 策略；订阅定时更新线程
    try:
        llm_launcher.set_route_hook(npx.route_for)
        npx.start_scheduler()
    except Exception as e:  # noqa: BLE001 — 网络功能故障不挡服务
        print(f"[network] 初始化失败（功能降级为直连）: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
    yield
    task.cancel()
    git_stop.set()
    conv_stop.set()
    try:
        npx.stop()                 # 网络与代理：收掉自管的 mihomo 子进程
    except Exception:  # noqa: BLE001
        pass
    try:
        npx.stop_scheduler()
    except Exception:  # noqa: BLE001
        pass
    try:
        fs.stop()
    except Exception:  # noqa: BLE001
        pass


# 版本号读仓库根 VERSION（README 四十二.5：版本单一真源，RENAME-2a 收一处）
APP_VERSION = (APP_DIR / "VERSION").read_text(encoding="utf-8").strip()
# 产品指纹读仓库根 product.json 的 slug（RENAME-3c：/api/health 带产品标识，启动器探针认自己人；
# 读不到与 VERSION 同一口径——启动时报错，不给缺省值）
PRODUCT_SLUG = json.loads((APP_DIR / "product.json").read_text(encoding="utf-8"))["slug"]
app = FastAPI(title="Tao 工作台", version=APP_VERSION, lifespan=lifespan)


# ---------------------------------------------------------------- v0.6 口令门禁

AUTH_WHITELIST = {"/taskhub.js", "/", "/index.html", "/app.js", "/screen.js", "/styles.css", "/ansi.js", "/terminal", "/login", "/screen", "/media.js", "/media.css"}   # 第 48a 班加 /terminal；第 51 班加 /screen（看屏幕独立新窗，README 四十.35.1②）；tao-media-1224 加 /media.js /media.css（影音中心静态码，同 app.js 口径，数据接口仍走门禁）

# v0.11 本机内部调用旁路：容器内席位进程与宿主本机回环进程视为「已持钥匙」
# （等同已能在本机执行命令）；局域网／mesh／公网来源仍必须口令登录。
_LOOPBACK_IPS = {"127.0.0.1", "::1"}
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _loopback_host_of(header_value: str) -> str:
    """Host 头取主机名部分（去端口；IPv6 字面量去方括号），小写。"""
    host = (header_value or "").strip()
    if host.startswith("["):  # [::1]:8410
        host = host[1:].split("]", 1)[0]
    else:
        host = host.rsplit(":", 1)[0] if ":" in host else host
    return host.strip("[]").lower()


def is_local_internal(request: Request) -> bool:
    """三条件全过才放行：①来源 IP 回环；②Host 主机名为回环字面量（防 DNS 重绑定）；
    ③无 Origin 且无 Sec-Fetch-Site 头（v0.12 收紧：浏览器任何页面发的请求都带该头，
    一律回到「要 Cookie」；命令行工具 curl／python 不发该头，席位调用不受影响）。"""
    client_ip = request.client.host if request.client else ""
    if client_ip not in _LOOPBACK_IPS:
        return False
    if _loopback_host_of(request.headers.get("host") or "") not in _LOOPBACK_HOSTS:
        return False
    if request.headers.get("origin"):
        return False
    if request.headers.get("sec-fetch-site"):
        return False
    return True


@app.middleware("http")
async def auth_gate(request: Request, call_next):
    """STUDIO_AUTH_REQUIRED != "0" 时：白名单外一律要有效会话 Cookie，否则 401。
    /dav/ 前缀放行到 WebDAV 路由（由路由自校验一次性挂载令牌，无效一律 403）。
    v0.11：本机内部调用（is_local_internal 三条件）免 Cookie 放行。"""
    if auth.auth_required():
        p = request.url.path
        ok = p in AUTH_WHITELIST or p.startswith("/api/auth/") or p.startswith("/dav/")
        if not ok and not is_local_internal(request):
            if not auth.check_token(request.cookies.get(auth.COOKIE_NAME)):
                return JSONResponse(status_code=401, content={"detail": "unauthorized"})
    return await call_next(request)


class LoginBody(BaseModel):
    password: str


@app.post("/api/auth/login")
def api_auth_login(body: LoginBody, request: Request):
    ip = request.client.host if request.client else "?"
    if auth.locked(ip):
        rem = auth.lock_remaining(ip)
        audit("auth.login_fail", detail={"ip": ip, "locked": True})
        raise HTTPException(status_code=429, detail=f"失败次数过多，请 {rem} 秒后再试")
    if not auth.check_password(body.password):
        n = auth.note_fail(ip)
        audit("auth.login_fail", detail={"ip": ip, "count": n})
        raise HTTPException(status_code=401, detail="口令不对")
    auth.note_ok(ip)
    audit("auth.login_ok", detail={"ip": ip})
    resp = JSONResponse({"ok": True})
    resp.headers["Set-Cookie"] = auth.cookie_header(auth.issue_token())
    return resp


@app.post("/api/auth/logout")
def api_auth_logout():
    resp = JSONResponse({"ok": True})
    resp.headers["Set-Cookie"] = auth.clear_cookie_header()
    return resp


@app.get("/api/auth/me")
def api_auth_me(request: Request):
    logged = auth.check_token(request.cookies.get(auth.COOKIE_NAME))
    return {"auth_required": auth.auth_required(), "logged_in": logged}


@app.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    # 门禁：accept 前解析 Cookie；无效则 accept 后立即以 4401 关闭
    # （Starlette 在 accept 前 close 只会回 403 拒绝握手，前端拿不到 4401 码，故先 accept）
    if auth.auth_required() and not auth.check_token(ws.cookies.get(auth.COOKIE_NAME)):
        await ws.accept()
        await ws.close(code=4401)
        return
    await ws.accept()
    hub.clients.add(ws)
    hub.watch[ws] = None
    try:
        await ws.send_json({"type": "snapshot", "snapshot": norm_snapshot(get_snapshot())})
    except Exception as e:  # noqa: BLE001
        print(f"[ws-live] 初始 snapshot 下发失败: {e}", file=sys.stderr, flush=True)
    try:
        while True:
            msg = await ws.receive_json()
            if isinstance(msg, dict) and msg.get("type") == "watch":
                pid = msg.get("pane_id") or None
                hub.watch[ws] = pid
                if pid:
                    try:
                        await ws.send_json(await asyncio.to_thread(pane_payload, pid))
                    except HTTPException as e:
                        await ws.send_json({"type": "error", "detail": e.detail})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        hub.drop(ws)


# ---------------------------------------------------------------- 看屏（v0.17，README 二十九 3 小节）

# 看屏接口错误码映射表：显式写全、不含 401（401 只留给登录门禁）、不含 500
_SCREEN_ERR_CODE = {
    "bad_params": 400,        # cid/action 缺参或非法
    "held_by_other": 409,     # 操作权已被别路持有
    "not_holder": 409,        # 本路不是持有者，无权释放
}


class ScreenControlBody(BaseModel):
    cid: str = ""
    action: str = ""


@app.get("/api/screen/status")
def api_screen_status(request: Request, cid: str = ""):
    reg = scr.registry()
    data = {
        "desktop_running": scr.desktop_running(),
        "display": scr.display(),
        "vnc_port": scr.vnc_port(),
        "geometry": scr.geometry(),
        "viewers": reg.viewers,
        "dropped_frames": reg.dropped,
    }
    if cid:
        holder = reg.holder
        data["controller_self"] = (holder == cid)
        # K3：别人持有操作权时，本路要能常态显示「他人操作中」
        data["held_by_other"] = bool(holder) and holder != cid
    return data


@app.post("/api/screen/control")
def api_screen_control(body: ScreenControlBody, request: Request):
    reg = scr.registry()
    cid = (body.cid or "").strip()
    action = (body.action or "").strip()
    if not cid or action not in ("acquire", "release"):
        raise HTTPException(status_code=_SCREEN_ERR_CODE["bad_params"],
                            detail="bad_params")
    if action == "acquire":
        if reg.acquire(cid):
            return {"ok": True, "controller_self": True}
        raise HTTPException(status_code=_SCREEN_ERR_CODE["held_by_other"],
                            detail="held_by_other")
    # release
    if reg.release(cid):
        return {"ok": True, "controller_self": False}
    raise HTTPException(status_code=_SCREEN_ERR_CODE["not_holder"],
                        detail="not_holder")


@app.websocket("/ws/screen")
async def ws_screen(ws: WebSocket):
    """VNC 桥：每路观看各开一条到 127.0.0.1:$STUDIO_VNC_PORT 的 TCP，双向转发二进制帧。
    只读在后端强制：未持有操作权的 cid，浏览器→VNC 方向按 RFB 消息类型过滤
    （scr.readonly_filter）——握手与刷帧请求放行，操作类消息丢弃并计数。"""
    cid = (ws.query_params.get("cid") or "").strip()
    # 门禁同 /ws/live：accept 后以 4401 关（accept 前关前端拿不到 4401）
    if auth.auth_required() and not auth.check_token(ws.cookies.get(auth.COOKIE_NAME)):
        await ws.accept()
        await ws.close(code=4401)
        return
    await ws.accept()
    if not cid:
        await ws.send_json({"type": "error", "detail": "bad_params"})
        await ws.close(code=4400)
        return
    if not scr.desktop_running():
        await ws.send_json({"type": "error", "detail": "desktop_not_running"})
        await ws.close(code=4410)
        return
    try:
        reader, writer = await asyncio.open_connection(scr.VNC_HOST, scr.vnc_port())
    except Exception as e:  # noqa: BLE001
        print(f"[ws-screen] VNC 连接失败: {e}", file=sys.stderr, flush=True)
        await ws.close(code=4411)
        return

    reg = scr.registry()
    reg.join(cid)

    async def vnc_to_ws():
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            await ws.send_bytes(chunk)

    # 只读语义（后端强制，按 RFB 消息类型过滤——K1）：
    # 不能按「帧首字节」判型：只读连接把「刷帧请求＋右键按下＋抬起」塞进同一帧
    # 时首字节是 3（刷帧请求），整帧放行 → 只读被绕过（队长 20:50 原始协议实测）。
    # 规则（scr.readonly_filter）：握手 14 字节原样放行；握手之后只放行
    # SetPixelFormat=0／SetEncodings=2／FBUpdateRequest=3／
    # EnableContinuousUpdates=150（noVNC 真发的就是它，丢了画面停）／Fence=248；
    # KeyEvent=4／PointerEvent=5／ClientCutText=6／SetDesktopSize=250／
    # ExtendedDesktopSize=251／未知类型一律丢弃并计数。
    # 持有操作权的一路照常转发，但改桌面尺寸的请求（250／251）同样不放行
    # （分辨率由服务端定死，README 二十九 3 小节）。

    async def ws_to_vnc():
        handshake_done = 0
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if not data:
                continue
            if reg.holder == cid:
                resize, handshake_done = scr.contains_resize_request(data, handshake_done)
                if resize:
                    reg.drop_frame()        # 改桌面尺寸：持有者也不放行
                    continue
                writer.write(data)
                await writer.drain()
            else:
                out, handshake_done, dropped = scr.readonly_filter(data, handshake_done)
                if dropped:
                    reg.drop_frame()        # 只读观看者的操作类消息：丢弃并计数
                if out:
                    writer.write(out)
                    await writer.drain()

    t1 = asyncio.create_task(vnc_to_ws())
    t2 = asyncio.create_task(ws_to_vnc())
    try:
        await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (t1, t2):
            t.cancel()
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass
        reg.leave(cid)                # 任一方向断开：收尾并自动释放操作权
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- REST · 基础

class PromptBody(BaseModel):
    text: str
    clear_first: bool = False
    # 第 45 班（README 四十.16.3）：随话带的待发附件上传号列表（可空）
    attachments: list[str] | None = None


class KeyBody(BaseModel):
    key: str


class AskAnswerBody(BaseModel):
    """第 44 班（README 四十.15.4）：原生提问作答请求体。"""
    tool_use_id: str
    answers: list[dict]


class InputBody(BaseModel):
    text: str | None = None
    keys: list[str] | None = None


class ScrollBody(BaseModel):
    direction: str = "up"
    lines: int = 10


class ConfigBody(BaseModel):
    model: str | None = None
    effort: str | None = None


class RenameBody(BaseModel):
    label: str | None = None
    tab_label: str | None = None


class WorkspaceBody(BaseModel):
    label: str
    ws_type: str = "team"  # team | solo | resident | shell
    cwd: str = ""
    engine: str = "tao"  # v0.5+UX20-2b1：tao | stopped（默认立即真引擎；旧 claude/standby 输入兼容归一）
    captain_engine: str = ""  # 空串=继承 engine
    captain_model: str = "glm-5.4[1m]"
    captain_effort: str = "high"
    footman_engine: str = ""  # 空串=继承 engine
    footman_model: str = "glm-5.3-flash[1m]"
    footman_effort: str = "max"
    footman_count: int = 1  # 0..4（team 用）
    initial_tabs: list[str] = []  # solo/resident/shell 用：初始平级席名列表


class FootmanBody(BaseModel):
    engine: str = "tao"  # v0.5+UX20-2b1：扩编默认直接真引擎；可传 stopped 休眠占位（旧 claude 兼容归一 tao）
    model: str = "glm-5.3-flash[1m]"
    effort: str = "max"


class SeatBody(BaseModel):
    label: str
    engine: str = "tao"  # UX20-2b1：旧 claude 输入兼容归一 tao
    model: str = "glm-5.3-flash[1m]"
    effort: str = "max"


class TabBody(BaseModel):
    workspace_id: str
    label: str
    cwd: str = ""


class _WorkorderRequest(BaseModel, extra="forbid", strict=True, str_strip_whitespace=True):
    # Reject client-supplied identities, storage paths and unrecognised CLI switches.
    pass


class WorkorderBody(_WorkorderRequest):
    dispatch: bool
    mode: Literal["assign", "direct"] = "assign"
    to_pane_id: str = ""
    title: str = ""
    body: str = ""
    goal: str
    tradeoff: str
    issue: str = ""
    method: str = ""
    page: str = ""
    query: str = ""
    gap: str = ""
    reason: str = ""
    complexity: Literal["simple", "complex"] | None = None
    reviewer: str = ""


class WorkorderPatch(_WorkorderRequest):
    id: str
    round: int
    action: Literal["submit", "block", "approve", "return", "stop", "optimize"] | None = None
    status: Literal["accepted", "rejected"] | None = None  # old native orders only
    note: str
    evidence: str = ""
    deviation: str = ""
    suggestion: str = ""
    page: str = ""
    query: str = ""
    gap: str = ""
    tradeoff: str = ""
    issue: str = ""
    method: str = ""
    change: str = ""
    judgment: str = ""
    action_review: str = ""
    kind: Literal["add", "correct", "supplement", "simplify", "retire", "reuse", "unverified"] | None = None


def _llmwiki_status() -> dict:
    """v0.10：容器自建独立知识库 /share/llmwiki 状态（宿主 /root/share/llmwiki 已物理切断）。"""
    path = "/share/llmwiki"
    ready = (
        os.path.isdir(os.path.join(path, "notes"))
        and os.path.isdir(os.path.join(path, "raw"))
        and os.path.isdir(os.path.join(path, "_meta"))
        and os.access(path, os.W_OK)
        and os.access(os.path.join(path, "_meta", "query.sh"), os.X_OK)
    )
    try:
        notes_count = len([n for n in os.listdir(os.path.join(path, "notes")) if n.endswith(".md")])
        raw_count = len([n for n in os.listdir(os.path.join(path, "raw")) if n.endswith(".md")])
    except OSError:
        notes_count = 0
        raw_count = 0
    archive_count = 0
    try:
        # v0.22 档案库：登记表（sources/_档案登记表.md）数据行数（跳表头与分隔行）
        with open(os.path.join(path, "sources", "_档案登记表.md"),
                  "r", encoding="utf-8") as f:
            for ln in f:
                s = ln.strip()
                if not s.startswith("|") or set(s) <= set("|-: "):
                    continue
                parts = s.split("|")
                if len(parts) > 1 and "编号" in parts[1]:
                    continue
                archive_count += 1
    except OSError:
        archive_count = 0
    return {
        "llmwiki_mode": "standalone",
        "llmwiki_isolated": not os.path.exists("/root/share/llmwiki"),
        "llmwiki_path": path,
        "llmwiki_ready": ready,
        "llmwiki_notes_count": notes_count,
        "llmwiki_raw_count": raw_count,
        "archive_count": archive_count,
    }


def tao_engine_ready() -> bool:
    """v0.21 新口径＋UX20-2b1 改名：引擎可执行 且 模型凭据就绪（启动器亮灯或容器环境注入，
    README 三十四.5 第 4 条）；引擎本体按 tao-agent 认。"""
    if not os.access("/usr/local/bin/tao-agent", os.X_OK):
        return False
    return bool(llm_launcher.status().get("ready"))


@app.get("/api/health")
def health():
    try:
        data = norm_snapshot(get_snapshot())
        pane_count = len(data["panes"])
        ws_count = len(data["workspaces"])
    except hc.HerdrError:
        pane_count = 0
        ws_count = 0
    packs = pk.list_packs()
    skills = sk.scan_skills()
    llm_status = llm_launcher.status()
    return {
        "ok": True,
        "app_version": "0.29.3",
        "product": PRODUCT_SLUG,
        "mount_enabled": True,
        "herdr_version": herdr_version(),
        "auth_required": auth.auth_required(),
        "feishu_enabled": fs.enabled(),
        "secrets_state": sec.state(),
        "git_repo": gs.repo_available(),
        "sync_enabled": sy.apikey_available(),
        "sandbox_isolated": sandbox_isolated(),
        "socket_path": hc.socket_path(),
        "workspace_count": ws_count,
        "pane_count": pane_count,
        "workorders": len(wo.list_orders()) + len(team_orders.board()),
        "packs_count": len([p for p in packs if not p.get("error")]),
        "skills_total": len(skills),
        "skills_enabled": sum(1 for s in skills if s["enabled"]),
        "agents_count": len(sk.agents_list()),
        "tao_engine_ready": tao_engine_ready(),
        "llm_ready": bool(llm_status.get("ready")),
        "llm_state": llm_status.get("state", ""),
        "llm_source": llm_status.get("source", ""),
        **_llmwiki_status(),
    }


@app.get("/api/snapshot")
def api_snapshot():
    return norm_snapshot(get_snapshot())


@app.get("/api/quota")
def api_quota(refresh: int = 0):
    out = tm.get_quota(force=bool(refresh))
    return out


@app.get("/api/panes/{pane_id}/directory")
def api_pane_directory(pane_id: str, path: str = ""):
    from .seat_directory import listing
    return listing(pane_meta(pane_id), path)


@app.get("/api/panes/{pane_id}/read")
def api_pane_read(  # noqa: A002
    pane_id: str, lines: int = 150, format: str = "ansi",
    source: str = "recent", clean: int = 0,
):
    if source not in ("visible", "recent"):
        raise HTTPException(status_code=400, detail="source 仅支持 visible|recent")
    pane_meta(pane_id)
    payload = pane_payload(pane_id, lines=lines, source=source)
    payload.pop("type", None)
    # 遥测平铺到顶层（保留 telemetry 嵌套供前端），snapshot 与 read 可直接同字段比对
    for k, v in (payload.get("telemetry") or {}).items():
        if v is not None:
            payload.setdefault(k, v)
    # v0.5.1：clean=1 仅返回 user/assistant 纯人话（班组格卡轻载拉取），默认返回不变
    if clean:
        payload["messages"] = [
            m for m in (payload.get("messages") or [])
            if m.get("role") in ("user", "assistant")
        ]
    # v0.5.1：live_activity 仅在 agent_status == "working" 时非空（顶层与 telemetry 一致）
    working = payload.get("agent_status") == "working"
    la = (payload.get("telemetry") or {}).get("live_activity") or ""
    payload["live_activity"] = la if working else ""
    if isinstance(payload.get("telemetry"), dict):
        payload["telemetry"]["live_activity"] = payload["live_activity"]
    return payload


@app.get("/api/panes/{pane_id}/events")
def api_pane_events(pane_id: str):
    pane_meta(pane_id)
    return {"pane_id": pane_id, "events": list(_pane_events.get(pane_id, []))}


@app.get("/api/panes/{pane_id}/sessions")
def api_pane_sessions(pane_id: str):
    meta = pane_meta(pane_id)
    return {"pane_id": pane_id, "cwd": meta.get("cwd"),
            "current_session": _session_value(meta),   # ANCHOR-1：自研席位回自研会话锚
            "sessions": tr.list_sessions(meta.get("cwd") or "")}


@app.get("/api/panes/{pane_id}/sessions/{sid}")
def api_pane_session(pane_id: str, sid: str):
    meta = pane_meta(pane_id)
    data = tr.read_session_by_id(meta.get("cwd") or "", sid)
    if data is None:
        raise HTTPException(status_code=404, detail=f"会话不存在: {sid}")
    return data


# v0.25.0 第 43 班（README 四十.12.3）：跨席位对话列表／单条回看／改名置顶归档
class ConvPatch(BaseModel):
    name: str | None = None
    pinned: bool | None = None
    archived: bool | None = None


@app.get("/api/conversations")
def api_conversations(archived: str = "", seat: str = ""):
    # 四十.26.2 A3：给了 seat＝只列这一席的（帮手与没勾成伙伴的席位展开历史对话时取数）；不给时口径一字不变
    return cv.list_items(partners=cv.partners_with(seat) if seat else None,
                         archived=archived == "1", only_seat=seat or None)


@app.get("/api/conversations/{sid}")
def api_conversation_read(sid: str, pane: str = ""):
    # 四十.26.2 A3：给了 pane＝把 partners 换成 partners_with(pane)（回看帮手／非伙伴席位的对话）；其余不动
    return cv.read_item(sid, partners=cv.partners_with(pane) if pane else cv.partner_seats())


@app.get("/api/conversations/{sid}/preview")
def api_conversation_preview(sid: str, path: str, pane: str = ""):
    """补缺口班 G1（README 四十.18.2）：成果预览。"""
    return cpv.preview(sid, path,
                       partners=cv.partners_with(pane) if pane else cv.partner_seats())


@app.get("/api/conversations/{sid}/raw")
def api_conversation_raw(sid: str, path: str, pane: str = ""):
    """补缺口班 G1（README 四十.18.2）：图片／PDF 的二进制。"""
    return cpv.raw(sid, path,
                   partners=cv.partners_with(pane) if pane else cv.partner_seats())


@app.patch("/api/conversations/{sid}")
def api_conversation_patch(sid: str, body: ConvPatch):
    return cv.update_item(sid, body.model_dump(exclude_unset=True), partners=cv.partner_seats())


@app.post("/api/conversations/{sid}/resume")
async def api_conversation_resume(sid: str):
    """第 44 班（README 四十.15.3）：接着聊——恢复旧会话到这位伙伴的席上。"""
    return await asyncio.to_thread(cv.resume_conversation_sync, sid, cv.partner_seats())


# ---------------- 第 45 班补做：读屏核对补按回车、清屏后等新会话号

_BOX_SEP_RE = re.compile(r"[-─━—=_]{8,}")
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[=>]|\x1b[()][0-9A-Za-z]")
NOT_SENT_DETAIL = "话已经打进去了，但没发出去：请到右边终端里按一下回车"


def _strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", s or "")


def _prompt_head(text: str) -> str:
    """这句话第一个非空行的头 12 个字（读屏核对用）。"""
    for ln in str(text or "").split("\n"):
        ln = ln.strip()
        if ln:
            return ln[:12]
    return ""


def _inputbox_has(screen: str, head: str) -> bool:
    """屏上最后两条长横线之间是输入框；里面还留着这句话的头 12 个字才算留着。
    认不出两条横线 → False（认不出就不乱按）。"""
    lines = (screen or "").split("\n")
    seps = [i for i, ln in enumerate(lines) if _BOX_SEP_RE.search(ln)]
    if len(seps) < 2:
        return False
    box = "\n".join(lines[seps[-2]:seps[-1] + 1])
    return head in box


def pane_session_id(pane: dict | None) -> str:
    """这一格当前的会话号（ANCHOR-1 量尺会话锚班）：herdr 报的 agent_session_value 有就用它
    （原始快照结构是字典就取 value）；没有——自研席位，herdr 不认 tao-agent、恒不报——用
    快照里的自研会话锚 self_session_id；都没有回空串。发话（挪附件的目录名）与
    /api/panes/<格>/sessions 的 current_session 认它。"""
    sid = (pane or {}).get("agent_session_value")
    if isinstance(sid, dict):
        sid = sid.get("value") or ""
    return str(sid or (pane or {}).get("self_session_id") or "").strip()


def _session_value(meta: dict) -> str:
    """会话号取法照 transcript.build（补做 3）；ANCHOR-1 起经 pane_session_id 取。"""
    return pane_session_id(meta)


async def _wait_new_session(pane_id: str, old_sid: str) -> str:
    """清屏会换会话号（补做 3）：每 0.5 秒看一次，最多 5 秒；没换就用现在的。"""
    cur = old_sid
    for _ in range(10):
        await asyncio.sleep(0.5)
        cur = _session_value(pane_meta(pane_id)) or old_sid
        if cur != old_sid:
            break
    return cur


async def _ensure_entered(pane_id: str, sent_text: str) -> tuple[int, bool]:
    """发完回车后读屏核对（补做 2）：等 0.5 秒读一次屏，话还留在输入框里就隔
    0.4 秒补按回车，最多再按 2 次；三次之后还留着回 (次数, True)——路由翻 502。
    屏上认不出两条横线就不补按（认不出就不乱按）。"""
    head = _prompt_head(sent_text)
    if not head:
        return 0, False
    resubmit = 0
    try:
        await asyncio.sleep(0.5)
        screen = _strip_ansi(hc.read_pane(pane_id, lines=30, fmt="ansi",
                                          source="visible") or "")
        while _inputbox_has(screen, head) and resubmit < 2:
            await asyncio.sleep(0.4)
            hc.send_keys(pane_id, "enter")
            resubmit += 1
            await asyncio.sleep(0.5)   # 补做二 2：等画面更新再读——读到旧画面会多按、误 502
            screen = _strip_ansi(hc.read_pane(pane_id, lines=30, fmt="ansi",
                                              source="visible") or "")
    except Exception:  # noqa: BLE001 — 读屏不可用就不补按、不乱判
        return resubmit, False
    return resubmit, _inputbox_has(screen, head)


@app.post("/api/panes/{pane_id}/prompt")
async def api_pane_prompt(pane_id: str, body: PromptBody):
    meta = pane_meta(pane_id)
    text = body.text
    ids = uploads.dedupe_ids(body.attachments or [])
    if not text.strip() and not ids:
        raise HTTPException(status_code=400, detail="text 不能为空")
    if (meta.get("agent_status") or "") == "blocked":
        # 合班乙（README 四十.15.10 规则 9）：有待答提问的两句原文一字不动；
        # G1（README 四十.18.5）：blocked 就拦——第③类（没有待答提问的停下）时发话，
        # 字会被敲进终端里的对话框、回车等于替人选了高亮项
        if asks.pending_question(pane_id) is not None:
            raise HTTPException(status_code=409,
                                detail="这位伙伴在等您回答，先答了再发话")
        raise HTTPException(status_code=409,
                            detail="这位伙伴停下了，正在等您处理。到专业模式的终端里看它写了什么、按提示处理，处理完再发话")
    # 第 45 班（README 四十.16.3 规则 5）：附件核对在提问闸之后、唤醒之前——
    # 闸拦下时一个文件不挪；核对不过（404／400）时一个键不发
    recs = uploads.take(pane_id, ids)
    wake = await _ensure_awake(meta)
    if wake.get("awoke"):
        # 唤醒后席位 engine 已变 tao，clear 判断按新态
        meta = pane_meta(pane_id)
    if body.clear_first:
        engine = (meta.get("engine") or "").lower()
        clear_cmd = "clear" if engine in ("shell", "stopped") else "/clear"
        hc.send_text(pane_id, clear_cmd)
        hc.send_keys(pane_id, "enter")
        await asyncio.sleep(0.3)
    # 第 45 班补做 3：清屏会换会话号——带附件时等会话号换了再挪，目录名才是新的
    sid = _session_value(meta)
    if body.clear_first and recs:
        sid = await _wait_new_session(pane_id, sid)
    # 第 45 班：挪文件排在唤醒、清屏之后、发话之前；挪不动一个字不发（507）
    moved: list[dict] = []
    if recs:
        try:
            moved = uploads.move_in_all(recs, sid)
        except uploads.MoveError:
            raise HTTPException(status_code=507, detail=uploads.MOVE_DETAIL)
    send_text = uploads.build_message(text, moved) if moved else text
    hc.send_text(pane_id, send_text)
    hc.send_keys(pane_id, "enter")
    # 第 45 班补做 2：读屏核对，回车偶发没把话发出去就补按
    resubmit, still_left = await _ensure_entered(pane_id, send_text)
    detail = {"text": text[:500], "clear_first": body.clear_first,
              "awoke": bool(wake.get("awoke"))}
    if resubmit:
        detail["resubmit"] = resubmit
    if moved:
        detail["attachments"] = [r["id"] for r in recs]
    audit("pane.prompt", pane_id, detail)
    if still_left:
        raise HTTPException(status_code=502, detail=NOT_SENT_DETAIL)
    out = {"ok": True, "sent": text, "clear_first": body.clear_first,
           "awoke": bool(wake.get("awoke"))}
    if moved:
        out["attachments"] = [{"id": m["id"], "name": m["name"], "path": m["path"]}
                              for m in moved]
    return out


from .taskhub import router as taskhub_router


async def _taskhub_send(pane_id: str, text: str):
    return await api_pane_prompt(pane_id, PromptBody(text=text, clear_first=False))


app.include_router(taskhub_router(APP_DIR / "data", FRONTEND_DIR, pane_meta, _taskhub_send))
# tao-media-1224 影音中心接线（回退＝删这一行；模块 backend/media.py，界面 frontend/media.js/.css）
app.include_router(md.router(APP_DIR / "data", FRONTEND_DIR))


@app.post("/api/panes/{pane_id}/uploads")
async def api_pane_upload(pane_id: str, request: Request, name: str = ""):
    """第 45 班（README 四十.16.3）：收一个待发附件进暂存区。
    请求体就是文件字节（不看 Content-Type）；规则与 detail 在 uploads 模块。"""
    pane_meta(pane_id)
    return await uploads.handle_upload(pane_id, request, name)


@app.delete("/api/panes/{pane_id}/uploads/{upload_id}")
async def api_pane_upload_delete(pane_id: str, upload_id: str):
    """第 45 班（README 四十.16.3）：去掉一个没发出的附件。"""
    pane_meta(pane_id)
    return uploads.remove(pane_id, upload_id)


@app.post("/api/panes/{pane_id}/keys")
async def api_pane_keys(pane_id: str, body: KeyBody):
    pane_meta(pane_id)
    key = body.key.strip().lower()
    if key == "escape":
        key = "esc"
    if key not in KEY_WHITELIST:
        raise HTTPException(
            status_code=400,
            detail=f"key 不在白名单: {key}（允许 {sorted(KEY_WHITELIST)}）",
        )
    wire_key = key.replace("ctrl-c", "ctrl+c").replace("ctrl-d", "ctrl+d").replace("ctrl-l", "ctrl+l")
    hc.send_keys(pane_id, wire_key)
    audit("pane.keys", pane_id, {"key": key})
    return {"ok": True, "sent": key}


@app.post("/api/panes/{pane_id}/ask-answer")
async def api_pane_ask_answer(pane_id: str, body: AskAnswerBody):
    """第 44 班（README 四十.15.4）：原生提问作答（后端替人按键，规则与审计都在 asks 模块）。"""
    return await asyncio.to_thread(asks.answer_sync, pane_id, body.model_dump())


@app.post("/api/panes/{pane_id}/input")
async def api_pane_input(pane_id: str, body: InputBody):
    pane_meta(pane_id)
    if (body.text is None or body.text == "") and not body.keys:
        raise HTTPException(status_code=400, detail="text 与 keys 至少给一个")
    for k in (body.keys or []):
        kk = k.strip().lower()
        if kk not in INPUT_KEYS:
            raise HTTPException(status_code=400, detail=f"key 不在白名单: {kk}")
    hc.send_input(pane_id, text=body.text, keys=body.keys)
    audit("pane.input", pane_id, {"text": (body.text or "")[:300], "keys": body.keys})
    return {"ok": True, "text": body.text, "keys": body.keys}


@app.post("/api/panes/{pane_id}/scroll")
async def api_pane_scroll(pane_id: str, body: ScrollBody):
    pane_meta(pane_id)
    if body.direction not in ("up", "down"):
        raise HTTPException(status_code=400, detail="direction 仅支持 up|down")
    hc.scroll_pane(pane_id, body.direction, max(1, min(body.lines, 100)))
    audit("pane.scroll", pane_id, {"direction": body.direction, "lines": body.lines})
    return {"ok": True}


def _pane_stop_sync(pane_id: str) -> dict:
    """停下正在生成的席位（DEV-TAO-4 一）：向 pane 发 Ctrl+C——tao 引擎装了
    SIGINT 处理（中断当前轮、保留已产出内容、进程不退）；claude 引擎本就响应
    ^C。幂等：空闲席多按几下也无害（连点安全）。"""
    meta = pane_meta(pane_id)
    if (meta.get("role_type") or "") == "shell":
        raise HTTPException(status_code=400, detail="纯终端席无需停下")
    engine = (meta.get("engine") or "").lower()
    if engine in ("stopped", "shell"):
        raise HTTPException(status_code=409, detail="这位伙伴不在跑（休眠或纯 shell），无需停下")
    turn_active = bool(meta.get("turn_active"))
    hc.send_keys(pane_id, "ctrl+c")  # herdr 键名用加号形式（keys 接口同款换名）
    audit("pane.stop", pane_id, {"turn_active": turn_active, "engine": engine})
    return {"ok": True, "sent": "ctrl-c", "turn_active": turn_active,
            "note": "已发 Ctrl+C；引擎会中断当前轮并保留已产出内容"}


@app.post("/api/panes/{pane_id}/stop")
async def api_pane_stop(pane_id: str):
    return _pane_stop_sync(pane_id)


# 受控的本地图片读取（DEV-TAO-4 二③）：只允许 /share 下、只允许图片类型。
_IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                   ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}
_IMAGE_MAX_BYTES = 20 * 1024 * 1024


def _safe_share_image(path_str: str) -> tuple[Path, str]:
    """图片接口守门：绝对路径、落在 /share/ 下、后缀是图、不超体积；违规 403/404。"""
    p = Path(path_str or "")
    if not p.is_absolute():
        raise HTTPException(status_code=403, detail="只允许绝对路径")
    rp = p.resolve()
    if rp != Path("/share") and not str(rp).startswith("/share/"):
        raise HTTPException(status_code=403, detail="只允许 /share 下的图片")
    media = _IMAGE_SUFFIXES.get(rp.suffix.lower())
    if media is None:
        raise HTTPException(status_code=403, detail=f"只允许图片类型：{', '.join(sorted(_IMAGE_SUFFIXES))}")
    if not rp.is_file():
        raise HTTPException(status_code=404, detail="图片不存在")
    try:
        if rp.stat().st_size > _IMAGE_MAX_BYTES:
            raise HTTPException(status_code=403, detail="图片过大（>20MB）")
    except OSError:
        raise HTTPException(status_code=404, detail="图片不存在")
    return rp, media


@app.get("/api/images/local")
def api_image_local(path: str):
    """对话气泡里的本地图片出口（只读）：/share 下、图片后缀、20MB 上限。"""
    rp, media = _safe_share_image(path)
    return FileResponse(rp, media_type=media)


@app.post("/api/panes/{pane_id}/clear")
async def api_pane_clear(pane_id: str):
    meta = pane_meta(pane_id)
    if (meta.get("agent_status") or "") == "blocked":
        # 合班乙（README 四十.15.10 规则 9）：有待答提问的原句一字不动；G1（README 四十.18.5）：
        # blocked 就拦，没有待答提问的那句换成人话（末尾「处理完再新开对话」）
        if asks.pending_question(pane_id) is not None:
            raise HTTPException(status_code=409,
                                detail="这位伙伴在等您回答，先答了再新开对话")
        raise HTTPException(status_code=409,
                            detail="这位伙伴停下了，正在等您处理。到专业模式的终端里看它写了什么、按提示处理，处理完再新开对话")
    engine = (meta.get("engine") or "").lower()
    if engine in ("shell", "stopped", "standby"):
        # v0.5：stopped 是空 bash 占位，/clear 会被 bash 当命令
        hc.send_text(pane_id, "clear")
        hc.send_keys(pane_id, "enter")
    else:
        hc.send_text(pane_id, "/clear")
        hc.send_keys(pane_id, "enter")
    audit("pane.clear", pane_id, {"engine": engine})
    return {"ok": True, "engine": engine}


@app.patch("/api/panes/{pane_id}/rename")
async def api_pane_rename(pane_id: str, body: RenameBody):
    meta = pane_meta(pane_id)
    if body.tab_label and meta.get("tab_id"):
        hc.rename_tab(meta["tab_id"], body.tab_label)
    if body.label:
        hc.rename_pane(pane_id, body.label)
        seats = load_seats()
        old_key = meta.get("seat_key")
        seat = seats.pop(old_key, None) if old_key else None
        if seat:
            seats[f"{meta.get('ws_label')}/{body.label}"] = {**seat, "pane_id": pane_id}
            save_seats(seats)
    audit("pane.rename", pane_id, {"label": body.label, "tab_label": body.tab_label})
    get_snapshot(force=True)
    return {"ok": True}


@app.delete("/api/panes/{pane_id}")
async def api_pane_close(pane_id: str):
    meta = pane_meta(pane_id)
    if (meta.get("role_type") or "") == "captain":
        raise HTTPException(status_code=403, detail="核心队长席位受保护，禁止关闭")
    # v0.4：禁止删空某空间的最后 1 个席位
    same_ws = [p for p in norm_snapshot(get_snapshot()).get("panes", [])
               if p.get("ws_label") == meta.get("ws_label")]
    if len(same_ws) <= 1:
        raise HTTPException(status_code=400,
                            detail=f"空间 {meta.get('ws_label')} 仅剩最后 1 个席位，禁止删空")
    # UX20-2a（首验补做）：关席与启动走同一条退场路径（seat_foreground.
    # exit_engine_confirmed）——只有确认活引擎才发退场序列，且每一轮动作前新鲜重判
    # 现场（等待超时后已变裸 shell 不发强退键、已变未知/其它程序不再发文本）；
    # False（未知/其它/退不掉）时不打任何文本，close_pane 不打字直接关格。
    # 核心队长保护与最后席位保护不变（上方两道闸）。
    try:
        sf.exit_engine_confirmed(hc, pane_id, EXIT_WAIT_SECONDS)
    except hc.HerdrError:
        pass
    hc.close_pane(pane_id)
    seats = load_seats()
    key = meta.get("seat_key")
    if key and key in seats:
        seats.pop(key, None)
        save_seats(seats)
    audit("pane.close", pane_id, {"label": meta.get("label"), "ws": meta.get("ws_label")})
    get_snapshot(force=True)
    return {"ok": True, "closed": pane_id}


# ---------------------------------------------------------------- 模型/effort 在线切换

_launch_locks: dict[str, threading.Lock] = {}
_launch_locks_guard = threading.Lock()
EXIT_WAIT_SECONDS = 6         # 等旧引擎退出的上限（秒），一轮一算
RELAUNCH_VERIFY_SECONDS = 25  # 亮灯重启后等席位进程回来的上限（秒）


def _pane_launch_lock(pane_id: str) -> threading.Lock:
    """同一格的「退出旧引擎＋敲新命令」一次只许一个在跑（v0.24：开机起席与亮灯重启撞车时排成一队）。"""
    with _launch_locks_guard:
        lock = _launch_locks.get(pane_id)
        if lock is None:
            lock = threading.Lock()
            _launch_locks[pane_id] = lock
        return lock


def _agent_panes() -> set | None:
    """一次快照里所有「有 agent 在座」的格子；快照读不到回 None（调用方按老办法往下走，不硬判）。"""
    try:
        snap = hc.snapshot()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(snap, dict):
        return None
    return {p.get("pane_id") for p in snap.get("panes") or []
            if isinstance(p, dict) and p.get("agent")}


def _wait_agent(pane_id: str, want: bool, timeout: float, step: float = 0.4) -> bool:
    """等这一格「agent 在座」变成 want；等到回 True，超时回 False；快照读不到回 True（没法确认就不等了）。"""
    deadline = time.monotonic() + timeout
    while True:
        present = _agent_panes()
        if present is None:
            return True
        if (pane_id in present) == want:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)


def _exit_and_run(pane_id: str, cmd: list[str]) -> bool:
    """让这一格的旧引擎退出，再在裸 shell 里敲新命令。回 True＝命令已敲进去；False＝旧引擎没退、没敲。"""
    with _pane_launch_lock(pane_id):
        return _exit_and_run_once(pane_id, cmd)


def _fg_names_fresh(pane_id: str) -> list[str] | None:
    """前台进程表进程名列表（UX20-2a，实现见 seat_foreground）：每次新鲜读；
    读不到回 None——不许当「没引擎」用，也不许向这一格发任何文本。"""
    return sf.fg_names_fresh(hc, pane_id)


def _fg_is_bare_shell(names: list[str] | None) -> bool:
    """明确裸 shell（UX20-2a 规格 4）：前台非空且全部是 shell 进程。"""
    return sf.is_bare_shell(names)


def _wait_fg_bare_shell(pane_id: str, timeout: float) -> bool:
    """有界条件等前台回裸 shell（实现见 seat_foreground）：读不到当没退，超时回 False。"""
    return sf.wait_bare_shell(hc, pane_id, timeout)


def _engine_fg_seen(pane_id: str) -> bool | None:
    """前台进程表里看得到引擎吗（DEV-TAO-6／UX20-2a）：True／False／读不到 None。
    tao 席位 herdr 快照不上报 agent 字段，这条是 tao 侧唯一可靠的活没活信号。"""
    names = _fg_names_fresh(pane_id)
    if names is None:
        return None
    return sf.engine_alive(names)


def _wait_fg_engine_gone(pane_id: str, timeout: float) -> bool:
    """前台进程表轮询等引擎消失（DEV-TAO-6）：新鲜读 _engine_fg_seen（不走 2 秒缓存），
    明确读到 False 才算退净；读到 True 或 None（进程表读不到）都当没退——宁可超时，
    不许带着没核实的「退了」去敲启动命令。"""
    deadline = time.monotonic() + timeout
    while True:
        if _engine_fg_seen(pane_id) is False:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.4)


def _exit_and_run_once(pane_id: str, cmd: list[str]) -> bool:
    """让这一格的旧引擎退出，再在裸 shell 里敲新命令。回 True＝命令已敲进去；False＝没法确认安全现场或没退、没敲。
    UX20-2a（2026-12-20，J 启动终端反馈）：实时前台进程表是动作前判断的唯一依据——
    只有确认前台是活引擎（tao-agent／claude）才发 /exit；已明确在裸 shell 时跳过
    /exit 与多余 Ctrl+C，即使快照还残留 agent 标记也不向 shell 打斜杠（旧快照可把
    已退 shell 误作活引擎）；前台是别的程序、空表或进程表读不到时不盲发退出或启动
    命令，回 False（调用方给已有的失败/原因语义）；退出后必须读到明确裸 shell 才敲
    新命令，等待用有界条件，不靠固定睡眠认成功。
    完整契约与实现唯一在 seat_foreground.exit_and_run_once（本席只传自己认的
    herdr 客户端与退场上限）；agent 字段自本版起不参与退场判定（DEV-TAO-6 的
    2026-12-15 口径由本版收窄）。"""
    return sf.exit_and_run_once(hc, pane_id, cmd, EXIT_WAIT_SECONDS)


@app.post("/api/panes/{pane_id}/config")
async def api_pane_config(pane_id: str, body: ConfigBody):
    meta = pane_meta(pane_id)
    seats = load_seats()
    key = meta.get("seat_key")
    seat = seats.get(key)
    if seat is None:
        raise HTTPException(status_code=400, detail=f"席位未注册: {key}")
    changed = {}
    engine = norm_engine(seat.get("engine"), "")   # UX20-2b1：旧 claude 配置同走热更/重拉判断
    if body.effort and body.effort != seat.get("effort"):
        if body.effort not in EFFORTS:
            raise HTTPException(status_code=400, detail=f"effort 仅支持 {EFFORTS}")
        seat["effort"] = body.effort
        changed["effort"] = body.effort
        if engine == "tao":
            # 热发 /effort 保留上下文；若 TUI 未响应也不破坏席位（可再重拉）
            hc.send_text(pane_id, f"/effort {body.effort}")
            hc.send_keys(pane_id, "enter")
    if body.model and body.model != seat.get("model"):
        if body.model not in CAPTAIN_MODELS:
            raise HTTPException(status_code=400, detail=f"model 仅支持 {CAPTAIN_MODELS}")
        seat["model"] = body.model
        changed["model"] = body.model
        if engine == "tao":
            await asyncio.to_thread(_exit_and_run, pane_id, seat_cmd(seat, seat_key=key))
    seats[key] = seat
    save_seats(seats)
    audit("pane.config", pane_id, {"changed": changed, "seat": key})
    get_snapshot(force=True)
    return {"ok": True, "seat_key": key, "changed": changed, "seat": {
        k: seat.get(k) for k in ("role_type", "engine", "model", "effort", "permission_mode")}}


# ---------------------------------------------------------------- 引擎拉起/重启

# ---------------------------------------------------------------- 诊断包导出（T-RUST-6，2026-12-13）

_DEBUG_SANITIZE_RULES = [
    # sk- 开头的 API Key（OpenAI/常见网关形状）
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "<sk-key 已脱敏>"),
    # Bearer 令牌
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE), r"\1<已脱敏>"),
    # 键值形状：api_key / token / secret / password / 口令 / 密码 / 密钥 / authorization
    (re.compile(
        r'((?:api[_\-]?key|access[_\-]?token|token|secret|password|passwd|pwd|口令|密码|密钥|authorization)'
        r'"?\s*[:=]\s*"?)([^\s",}\]]+)', re.IGNORECASE),
     r"\1<已脱敏>"),
    # 环境变量形状
    (re.compile(r"(ANTHROPIC_AUTH_TOKEN=)\S+"), r"\1<已脱敏>"),
    (re.compile(r"(ANTHROPIC_API_KEY=)\S+"), r"\1<已脱敏>"),
]


def sanitize_debug_text(text: str) -> str:
    """诊断包强脱敏：API Key / Bearer / sk- / token / 口令真值一律替换成占位符。
    出口只有一个：所有进诊断包的文本都过这里（宁多脱不漏脱）。"""
    if not text:
        return text
    for pat, repl in _DEBUG_SANITIZE_RULES:
        text = pat.sub(repl, text)
    return text


@app.get("/api/debug/bundle")
def api_debug_bundle():
    """诊断日志一键导出（纯文本附件）：最近日志＋席位快照＋各 pane 末 20 行画面＋
    引擎模式与版本；全文强脱敏后才出内存。"""
    ts = time.strftime("%Y%m%d-%H%M%S")
    parts: list[str] = []
    engine_mode = (os.environ.get("STUDIO_ENGINE") or "").strip().lower() or "tao(原生默认；UX20-2b2 起唯一引擎)"
    parts.append(f"=== Tao 工作台 诊断包 {ts} ===")
    parts.append(f"引擎模式 STUDIO_ENGINE={engine_mode}")
    parts.append(f"应用版本 app_version=0.29.3")
    try:
        parts.append(f"herdr 版本 herdr_version={herdr_version()}")
    except Exception as e:  # noqa: BLE001
        parts.append(f"herdr 版本：取不到（{type(e).__name__}）")

    parts.append("")
    parts.append("=== 后端日志 /tmp/studio-wsl.log 最近 500 行 ===")
    log_path = Path("/tmp/studio-wsl.log")
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = lines[-500:] if len(lines) > 500 else lines
        parts.append("\n".join(tail) if tail else "（日志为空）")
    except OSError:
        parts.append("（本机没有 /tmp/studio-wsl.log——docker 版后端日志走容器 stdout）")

    parts.append("")
    parts.append("=== herdr 席位快照 ===")
    try:
        snap = get_snapshot()
        parts.append(json.dumps(snap, ensure_ascii=False, indent=1, default=str))
    except Exception as e:  # noqa: BLE001
        parts.append(f"快照取不到（{type(e).__name__}: {e}）")

    parts.append("")
    parts.append("=== 各 pane 画面（末 20 行） ===")
    try:
        for p in (snap or {}).get("panes", []):
            pid = p.get("pane_id") or ""
            label = p.get("label") or ""
            parts.append(f"---- pane {pid}（{label}） ----")
            try:
                payload = pane_payload(pid, lines=20, source="recent")
                text = (payload.get("plain_text") or "").strip()
                parts.append(text if text else "（空）")
            except Exception as e:  # noqa: BLE001
                parts.append(f"画面取不到（{type(e).__name__}: {e}）")
    except Exception as e:  # noqa: BLE001
        parts.append(f"pane 遍历失败（{type(e).__name__}: {e}）")

    # DEV-TAO-4（四）：引擎日志一并收录（/app/logs/tao-agent-<座位>.log，每文件末 200 行；
    # 引擎日志只记名称/数量/耗时，不落正文与密钥——出口仍过强脱敏兜一道）
    parts.append("")
    parts.append("=== 引擎日志 /app/logs/tao-agent-*.log（每文件末 200 行） ===")
    try:
        log_files = sorted(Path("/app/logs").glob("tao-agent-*.log"))
        if not log_files:
            parts.append("（没有引擎日志文件——非 tao 引擎或 /app/logs 不存在）")
        for lf in log_files:
            parts.append(f"---- {lf.name} ----")
            try:
                lines = lf.read_text(encoding="utf-8", errors="replace").splitlines()
                tail = lines[-200:] if len(lines) > 200 else lines
                parts.append("\n".join(tail) if tail else "（空）")
            except OSError as e:
                parts.append(f"读不到（{e}）")
    except Exception as e:  # noqa: BLE001
        parts.append(f"引擎日志收录失败（{type(e).__name__}: {e}）")

    body = sanitize_debug_text("\n".join(parts) + "\n")
    return Response(
        content=body,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="studio-debug-{ts}.txt"'},
    )


WAKE_TIMEOUT = 45  # 自动唤醒等待钩子上报 idle 上限（秒）

_TAO_BIN = "/usr/local/bin/tao-agent"  # 纯净 Tao 镜像里的自研引擎（T-RUST-5，2026-12-13）


def _tao_mode() -> bool:
    """本后端是否运行在纯净 Tao 镜像里（STUDIO_ENGINE=tao）。
    WSL2 rootfs 不带镜像 ENV 元数据，由 entrypoint.sh 按文件特征兜底同款取值。"""
    return (os.environ.get("STUDIO_ENGINE") or "").strip().lower() == "tao"


def _tao_agent_alive(pane_id: str) -> bool:
    """目标格前台有没有活的 tao-agent（UX20-504-FIX1，2026-12-20）：只认这一个 pane 的
    实时前台进程名——经 pane_fg_engine（pane_fg_processes 查该格前台 name，tao-agent→tao；
    argv0 是裸名还是绝对路径都按 name==tao-agent 认）。空 pane／shell 前台／进程信息
    拿不到一律不算活。旧实现扫全 /proc 找 _TAO_BIN 绝对路径子串，实际进程 argv0 为裸名
    tao-agent 时漏认（5917 真实发话 504 根因，W/504-diag1 E10/E11）——不再扫 /proc、
    不对参数做子串匹配。空 pane_id 显式拒绝，不触发任何 RPC（首验窄补，2026-12-20）。"""
    if not pane_id:
        return False
    return pane_fg_engine(pane_id) == "tao"


async def _ensure_awake(meta: dict) -> dict:
    """v0.5 发消息自动唤醒：目标 AI 席处于 stopped（休眠）或进程已退回裸 shell 时，
    经拉起器 tao_seat.sh 重拉、seats.json 置回 engine=tao，轮询等 agent_status==idle
    （最多 WAKE_TIMEOUT 秒）后再由调用方送入消息。超时抛 504，避免把消息敲进裸 bash。
    T-RUST-5（2026-12-13）：纯净 Tao 镜像（STUDIO_ENGINE=tao）里 herdr 不认 tao-agent
    （agent_status 恒 unknown、agent=None、无会话号），原「agent≠claude 且无会话号＝裸
    shell」判定会把在跑的 tao-agent 误杀成裸 shell、且 idle 永远等不到（实测 45s 超时
    正是 J 真机报错）——Tao 模式改用进程探活做「死了没有」与「就绪了没有」两个判据；
    原版 claude 逻辑一行未动。UX20-504-FIX1（2026-12-20）：Tao 探活改按目标 pane 前台
    进程（_tao_agent_alive(pane_id)），首查与轮询只认同一个目标格；首查前与拉起后各清一次
    目标格前台缓存（_fg_proc_cache），不吃旧快照、不因旧前台给出假就绪。"""
    tao = _tao_mode()
    engine = (meta.get("engine") or "").lower()
    sleeping = engine in ("stopped", "standby")
    pane_id = meta.get("pane_id") or ""   # FIX1：首次探活前先取定目标格，首查与轮询只认这一个 pane
    if tao:
        _fg_proc_cache.pop(pane_id, None)   # 首查走新鲜前台表，不吃 2 秒 TTL 旧快照
        shell_dead = not _tao_agent_alive(pane_id)
    else:
        shell_dead = (engine == "claude" and meta.get("agent") != "claude"
                      and not meta.get("agent_session_value"))
    if not (sleeping or shell_dead):
        return {"awoke": False}
    seats = load_seats()
    key = meta.get("seat_key")
    seat = seats.get(key) or {
        "role_type": meta.get("role_type") or "footman",
        "model": "glm-5.3-flash[1m]", "effort": "max",
        "cwd": meta.get("cwd") or "/app/workspace",
    }
    seat["engine"] = "tao"   # UX20-2b1：唤醒保存路径落规范值
    cmd = seat_cmd(seat, seat_key=key)
    audit("pane.wake", pane_id, {"seat": key, "engine_before": engine})
    launched = await asyncio.to_thread(_exit_and_run, pane_id, cmd)
    if not launched:
        raise HTTPException(status_code=504, detail="旧引擎没有退出来，席位没能重新拉起：请到该席位里手动退出后再试")
    seat["pane_id"] = pane_id
    seats[key] = seat
    save_seats(seats)
    get_snapshot(force=True)
    _fg_proc_cache.pop(pane_id, None)   # FIX1：拉起后清目标格前台缓存，轮询不因旧快照假就绪
    deadline = time.monotonic() + WAKE_TIMEOUT
    status = "unknown"
    while time.monotonic() < deadline:
        await asyncio.sleep(2.0)
        if tao:
            # Tao 模式：herdr 无 idle 可等，目标格前台探活成功即引擎就绪（FIX1：只查同一目标 pane）
            if _tao_agent_alive(pane_id):
                status = "idle"
                break
            continue
        try:
            status = pane_meta(pane_id).get("agent_status") or "unknown"
        except HTTPException:
            continue
        if status == "idle":
            break
    if status != "idle":
        raise HTTPException(status_code=504,
                            detail=f"唤醒超时（{WAKE_TIMEOUT}s，agent_status={status}）；请稍后重试")
    return {"awoke": True, "agent_status": status}


@app.post("/api/panes/{pane_id}/wake")
async def api_pane_wake(pane_id: str):
    """显式唤醒休眠席（拉起真引擎并等 idle）。"""
    meta = pane_meta(pane_id)
    if (meta.get("role_type") or "") == "shell":
        raise HTTPException(status_code=400, detail="纯终端席无需唤醒")
    wake = await _ensure_awake(meta)
    if not wake.get("awoke"):
        return await _launch(pane_id, force_engine="tao")
    return {"ok": True, "awoke": True, "agent_status": wake.get("agent_status"),
            "seat_key": meta.get("seat_key")}


@app.post("/api/panes/{pane_id}/launch-tao")
async def api_launch_tao(pane_id: str):
    """UX20-2b1：唯一启动入口；旧 launch-claude 路由移除，不保留第二套旧引擎入口。"""
    return await _launch(pane_id, force_engine="tao")


@app.post("/api/panes/{pane_id}/restart")
async def api_restart(pane_id: str):
    return await _launch(pane_id, force_engine=None)


async def _launch(pane_id: str, force_engine: str | None) -> dict:
    meta = pane_meta(pane_id)
    seats = load_seats()
    key = meta.get("seat_key")
    seat = seats.get(key)
    if seat is None:
        seat = {"role_type": "footman", "engine": "stopped",
                "model": "glm-5.3-flash[1m]", "effort": "max",
                "cwd": meta.get("cwd") or "/app/workspace"}
    if force_engine:
        seat["engine"] = force_engine
    cmd = seat_cmd(seat, seat_key=key)
    launched = await asyncio.to_thread(_exit_and_run, pane_id, cmd)
    seat["pane_id"] = pane_id
    seats[key] = seat
    save_seats(seats)
    audit("pane.launch", pane_id, {"seat": key, "engine": seat.get("engine"), "cmd": cmd, "launched": launched})
    get_snapshot(force=True)
    # DEV-TAO-7：被拒（旧引擎没退或没法确认席位状态、没敲）时给网页一句实话；ok／launched 语义不动
    resp = {"ok": True, "launched": launched, "seat_key": key, "engine": seat.get("engine"), "cmd": cmd}
    if not launched:
        resp["reason"] = "旧引擎没退或没法确认席位状态，席位没动"
    return resp


# ---------------------------------------------------------------- 多战队拓扑（v0.4 四种空间模式）

def _close_foreign_tabs(ws_id: str, want_labels: set[str]) -> None:
    """根治 workspace 自带默认 "1" tab 遗留：凡 label 不在编制集合内的 tab 一律关闭。"""
    snap = get_snapshot(force=True)
    for t in snap.get("tabs", []):
        if t.get("workspace_id") == ws_id and (t.get("label") or "") not in want_labels:
            try:
                hc.close_tab(t["tab_id"])
            except hc.HerdrError:
                pass


def _first_pane_of(snap: dict, tab_id: str) -> str | None:
    for p in snap.get("panes", []):
        if p.get("tab_id") == tab_id:
            return p.get("pane_id")
    return None


def _tab_panes(snap: dict, tab_id: str) -> list[dict]:
    return [p for p in snap.get("panes", []) if p.get("tab_id") == tab_id]


def _split_plan(tab_panes_: list[dict]) -> tuple[str, str]:
    """2 列网格扩编规则：第 2 格右分；第 3 格左下；第 4 格右下；更多依此循环。"""
    n = len(tab_panes_)
    if n == 1:
        return "right", tab_panes_[0]["pane_id"]
    if n == 2:
        return "down", tab_panes_[0]["pane_id"]      # 左下
    if n == 3:
        return "down", tab_panes_[1]["pane_id"]      # 右下
    return "down", tab_panes_[-1]["pane_id"]


async def _spawn(pane_id: str, seat: dict, display_name: str) -> None:
    await asyncio.to_thread(_exit_and_run, pane_id, seat_cmd(seat, display_name))


def _ws_group_of(ws_id: str, snap: dict) -> dict:
    ws = next((w for w in snap.get("workspaces", []) if w.get("workspace_id") == ws_id), None)
    if ws is None:
        raise HTTPException(status_code=404, detail=f"workspace 不存在: {ws_id}")
    wl = ws.get("label") or ""
    panes = [p for p in snap.get("panes", []) if p.get("ws_label") == wl]
    return ws, wl, ws_meta_of(wl, panes)


@app.post("/api/workspaces")
async def api_workspace_create(body: WorkspaceBody):
    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="label 不能为空")
    ws_type = (body.ws_type or "team").lower()
    if ws_type not in WS_TYPES:
        raise HTTPException(status_code=400, detail=f"ws_type 仅支持 {WS_TYPES}")
    if ws_type == "team" and not (0 <= body.footman_count <= 4):
        raise HTTPException(status_code=400, detail="footman_count 仅支持 0..4")
    if ws_type == "solo" and len([t.strip() for t in body.initial_tabs if t.strip()]) > 1:
        raise HTTPException(status_code=400, detail="单独模式只能创建一个席位")
    # v0.5：默认立即真引擎；standby（旧假人值）兼容映射 stopped
    base_eng = norm_engine(body.engine, "tao")
    cap_eng = norm_engine(body.captain_engine, base_eng)
    ft_eng = norm_engine(body.footman_engine, base_eng)
    cwd = body.cwd or f"/app/workspace/{label.lower()}"
    Path(cwd).mkdir(parents=True, exist_ok=True)
    sd.write_tao_md(cwd, "captain" if ws_type == "team" else ws_type, label)
    ws_id = hc.create_workspace(label, cwd=cwd)

    # 目标 tab 编制（按模式）；root-fix：关闭所有不在编制内的默认 tab（含遗留 "1"）。
    # 顺序红线：先建齐编制 tab 再关编制外——workspace 掉 0 tab 会被 herdr 回收（实测坑）
    if ws_type == "team":
        want_tabs = [label] + (["footman"] if body.footman_count > 0 else [])
    else:
        want_tabs = [t.strip() for t in body.initial_tabs if t.strip()] or (
            RESIDENT_DEFAULT_TABS if ws_type == "resident" else [label])
    if ws_type != "team":
        _want_cwds = {}
        for i, tlabel in enumerate(want_tabs):
            tcwd = cwd if i == 0 else f"/app/workspace/{label.lower()}-{tlabel.lower()}"
            Path(tcwd).mkdir(parents=True, exist_ok=True)
            _want_cwds[tlabel] = tcwd
            hc.create_tab(ws_id, tlabel, cwd=tcwd)
        _close_foreign_tabs(ws_id, set(want_tabs))

    seats = load_seats()
    created: dict[str, str | None] = {}
    snap = get_snapshot(force=True)

    if ws_type == "team":
        cap_tab = hc.create_tab(ws_id, label, cwd=cwd)
        _close_foreign_tabs(ws_id, set(want_tabs))
        snap = get_snapshot(force=True)
        cap_pane = _first_pane_of(snap, cap_tab)
        cap_seat = {
            "role_type": "captain", "engine": cap_eng,
            "model": body.captain_model, "effort": body.captain_effort,
            "permission_mode": "acceptEdits", "cwd": cwd, "pane_id": cap_pane,
        }
        seats[f"{label}/{label}"] = cap_seat
        created[label] = cap_pane
        if cap_pane and cap_eng == "tao":
            await _spawn(cap_pane, cap_seat, label)
        if body.footman_count > 0:
            ft_cwd = f"{cwd}-footman"
            Path(ft_cwd).mkdir(parents=True, exist_ok=True)
            sd.write_tao_md(ft_cwd, "footman", "footman")
            ft_tab = hc.create_tab(ws_id, "footman", cwd=ft_cwd)
            snap = get_snapshot(force=True)
            ft_panes = _tab_panes(snap, ft_tab)
            for i in range(1, body.footman_count + 1):
                flabel = f"footman{i}"
                if i == 1:
                    pid = _first_pane_of(snap, ft_tab)
                else:
                    direction, base = _split_plan(ft_panes)
                    pid = hc.split_pane(base, direction=direction, cwd=ft_cwd)
                try:
                    hc.rename_pane(pid, flabel)
                except hc.HerdrError:
                    pass
                fs = {
                    "role_type": "footman", "engine": ft_eng,
                    "model": body.footman_model, "effort": body.footman_effort,
                    "permission_mode": "acceptEdits", "cwd": ft_cwd, "pane_id": pid,
                }
                seats[f"{label}/{flabel}"] = fs
                created[flabel] = pid
                if pid and ft_eng == "tao":
                    await _spawn(pid, fs, flabel)
                snap = get_snapshot(force=True)
                ft_panes = _tab_panes(snap, ft_tab)
    else:
        role_type = ws_type  # solo | resident | shell（tab 已在上面建齐）
        snap = get_snapshot(force=True)
        for i, tlabel in enumerate(want_tabs):
            tcwd = _want_cwds[tlabel]
            Path(tcwd).mkdir(parents=True, exist_ok=True)
            sd.write_tao_md(tcwd, ws_type, tlabel)
            tab_id = next((t["tab_id"] for t in snap.get("tabs", [])
                           if t.get("workspace_id") == ws_id and t.get("label") == tlabel), None)
            if tab_id is None:
                tab_id = hc.create_tab(ws_id, tlabel, cwd=tcwd)
                snap = get_snapshot(force=True)
            pid = _first_pane_of(snap, tab_id)
            engine = "shell" if ws_type == "shell" else cap_eng
            seat = {
                "role_type": role_type, "engine": engine,
                "model": body.captain_model, "effort": body.captain_effort,
                "permission_mode": "acceptEdits", "cwd": tcwd, "pane_id": pid,
            }
            seats[f"{label}/{tlabel}"] = seat
            created[tlabel] = pid
            if pid and engine not in ("shell", "stopped"):
                await _spawn(pid, seat, tlabel)

    save_seats(seats)
    meta = load_ws_meta()
    meta[label] = {"ws_type": ws_type, "group": WS_GROUPS[ws_type]}
    save_ws_meta(meta)
    audit("workspace.create", detail={"label": label, "ws_id": ws_id, "ws_type": ws_type,
                                      "tabs": want_tabs})
    get_snapshot(force=True)
    return {"ok": True, "workspace_id": ws_id, "ws_type": ws_type, "seats": created}


@app.post("/api/workspaces/{ws_id}/seat")
async def api_workspace_seat(ws_id: str, body: SeatBody):
    """向 resident/shell 空间追加平级 Tab＋席位（team 请用 /footman 扩编）。"""
    snap = norm_snapshot(get_snapshot(force=True))
    ws, ws_label, meta = _ws_group_of(ws_id, snap)
    ws_type = meta["ws_type"]
    if ws_type == "team":
        raise HTTPException(status_code=400, detail="team 空间请用 /footman 扩编")
    if ws_type == "solo":
        raise HTTPException(status_code=400,
                            detail="单独模式不能新增席位；已有席位和历史仍可使用")
    if ws_type not in ("resident", "shell"):
        raise HTTPException(status_code=400,
                            detail=f"不支持的空间类型: {ws_type}；本接口仅支持 resident|shell")
    slabel = body.label.strip()
    if not slabel:
        raise HTTPException(status_code=400, detail="label 不能为空")
    existing = {p.get("label") for p in snap.get("panes", []) if p.get("ws_label") == ws_label}
    if slabel in existing:
        raise HTTPException(status_code=400, detail=f"席位已存在: {slabel}")
    tcwd = f"/app/workspace/{ws_label.lower()}-{slabel.lower()}"
    Path(tcwd).mkdir(parents=True, exist_ok=True)
    sd.write_tao_md(tcwd, ws_type, slabel)
    engine = "shell" if ws_type == "shell" else norm_engine(body.engine, "tao")
    tab_id = hc.create_tab(ws_id, slabel, cwd=tcwd)
    snap = get_snapshot(force=True)
    pid = _first_pane_of(snap, tab_id)
    if pid:
        try:
            hc.rename_pane(pid, slabel)
        except hc.HerdrError:
            pass
    seat = {
        "role_type": ws_type, "engine": engine,
        "model": body.model, "effort": body.effort,
        "permission_mode": "acceptEdits", "cwd": tcwd, "pane_id": pid,
    }
    seats = load_seats()
    seats[f"{ws_label}/{slabel}"] = seat
    save_seats(seats)
    if pid and engine not in ("shell", "stopped"):
        await _spawn(pid, seat, slabel)
    audit("workspace.seat", pid, {"ws": ws_label, "label": slabel, "ws_type": ws_type})
    get_snapshot(force=True)
    return {"ok": True, "pane_id": pid, "label": slabel, "seat_key": f"{ws_label}/{slabel}"}


@app.delete("/api/workspaces/{ws_id}")
async def api_workspace_delete(ws_id: str):
    """关闭整空间并同步清理 seats.json / workspaces.json（测试空间清理用）。"""
    snap = norm_snapshot(get_snapshot(force=True))
    ws, ws_label, _meta = _ws_group_of(ws_id, snap)
    hc.close_workspace(ws_id)
    seats = load_seats()
    for k in [k for k in seats if k.startswith(f"{ws_label}/")]:
        seats.pop(k, None)
    save_seats(seats)
    wsmeta = load_ws_meta()
    wsmeta.pop(ws_label, None)
    save_ws_meta(wsmeta)
    audit("workspace.delete", detail={"label": ws_label, "ws_id": ws_id})
    get_snapshot(force=True)
    return {"ok": True, "deleted": ws_label}


@app.post("/api/workspaces/{ws_id}/footman")
async def api_workspace_footman(ws_id: str, body: FootmanBody):
    snap = norm_snapshot(get_snapshot(force=True))
    ws, ws_label, meta = _ws_group_of(ws_id, snap)
    if meta["ws_type"] != "team":
        raise HTTPException(
            status_code=400,
            detail="只有组队模式可以加兵；单独模式不能升级为组队模式")
    ft_tab = next((t for t in snap.get("tabs", [])
                   if t.get("workspace_id") == ws_id and t.get("label") == "footman"), None)
    ft_cwd = f"/app/workspace/{ws_label.lower()}-footman"
    Path(ft_cwd).mkdir(parents=True, exist_ok=True)
    sd.write_tao_md(ft_cwd, "footman", "footman")
    ft_eng = norm_engine(body.engine, "tao")
    if ft_tab is None:
        # 0 兵建队场景：自动补建 footman tab 并命名 footman1
        ft_tab_id = hc.create_tab(ws_id, "footman", cwd=ft_cwd)
        snap = get_snapshot(force=True)
        pid = _first_pane_of(snap, ft_tab_id)
        if pid:
            try:
                hc.rename_pane(pid, "footman1")
            except hc.HerdrError:
                pass
        seat = {
            "role_type": "footman", "engine": ft_eng, "model": body.model,
            "effort": body.effort, "permission_mode": "acceptEdits",
            "cwd": ft_cwd, "pane_id": pid,
        }
        seats = load_seats()
        seats[f"{ws_label}/footman1"] = seat
        save_seats(seats)
        if pid and ft_eng == "claude":
            await _spawn(pid, seat, "footman1")
        audit("workspace.footman", pid, {"ws": ws_label, "label": "footman1", "new_tab": True})
        get_snapshot(force=True)
        return {"ok": True, "pane_id": pid, "label": "footman1", "seat_key": f"{ws_label}/footman1"}
    snap = norm_snapshot(get_snapshot(force=True))
    tab_panes = _tab_panes(snap, ft_tab["tab_id"])
    if not tab_panes:
        raise HTTPException(status_code=500, detail="footman tab 无初始 pane")
    direction, base = _split_plan(tab_panes)
    new_pid = hc.split_pane(base, direction=direction, cwd=ft_cwd)
    idx = 1
    seats = load_seats()
    while f"{ws_label}/footman{idx}" in seats:
        idx += 1
    label = f"footman{idx}"
    try:
        hc.rename_pane(new_pid, label)
    except hc.HerdrError:
        pass
    seat = {
        "role_type": "footman", "engine": ft_eng, "model": body.model,
        "effort": body.effort, "permission_mode": "acceptEdits",
        "cwd": ft_cwd, "pane_id": new_pid,
    }
    seats[f"{ws_label}/{label}"] = seat
    save_seats(seats)
    if ft_eng == "tao":
        await _spawn(new_pid, seat, label)
    audit("workspace.footman", new_pid, {"ws": ws_label, "label": label})
    get_snapshot(force=True)
    return {"ok": True, "pane_id": new_pid, "label": label, "seat_key": f"{ws_label}/{label}"}


def _nat_key(s: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s or "")]


@app.get("/api/workspaces/{ws_id}/feed")
def api_workspace_feed(ws_id: str, limit: int = 100, include_captain: int = 0):
    """团队群聊时间线：全队纯人话（user/assistant），按真实时间升序合并。

    每席严格按其 agent_session_value 读 JSONL（绝不串旧会话），彻底剔除
    tool/thinking；kind 按席位角色与消息方向归类；members 附工作态 live_activity。
    v0.5.2：team 空间默认仅归集战队内部协同流——只采集 footman 席消息
    （user→dispatch_to_footman，assistant→footman_reply，附 captain_label），
    严禁把队长席的 human_to_captain / captain_reply 混入默认返回；
    include_captain=1 或非 team 空间回落原有全量行为；members 仍返回全队成员。
    """
    snap = norm_snapshot(get_snapshot())
    ws = next((w for w in snap.get("workspaces", []) if w.get("workspace_id") == ws_id), None)
    if ws is None:
        raise HTTPException(status_code=404, detail=f"workspace 不存在: {ws_id}")
    wl = ws.get("label") or ""
    rank = {"captain": 0, "footman": 1}
    ps = [p for p in snap.get("panes", []) if p.get("ws_label") == wl]
    ps.sort(key=lambda p: (rank.get(p.get("role_type") or "", 2), _nat_key(p.get("label") or "")))
    team_ws = (ws.get("ws_type") or "") == "team"
    collect_captain_too = bool(include_captain) or not team_ws  # v0.5.2：team 默认仅 footman 协同流
    captain_label = next(
        (p.get("label") or "" for p in ps if (p.get("role_type") or "") == "captain"), ""
    )
    items: list[dict] = []
    members: list[dict] = []
    for p in ps:
        live = ""
        msgs: list[dict] = []
        engine = p.get("engine")
        if engine in ("claude", "tao"):
            t = None
            try:
                if engine == "tao":
                    # Shared cwd is not an identity. Never guess another member's file.
                    anchor = _tao_argv_session_file(p["pane_id"])
                    if anchor:
                        t = tr.build({"engine": engine, "tao_session_file": anchor,
                                      "tao_not_before": _tao_not_before(p["pane_id"])})
                elif p.get("agent_session_value"):
                    t = tr.build({"agent_session": p["agent_session_value"],
                                  "engine": engine, "cwd": p.get("cwd")})
            except Exception:  # noqa: BLE001
                t = None
            if t:
                msgs = tr.clean_messages(t.get("messages") or [])
                live = (t.get("telemetry") or {}).get("live_activity") or ""
        working = p.get("agent_status") == "working"
        members.append({
            "pane_id": p.get("pane_id"),
            "label": p.get("label"),
            "role_type": p.get("role_type") or "",
            "agent_status": p.get("agent_status") or "unknown",
            "live_activity": live if working else "",
        })
        rt = p.get("role_type") or ""
        if not collect_captain_too and rt != "footman":
            continue  # v0.5.2：队长/其他席消息不入默认协同流（members 已收全队）
        for m in msgs:
            role = m.get("role")
            if rt == "captain":
                kind = "human_to_captain" if role == "user" else "captain_reply"
            elif rt == "footman":
                kind = "dispatch_to_footman" if role == "user" else "footman_reply"
            else:
                kind = "human_to_agent" if role == "user" else "agent_reply"
            items.append({
                "ts_raw": m.get("ts_raw") or "",
                "ts_text": m.get("ts_text") or "",
                "pane_id": p.get("pane_id"),
                "label": p.get("label"),
                "role_type": rt,
                "role": role,
                "kind": kind,
                "captain_label": captain_label,
                "text": m.get("text") or "",
            })
    items.sort(key=lambda x: (x.get("ts_raw") or "", x.get("pane_id") or ""))
    limit = max(1, min(limit, 400))
    items = items[-limit:]
    return {
        "ok": True,
        "workspace_id": ws_id,
        "ws_label": wl,
        "members": members,
        "items": items,
    }


@app.post("/api/tabs")
async def api_tab_create(body: TabBody):
    tab_id = hc.create_tab(body.workspace_id, body.label, cwd=body.cwd or None)
    audit("tab.create", detail={"workspace_id": body.workspace_id, "label": body.label})
    get_snapshot(force=True)
    return {"ok": True, "tab_id": tab_id}


# ---------------------------------------------------------------- 工单板

def _workorder_access(request: Request) -> dict:
    # Shared installations leave TAO_WEB_SEAT unset. Login only proves access to the
    # instance, not a personal identity. Even loopback and auth-off must stay read-only.
    if not auth.auth_required() or not auth.check_token(request.cookies.get(auth.COOKIE_NAME)):
        return {}
    return team_orders.access(os.environ.get("TAO_WEB_SEAT", ""))


@app.get("/api/workorders")
def api_workorders(request: Request, workspace_id: str = "", status: str = ""):
    web = _workorder_access(request)
    native = [w for w in team_orders.board(web.get("seat", "")) if (not workspace_id or w["workspace_id"] == workspace_id)
              and (not status or w["status"] == status)]
    old = [dict(w, native=False, actions=[]) for w in wo.list_orders(workspace_id or None, status or None)]
    return {"workorders": native[::-1] + old, "web": web}


def _workorder_write(request: Request, body: WorkorderBody | WorkorderPatch):
    web = _workorder_access(request)
    if not web:
        raise HTTPException(status_code=403, detail="没有已授权的固定代理席，工单只读")
    try:
        if isinstance(body, WorkorderBody):
            if not body.dispatch:
                raise PermissionError("仅可创建原生工单")
            w = team_orders.assign(body, web)
            audit("workorder.create", w["to_pane_id"], {"id": w["id"], "actor": web["seat"], "mode": body.mode})
        else:
            w = team_orders.decide(body, web)
            audit("workorder.update", detail={"id": body.id, "actor": web["seat"], "round": body.round,
                                               "action": body.action or body.status, "status": w["status"]})
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except (subprocess.TimeoutExpired, OSError):
        raise HTTPException(status_code=503, detail="未确认工单写入结果，请刷新核对，不要重复提交")
    return {"ok": True, "workorder": w}


@app.post("/api/workorders")
async def api_workorder_create(request: Request, body: WorkorderBody):
    result = await asyncio.to_thread(_workorder_write, request, body)
    # Never wake on a rejected route or a failed Think check. Once committed, return the
    # order even if the seat cannot be woken, so the client does not duplicate it.
    if body.mode == "assign":
        target = result["workorder"]["to_pane_id"]
        try:
            if not target or target != body.to_pane_id:
                raise HTTPException(status_code=409)
            await _ensure_awake(pane_meta(target))
        except (HTTPException, OSError, RuntimeError, subprocess.SubprocessError):
            result["warning"] = "工单已登记，但未确认执行席就绪，请核对工位，不要重复派单"
    return result


@app.patch("/api/workorders")
def api_workorder_patch(request: Request, body: WorkorderPatch):
    return _workorder_write(request, body)


# ---------------------------------------------------------------- 技能货架

class ToggleBody(BaseModel):
    enabled: bool


class BulkBody(BaseModel):
    mode: str  # enable_all | portable_only | disable_host_only


@app.get("/api/skills")
def api_skills():
    ss = sk.scan_skills()
    return {
        "skills": ss,
        "total": len(ss),
        "enabled": sum(1 for s in ss if s["enabled"]),
        "agents": sk.agents_list(),
    }


@app.post("/api/skills/{skill_id}/toggle")
def api_skill_toggle(skill_id: str, body: ToggleBody):
    if not (Path("/opt/ucc-ro/skills") / skill_id).is_dir():
        raise HTTPException(status_code=404, detail=f"技能不存在: {skill_id}")
    sk.set_enabled(skill_id, body.enabled)
    audit("skill.toggle", detail={"skill": skill_id, "enabled": body.enabled})
    return {"ok": True, "skill": skill_id, "enabled": body.enabled}


@app.post("/api/skills/bulk")
def api_skills_bulk(body: BulkBody):
    try:
        r = sk.bulk(body.mode)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("skills.bulk", detail=r)
    get_snapshot(force=True)
    return {"ok": True, **r}


@app.post("/api/sandbox/reset")
async def api_sandbox_reset():
    p = await asyncio.to_thread(
        subprocess.run,
        ["python3", str(APP_DIR / "scripts" / "seed_sandbox.py")],
        capture_output=True,
        text=True,
        timeout=180,
    )
    audit("sandbox.reset", detail={"rc": p.returncode})
    if p.returncode != 0:
        raise HTTPException(status_code=500, detail=(p.stderr or p.stdout)[-500:])
    get_snapshot(force=True)
    return {"ok": True, "detail": p.stdout.strip()[-500:]}


@app.get("/api/packs")
def api_packs():
    return {"packs": pk.list_packs()}


@app.get("/api/packs/{pack_id}")
def api_pack(pack_id: str):
    data = pk.get_pack(pack_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"pack 不存在: {pack_id}")
    return data


def _ui_pack_ids():
    return [p.get("id") for p in pk.list_packs()]


@app.get("/api/ui-config")   # v0.25.0：界面配置（README 四十.5）；门禁由 auth_gate 中间件统一管
def api_ui_config_get():
    return uic.load(_ui_pack_ids())


@app.put("/api/ui-config")
async def api_ui_config_put(request: Request):
    body = await request.body()
    if len(body) > uic.MAX_BYTES:
        raise HTTPException(status_code=413, detail="配置文件太大（上限 4 MB）")
    try:
        data = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="这不是一个 JSON 文件")
    try:
        return uic.save(data, _ui_pack_ids())
    except uic.ConfigError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------------------------------------------------------------- v0.6 同步到桌面

class SyncDeviceBody(BaseModel):
    device_id: str
    name: str = ""


@app.get("/api/sync/status")
def api_sync_status():
    return sy.get_status()


@app.post("/api/sync/devices")
def api_sync_add(body: SyncDeviceBody):
    try:
        r = sy.add_device(body.device_id, body.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except sy.SyncError as e:
        raise HTTPException(status_code=502, detail=str(e))
    audit("sync.add", detail={"device_id": body.device_id, "name": (body.name or "")[:50]})
    return r


@app.post("/api/sync/accept")
def api_sync_accept(body: SyncDeviceBody):
    try:
        r = sy.accept_device(body.device_id)
    except sy.SyncNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except sy.SyncError as e:
        raise HTTPException(status_code=502, detail=str(e))
    audit("sync.accept", detail={"device_id": body.device_id})
    return r


@app.delete("/api/sync/devices/{device_id}")
def api_sync_remove(device_id: str):
    try:
        r = sy.remove_device(device_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except sy.SyncError as e:
        raise HTTPException(status_code=502, detail=str(e))
    audit("sync.remove", detail={"device_id": device_id})
    return r


@app.get("/api/sync/qr.svg")
def api_sync_qr(text: str = ""):
    try:
        svg = qrmod.qr_svg(text)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return Response(content=svg, media_type="image/svg+xml")


# ---------------------------------------------------------------- v0.8 挂载到桌面

class MountTokenBody(BaseModel):
    device_name: str
    ttl_s: int | None = None


def _mount_url(request: Request, host: str | None = None) -> str:
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    h = host or request.headers.get("host") or f"127.0.0.1:8410"
    return f"{scheme}://{h}"


@app.post("/api/mount/tokens")
def api_mount_create(body: MountTokenBody, request: Request):
    r = wd.create_mount_token(body.device_name, body.ttl_s)
    ip = request.client.host if request.client else "?"
    audit("mount.token_create", detail={"tid": r["tid"], "name": r["name"], "ip": ip})
    return {
        "token": r["token"],          # 明文只在本次响应出现一次
        "tid": r["tid"],
        "exp": r["exp"],
        "name": r["name"],
        "mount_url": f"{_mount_url(request)}/dav/{r['token']}",
    }


@app.get("/api/mount/tokens")
def api_mount_list():
    return {"tokens": wd.list_tokens()}


@app.delete("/api/mount/tokens/{tid}")
def api_mount_revoke(tid: str, request: Request):
    if not wd.revoke_token(tid):
        raise HTTPException(status_code=404, detail="tid 不存在")
    ip = request.client.host if request.client else "?"
    audit("mount.token_revoke", detail={"tid": tid, "ip": ip})
    return {"ok": True, "revoked": tid}


@app.get("/api/mount/instructions")
def api_mount_instructions(request: Request, token: str = "", host: str = ""):
    if not token:
        raise HTTPException(status_code=400, detail="缺 token")
    url = f"{_mount_url(request, host or None)}/dav/{token}"
    return {"mount_url": url, "platforms": wd.build_instructions(url)}


# ---------------------------------------------------------------- v0.8.1 安装包一键下载

def _load_installers_manifest() -> list:
    path = INSTALLERS_DIR / "manifest.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


@app.get("/api/mount/installers")
def api_mount_installers_list():
    items = []
    for m in _load_installers_manifest():
        path = INSTALLERS_DIR / m["filename"]
        ready = path.is_file() and path.stat().st_size == m.get("size")
        items.append({
            "id": m.get("id"),
            "name": m.get("name"),
            "version": m.get("version"),
            "filename": m.get("filename"),
            "size": m.get("size"),
            "size_text": m.get("size_text"),
            "sha256": m.get("sha256"),
            "note": m.get("note"),
            "ready": ready,
            "download_url": "/api/mount/installers/" + m.get("filename", ""),
        })
    return {"installers": items}


@app.get("/api/mount/installers/{filename}")
def api_mount_installer_download(filename: str, request: Request):
    # 三道校验：字符白名单 → manifest 白名单 → 路径解析不出目录
    if not re.fullmatch(r"[A-Za-z0-9._-]+", filename):
        raise HTTPException(status_code=404, detail="not found")
    if filename not in {m.get("filename") for m in _load_installers_manifest()}:
        raise HTTPException(status_code=404, detail="not found")
    path = INSTALLERS_DIR / filename
    try:
        ok = path.resolve().is_relative_to(INSTALLERS_DIR.resolve()) and path.resolve().is_file()
    except OSError:
        ok = False
    if not ok:
        raise HTTPException(status_code=404, detail="not found")
    ip = request.client.host if request.client else "?"
    audit("mount.installer_download", detail={"filename": filename, "ip": ip})
    return FileResponse(path, filename=filename, media_type="application/octet-stream")


# ---------------------------------------------------------------- v0.8.2 一键挂载 .bat 下载

# v0.24（README 三十八.1.3）：挂载脚本里提权运行 msiexec 用的 PowerShell 片段。
# 走 -EncodedCommand（UTF-16 的 Base64）下发、路径走环境变量，避开批处理的引号坑。
# 返回码＝msiexec 的返回码；用户取消权限确认（RunAs 被拒）＝1223。
_WINFSP_PS = (
    "try { $p = Start-Process -FilePath msiexec.exe "
    "-ArgumentList @('/i', ('\"' + $env:WINFSP_MSI + '\"'), '/l*v', ('\"' + $env:WINFSP_LOG + '\"')) "
    "-Verb RunAs -Wait -PassThru; exit $p.ExitCode } catch { exit 1223 }"
)


def _winfsp_installer() -> dict:
    """清单里的 WinFsp 条目（文件名、字节数、sha256）；清单缺了回空表."""
    for m in _load_installers_manifest():
        if m.get("id") == "winfsp":
            return m
    return {}


def _build_mount_bat(mount_url: str) -> bytes:
    """生成 Windows 一键挂载批处理：纯 UTF-8 无 BOM、CRLF 换行，专为小白避坑。

    v0.24（README 三十八.1.3）：缺 WinFsp 时脚本自己找安装包、校验、提权安装、再核一遍，
    把返回码与日志路径留在窗口里。
    """
    base = mount_url.split("/dav/", 1)[0]
    m = _winfsp_installer()
    name = m.get("filename") or ""
    sha = (m.get("sha256") or "").lower()
    ps64 = base64.b64encode(_WINFSP_PS.encode("utf-16-le")).decode("ascii")
    lines = [
        "@echo off",
        "setlocal enabledelayedexpansion",
        "chcp 65001 >nul",
        "title Tao AI工作区 - 临时挂载",
        "",
        "rem WinFsp 安装包（挂盘要用的小组件）；文件名与 sha256 由工作台从清单里写在这里",
        'set "WINFSP_NAME=' + name + '"',
        'set "WINFSP_URL=' + base + '/api/mount/installers/' + name + '"',
        'set "WINFSP_SHA=' + sha + '"',
        'set "WINFSP_LOG=%TEMP%\\winfsp-install.log"',
        'set "WINFSP_PS=' + ps64 + '"',
        "",
        "rem ===== 1. 检测 WinFsp（没装就自动装，装完再核一遍）=====",
        'set "WINFSP_DLL="',
        'set "WINFSP_FRESH="',
        "call :find_winfsp",
        "if not defined WINFSP_DLL (",
        "  echo [提示] 这台电脑还没有 WinFsp（挂盘要用的小组件），接下来自动安装。",
        "  call :install_winfsp",
        '  set "WINFSP_FRESH=1"',
        '  set "WINFSP_DLL="',
        "  call :find_winfsp",
        ")",
        "if not defined WINFSP_DLL (",
        "  echo [缺少依赖] WinFsp 没装上，没法继续挂载。",
        "  echo 安装日志：%WINFSP_LOG%（没有这个文件＝安装程序根本没起来；请把它发给维护者）",
        "  echo 手动办法：在本页面「安装包一键下载」处下载 WinFsp 安装包，右键选「安装」，装完重新运行本脚本。",
        "  pause & exit /b 1",
        ")",
        "echo WinFsp：已安装（%WINFSP_DLL%）",
        "if defined WINFSP_FRESH echo 刚装好的 WinFsp 如果接下来挂不上，重启电脑一次再运行本脚本。",
        "",
        "rem ===== 2. 四级自动查找 rclone.exe =====",
        'set "RCLONE="',
        'if exist "%~dp0rclone.exe" set "RCLONE=%~dp0rclone.exe"',
        'if not defined RCLONE for /d %%D in ("%~dp0rclone*") do if exist "%%D\\rclone.exe" set "RCLONE=%%D\\rclone.exe"',
        'if not defined RCLONE if exist ".\\rclone.exe" set "RCLONE=.\\rclone.exe"',
        'if not defined RCLONE for /f "delims=" %%P in (\'where rclone 2^>nul\') do if not defined RCLONE set "RCLONE=%%P"',
        "if not defined RCLONE (",
        "  echo [缺少依赖] 没找到 rclone.exe。请把 rclone 压缩包解压到本脚本同一个文件夹（如「下载」目录），再双击本脚本。",
        "  pause & exit /b 1",
        ")",
        "",
        "rem ===== 3. 选第一个空闲盘符（X W V U Z Y）=====",
        'set "DRIVE="',
        'for %%L in (X W V U Z Y) do if not defined DRIVE if not exist %%L:\\ set "DRIVE=%%L"',
        "if not defined DRIVE (",
        "  echo [错误] X、W、V、U、Z、Y 盘符都已被占用，无法挂载。请先断开一个盘符后重试。",
        "  pause & exit /b 1",
        ")",
        "",
        "rem ===== 4. 配置独立临时 remote（不碰你已有的 rclone 配置）=====",
        '"%RCLONE%" config create studio_tmp webdav url="' + mount_url + '" vendor=other pacer_min_sleep=0 >nul',
        "",
        "rem ===== 5. 后台探测：挂载成功后 1 秒内自动弹出盘符窗口 =====",
        'start "" /min cmd /c "for /l %%i in (1,1,15) do (if exist !DRIVE!:\\ (explorer !DRIVE!:\\ & exit) else timeout /t 1 /nobreak >nul)"',
        "",
        "echo ============================================================",
        "echo   已启动挂载到 !DRIVE!:（AI工作区）",
        "echo   最小化本窗口即可正常使用；",
        "echo   关闭本窗口或按 Ctrl+C 立即卸载断开，本地零缓存。",
        "echo ============================================================",
        "",
        '"%RCLONE%" mount studio_tmp: !DRIVE!: --vfs-cache-mode off --network-mode --volname "AI工作区" --dir-cache-time 5s --poll-interval 0',
        "",
        "rem ===== 6. 退出后清理临时 remote =====",
        '"%RCLONE%" config delete studio_tmp >nul 2>&1',
        "pause",
        "exit /b 0",
        "",
        ":find_winfsp",
        'if exist "%ProgramFiles(x86)%\\WinFsp\\bin\\winfsp-x64.dll" set "WINFSP_DLL=%ProgramFiles(x86)%\\WinFsp\\bin\\winfsp-x64.dll"',
        'if exist "%ProgramFiles%\\WinFsp\\bin\\winfsp-x64.dll" set "WINFSP_DLL=%ProgramFiles%\\WinFsp\\bin\\winfsp-x64.dll"',
        "exit /b 0",
        "",
        ":install_winfsp",
        "rem 1）找安装包：脚本同目录 → 「下载」文件夹 → 用系统自带的 curl 从工作台自己下载",
        'set "WINFSP_MSI="',
        'if exist "%~dp0%WINFSP_NAME%" set "WINFSP_MSI=%~dp0%WINFSP_NAME%"',
        'if not defined WINFSP_MSI if exist "%USERPROFILE%\\Downloads\\%WINFSP_NAME%" set "WINFSP_MSI=%USERPROFILE%\\Downloads\\%WINFSP_NAME%"',
        "if not defined WINFSP_MSI (",
        "  where curl >nul 2>nul",
        "  if errorlevel 1 (",
        "    echo [错误] 这台电脑没有自带 curl，没法自动下载 WinFsp 安装包。",
        "    echo 请在本页面「安装包一键下载」处下载，放到本脚本同一个文件夹，再重新运行本脚本。",
        "    exit /b 1",
        "  )",
        "  echo 正在下载 WinFsp 安装包（约 2 MB）…",
        '  curl -fL --retry 2 --connect-timeout 5 -o "%TEMP%\\%WINFSP_NAME%" "%WINFSP_URL%"',
        "  if errorlevel 1 (",
        "    echo [错误] 下载失败。请在本页面「安装包一键下载」处下载，放到本脚本同一个文件夹，再重新运行本脚本。",
        "    exit /b 1",
        "  )",
        '  set "WINFSP_MSI=%TEMP%\\%WINFSP_NAME%"',
        ")",
        "rem 2）校验：现算 sha256 对工作台写进来的值，不符不装",
        'set "WINFSP_GOT="',
        'for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath $env:WINFSP_MSI).Hash.ToLower()"`) do set "WINFSP_GOT=%%H"',
        'if /i not "%WINFSP_GOT%"=="%WINFSP_SHA%" (',
        "  echo [错误] WinFsp 安装包校验不符（文件不完整或不对），不敢安装。",
        "  echo 请重新下载，放到本脚本同一个文件夹，再重新运行本脚本。",
        "  exit /b 1",
        ")",
        "rem 3）提权安装（先弹权限确认，再弹安装向导），取安装程序的返回码",
        "echo 马上弹出 Windows 的权限确认，请点「是」；接着是 WinFsp 安装向导：一路点 Next，最后点 Install，装完点 Finish。",
        "powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand %WINFSP_PS%",
        'set "WINFSP_RC=%errorlevel%"',
        "echo WinFsp 安装程序返回码：%WINFSP_RC%（0＝装好；3010＝装好、要重启电脑；1223＝取消了权限确认；其他＝没装成）",
        "exit /b 0",
    ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


@app.get("/api/mount/script.bat")
def api_mount_script_bat(request: Request, token: str = "", host: str = ""):
    # 严格防批处理注入：先字符白名单，再令牌有效性
    if not re.fullmatch(r"[A-Za-z0-9._-]+", token or ""):
        raise HTTPException(status_code=400, detail="token 格式非法")
    rec = wd.check_mount_token(token)
    if rec is None:
        raise HTTPException(status_code=403, detail="挂载令牌无效、已过期或已吊销")
    h = (host or request.headers.get("host") or "").strip()
    # 拒绝任何 & | ; < > ^ % ! " ' 空格 换行 等批处理元字符
    if not re.fullmatch(r"[A-Za-z0-9.\-:]+", h):
        raise HTTPException(status_code=400, detail="host 非法")
    scheme = request.url.scheme if request.url.scheme in ("http", "https") else "http"
    content = _build_mount_bat(f"{scheme}://{h}/dav/{token}")
    ip = request.client.host if request.client else "?"
    audit("mount.script_download", detail={"tid": rec.get("tid", ""), "ip": ip})  # 绝不记 token 明文
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="mount-ai-workspace.bat"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------- v0.11 飞书通道 REST
# 全部受门禁；本机内部调用走 auth_gate 回环旁路。503=通道停用（凭据缺失）。

def _feishu_or_503() -> None:
    if not fs.enabled():
        raise HTTPException(status_code=503, detail="飞书通道停用（凭据缺失）")


class FeishuConfigBody(BaseModel):
    duty_ws: str | None = None
    duty_label: str | None = None
    public_base_url: str | None = None
    notify_blocked: bool | None = None


class FeishuSendBody(BaseModel):
    text: str


class FeishuSendFileBody(BaseModel):
    path: str
    caption: str = ""


class FeishuAskBody(BaseModel):
    question: str
    options: list[str]
    timeout_s: int = 600
    pane_id: str = ""


@app.get("/api/feishu/status")
def api_feishu_status():
    return fs.status_snapshot()


@app.post("/api/feishu/bind-code")
def api_feishu_bind_code():
    _feishu_or_503()
    return fs.new_bind_code()


@app.delete("/api/feishu/bind")
def api_feishu_unbind():
    # v0.13.1：解绑只动配置文件，与凭据解锁解耦（未解锁也可操作）
    fs.unbind()
    return {"ok": True}


@app.post("/api/feishu/config")
def api_feishu_config(body: FeishuConfigBody):
    # v0.13.1：值班席位/网址/提醒开关只落配置文件，未解锁也可预配置
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    return fs.set_config(patch)


@app.post("/api/feishu/send")
def api_feishu_send(body: FeishuSendBody):
    _feishu_or_503()
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="text 不能为空")
    try:
        mid = fs.send_text(body.text)
    except fs.FeishuError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    return {"ok": True, "message_id": mid}


@app.post("/api/feishu/send-file")
def api_feishu_send_file(body: FeishuSendFileBody):
    _feishu_or_503()
    try:
        mid = fs.send_file(body.path, body.caption)
    except fs.FeishuError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    return {"ok": True, "message_id": mid}


@app.post("/api/feishu/ask")
def api_feishu_ask(body: FeishuAskBody):
    # 第 44 班（README 四十.15.5）：飞书没配不再 503——照常登记、不发卡片，网页可答
    if not body.question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    if len(body.options) < 1 or len(body.options) > 4:
        raise HTTPException(status_code=400, detail="options 须为 1~4 个")
    if body.timeout_s > 3600:
        raise HTTPException(status_code=400, detail="timeout_s 上限 3600")
    pane_id = (body.pane_id or "").strip()
    session_id = ""
    if pane_id:
        try:
            session_id = str(pane_meta(pane_id).get("agent_session_value") or "")
        except HTTPException:
            session_id = ""   # 格不在了：照常登记，会话号留空
    try:
        rec = fs.create_ask(body.question, body.options, body.timeout_s, pane_id=pane_id)
    except fs.FeishuError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None
    rec["pane_id"] = pane_id
    rec["session_id"] = session_id
    return rec


@app.get("/api/feishu/ask/{ask_id}")
def api_feishu_ask_get(ask_id: str):
    rec = fs.ask_snapshot(ask_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"ask 不存在: {ask_id}")
    return rec


class FeishuAskAnswerBody(BaseModel):
    opt: str


@app.post("/api/feishu/ask/{ask_id}/answer")
def api_feishu_ask_answer(ask_id: str, body: FeishuAskAnswerBody):
    """第 44 班（README 四十.15.5）：网页作答（登录着的人就是主人，不走飞书绑定）。"""
    try:
        return fs.answer_from_web(ask_id, body.opt)
    except fs.FeishuError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None


# ---------------------------------------------------------------- v0.13 凭据保险箱 REST
# 全部受门禁；passphrase 只进内存，不落日志、审计与任何文件。

class SecretsUnlockBody(BaseModel):
    passphrase: str


@app.get("/api/secrets/status")
def api_secrets_status():
    return sec.status()


@app.post("/api/secrets/unlock")
def api_secrets_unlock(body: SecretsUnlockBody):
    if sec.lock_remaining() > 0:
        rem = sec.lock_remaining()
        raise HTTPException(status_code=429, detail=f"失败次数过多，请 {rem} 秒后再试")
    try:
        st = sec.unlock(body.passphrase, fs)
    except sec.SecretsError as e:
        code = {"rate_limited": 429, "unconfigured": 409, "already_unlocked": 409,
                "already_configured": 409, "bad_passphrase": 403, "crypto": 500}.get(e.status, 500)
        audit("secrets.unlock_fail", detail={"reason": e.status})
        raise HTTPException(status_code=code, detail=e.detail) from None
    audit("secrets.unlock_ok")
    llm_launcher.on_vault_state_change()   # v0.21：解锁后自动复验启动器（后台探测，不阻塞回包）
    return st


@app.post("/api/secrets/lock")
def api_secrets_lock():
    st = sec.lock(fs)
    audit("secrets.lock")
    llm_launcher.on_vault_state_change()   # v0.21：上锁后启动器状态回 locked
    return st


# ---------------------------------------------------------------- v0.14 密钥库（Vault）REST
# README 第二十六节 3 小节：向导后端。全部受登录门禁（auth_gate 中间件统一拦）；
# 口令与 Secret 只进内存请求体，不落日志、审计与任何文件；test-creds 不落盘。

class VaultTestCredsBody(BaseModel):
    app_id: str
    app_secret: str


class VaultSetupBody(BaseModel):
    app_id: str
    app_secret: str
    passphrase: str


class VaultResetBody(BaseModel):
    passphrase: str


# v0.14 补做 F1：bad_passphrase 一律 403——401 只留给登录门禁（前端只把
# 「门禁开着且响应体 unauthorized」的 401 当会话失效弹登录卡，业务 401 只出提示）。
_VAULT_ERR_CODE = {"rate_limited": 429, "unconfigured": 409,
                   "already_unlocked": 409, "already_configured": 409,
                   "bad_passphrase": 403, "bad_params": 400, "crypto": 500}


@app.get("/api/vault/status")
def api_vault_status():
    return {
        "state": sec.state(),
        "format": sec.key_format(),
        "feishu_enabled": fs.enabled(),
        "attempts": sec.status().get("passphrase_wrong_attempts", 0),
        "lock_remaining_s": sec.lock_remaining(),
    }


@app.post("/api/vault/test-creds")
def api_vault_test_creds(body: VaultTestCredsBody):
    r = fs.probe_credentials(body.app_id.strip(), body.app_secret)
    audit("vault.test_creds", detail={"ok": r["ok"], "code": r["code"]})
    return r


@app.post("/api/vault/setup")
def api_vault_setup(body: VaultSetupBody):
    try:
        st = sec.setup(body.app_id.strip(), body.app_secret, body.passphrase, fs)
    except sec.SecretsError as e:
        audit("vault.setup_fail", detail={"reason": e.status})
        raise HTTPException(status_code=_VAULT_ERR_CODE.get(e.status, 500),
                            detail=e.detail) from None
    audit("vault.setup_ok")
    llm_launcher.on_vault_state_change()   # v0.21：首次设置成功后自动复验启动器
    return {"ok": True, "secrets_state": st.get("state"),
            "feishu_enabled": fs.enabled(), "format": st.get("format"),
            "launcher_imported": bool(st.get("launcher_imported"))}


@app.post("/api/vault/reset")
def api_vault_reset(body: VaultResetBody):
    try:
        st = sec.reset(body.passphrase, fs)
    except sec.SecretsError as e:
        audit("vault.reset_fail", detail={"reason": e.status})
        raise HTTPException(status_code=_VAULT_ERR_CODE.get(e.status, 500),
                            detail=e.detail) from None
    audit("vault.reset_ok")
    llm_launcher.on_vault_state_change()   # v0.21：重置后启动器状态回 unconfigured
    return {"ok": True, "secrets_state": st.get("state"),
            "feishu_enabled": fs.enabled(), "format": st.get("format")}


# ---------------------------------------------------------------- v0.15 密钥代码表（Vault Refs）REST
# README 第二十七节 3 小节（本班只做取用四接口；redact 系列归第 22 班）。
# 全部受登录门禁（auth_gate 统一拦，容器内席位走本机回环旁路）；
# 审计只记名字与结果，不记真值；错误码纪律：401 只留给登录门禁。

class VaultRefBody(BaseModel):
    name: str
    value: str
    note: str | None = None


class VaultResolveBody(BaseModel):
    name: str


_VAULT_REFS_ERR_CODE = {"unconfigured": 409, "locked": 423, "not_found": 404,
                        "bad_params": 400, "builtin_protected": 403}


def _refs_http_error(e: sec.SecretsError, op: str, name: str = "") -> None:
    """代码表接口统一错误映射：locked 回 423+reason，其余按 _VAULT_REFS_ERR_CODE."""
    detail = e.detail
    if e.status == "locked":
        detail = {"reason": "locked", "hint": "请主人在网页解锁保险箱"}
    d: dict = {"reason": e.status}
    if name:
        d["name"] = name
    audit(f"vault.{op}_fail", detail=d)
    raise HTTPException(status_code=_VAULT_REFS_ERR_CODE.get(e.status, 500),
                        detail=detail) from None


@app.get("/api/vault/refs")
def api_vault_refs_list():
    try:
        refs = sec.refs_list()
    except sec.SecretsError as e:
        _refs_http_error(e, "refs_list")
    audit("vault.refs_list", detail={"count": len(refs)})
    return {"refs": refs}


@app.post("/api/vault/refs")
def api_vault_ref_set(body: VaultRefBody):
    name = body.name.strip()
    try:
        r = sec.ref_set(name, body.value, body.note)
    except sec.SecretsError as e:
        _refs_http_error(e, "ref_set", name=name)
    audit("vault.ref_set", detail={"name": name, "builtin": r.get("builtin", False)})
    return r


@app.delete("/api/vault/refs/{name}")
def api_vault_ref_delete(name: str):
    name = name.strip()
    try:
        r = sec.ref_delete(name)
    except sec.SecretsError as e:
        _refs_http_error(e, "ref_delete", name=name)
    audit("vault.ref_delete", detail={"name": name})
    return r


class VaultRefNoteBody(BaseModel):
    note: str | None = None


@app.patch("/api/vault/refs/{name}/note")
def api_vault_ref_note(name: str, body: VaultRefNoteBody):
    """只改备注不动真值（网页面板「编辑备注」；前端从不保存真值，不能要求重填）：
    内存里 resolve 原值后走同一个 ref_set 原样落盘，真值不出后端、不进任何回包."""
    name = name.strip()
    try:
        value = sec.resolve(name)
        r = sec.ref_set(name, value, body.note)
    except sec.SecretsError as e:
        _refs_http_error(e, "ref_note", name=name)
    audit("vault.ref_note", detail={"name": name})
    return r


@app.post("/api/vault/resolve")
def api_vault_resolve(body: VaultResolveBody):
    name = body.name.strip()
    try:
        value = sec.resolve(name)
    except sec.SecretsError as e:
        _refs_http_error(e, "resolve", name=name)
    audit("vault.resolve_ok", detail={"name": name})
    return {"ok": True, "name": name, "value": value}


# ---------------------------------------------------------------- v0.21 首页「启动器」REST
# README 三十四.5：贴密钥／选模型／实测亮灯；真值只进保险箱，回包、日志与审计
# 一律不含密钥（审计只记 model／base_url／key_len／ok）。全部受登录门禁；v0.23 起保险箱没配置时先落启动器临时文件（见 backend/secrets.py），建保险箱时搬进去

class LlmLauncherBody(BaseModel):
    api_key: str
    base_url: str
    model: str


@app.get("/api/llm")
def api_llm_status():
    llm_launcher.ensure_probe()   # 已登记但还没有探测结果时兜底起一次（避免 checking 卡住）
    st = llm_launcher.status()
    st["presets"] = [dict(p, models=list(p["models"])) for p in llm_launcher.PRESETS]   # 第 50 班（四十.33.1）：五家可直连＋两灰卡全量下发；presets[0] 仍为智谱
    return st


@app.post("/api/llm")
def api_llm_save(body: LlmLauncherBody):
    # v0.23（ZT 2026-12-07 定：接入 API 在前、保险箱在后）：保险箱没配置也放行——
    # 三条登记由 secrets.ref_set 落到启动器临时文件；只有「已配置但上锁」才拦。
    if sec.state() == "locked":
        audit("llm.save_fail", detail={"reason": "locked"})
        raise HTTPException(status_code=423, detail={
            "reason": "locked",
            "hint": "保险箱已上锁，密钥没存上：请先在顶栏「🔑 密钥库」里输入保险箱口令解锁，再回来保存"})
    try:
        llm_launcher.save(body.api_key, body.base_url, body.model)
    except ValueError as e:
        audit("llm.save_fail", detail={"reason": "bad_params"})
        raise HTTPException(status_code=400, detail=str(e)) from None
    except sec.SecretsError as e:
        audit("llm.save_fail", detail={"reason": e.status})
        raise HTTPException(status_code=_VAULT_REFS_ERR_CODE.get(e.status, 500),
                            detail=e.detail) from None
    restarted, busy = 0, 0
    relaunch_failed: list = []
    st = llm_launcher.status()
    if st.get("ready") and st.get("source") == "launcher":
        rel = restart_idle_engine_seats()
        restarted, busy = rel[0], rel[1]   # v0.24：第三项是没起来的席位清单（旧打桩只回两项也认）
        relaunch_failed = list(rel[2]) if len(rel) > 2 else []
    audit("llm.save_ok", detail={"model": body.model.strip(), "base_url": body.base_url.strip(),
                                 "key_len": len(body.api_key.strip()), "ok": bool(st.get("ready"))})
    st["restarted"] = restarted
    st["busy"] = busy
    st["relaunch_failed"] = relaunch_failed
    return st


@app.post("/api/llm/test")
def api_llm_test():
    """重新探测一次（不重新保存），回 probe() 结果加 status()。"""
    r = llm_launcher.probe()
    r["status"] = llm_launcher.status()
    audit("llm.test", detail={"ok": bool(r.get("ok"))})
    return r


# ---------------------------------------------------------------- 网络与代理（J 2026-12-24 批首班）
# 全部受登录门禁（auth_gate 统一拦）；订阅 URL／内容真值不进任何回包、日志与审计；
# 审计只记模式、主机:端口、节点数这类非敏感摘要。

class NetworkBody(BaseModel):
    mode: str
    reuse_host: str = ""
    reuse_port: int = 0
    reuse_confirmed: bool = False
    mihomo_bin: str = ""
    select_node: str = ""
    routing_foreign: str = "proxy"
    routing_cn: str = "direct"
    routing_unknown: str = "direct"
    overrides: dict[str, str] = {}
    update_interval_hours: int = 0


class NetworkSubBody(BaseModel):
    input: str = ""       # https URL 或 clash://／clash-verge:// 深链
    yaml_text: str = ""   # 或直接贴 YAML 文件内容


class NetworkProxyTestBody(BaseModel):
    host: str
    port: int


@app.get("/api/network")
def api_network_get():
    return npx.overview()


@app.put("/api/network")
def api_network_put(body: NetworkBody):
    cfg = npx.load_config()
    old_mode = cfg["mode"]
    cfg["mode"] = body.mode.strip()
    cfg["reuse"] = {"host": body.reuse_host.strip(), "port": int(body.reuse_port or 0),
                    "confirmed": bool(body.reuse_confirmed)}
    cfg["mihomo"]["bin"] = body.mihomo_bin.strip()
    cfg["mihomo"]["select_node"] = body.select_node.strip()
    cfg["routing"] = {"foreign": body.routing_foreign.strip() or "proxy",
                      "cn": body.routing_cn.strip() or "direct",
                      "unknown": body.routing_unknown.strip() or "direct"}
    cfg["overrides"] = dict(body.overrides or {})
    cfg["sub"]["update_interval_hours"] = max(0, min(168, int(body.update_interval_hours or 0)))
    try:
        npx.save_config(cfg)
    except npx.NetworkError as e:
        audit("network.save_fail", detail={"reason": e.status})
        raise HTTPException(status_code=400, detail=e.detail) from None
    # 模式切换出 mihomo：收掉自管子进程（保留订阅缓存，切回不重拉）
    if old_mode == "mihomo" and cfg["mode"] != "mihomo":
        try:
            npx.stop()
        except Exception:  # noqa: BLE001
            pass
    audit("network.save_ok", detail={"mode": cfg["mode"], "old_mode": old_mode,
                                     "overrides": len(cfg["overrides"])})
    return npx.overview()


@app.post("/api/network/sub")
def api_network_sub(body: NetworkSubBody):
    if not body.input.strip() and not body.yaml_text.strip():
        raise HTTPException(status_code=400, detail="订阅输入为空")
    try:
        r = npx.import_subscription(raw=body.input.strip(), yaml_text=body.yaml_text)
    except npx.NetworkError as e:
        audit("network.sub_fail", detail={"reason": e.status, "kind": "yaml" if body.yaml_text else "url"})
        code = 423 if e.status == "locked" else 400
        raise HTTPException(status_code=code, detail=e.detail) from None
    audit("network.sub_ok", detail={"node_count": r.get("node_count"),
                                    "source_kind": r.get("source_kind"),
                                    "storage": r.get("storage")})
    return r


@app.post("/api/network/sub/refresh")
def api_network_sub_refresh():
    try:
        r = npx.refresh_subscription()
    except npx.NetworkError as e:
        audit("network.sub_refresh_fail", detail={"reason": e.status})
        raise HTTPException(status_code=400, detail=e.detail + "（已沿用旧版订阅）") from None
    audit("network.sub_refresh_ok", detail={"node_count": r.get("node_count")})
    return r


@app.post("/api/network/proxy-test")
def api_network_proxy_test(body: NetworkProxyTestBody):
    """复用代理的主动检测：只检测不启用（启用要显式保存）。"""
    try:
        r = npx.test_reuse_proxy(body.host, body.port)
    except npx.NetworkError as e:
        return {"ok": False, "detail": e.detail, "latency_ms": None}
    audit("network.proxy_test", detail={"ok": bool(r.get("ok")), "port": int(body.port or 0)})
    return r


@app.post("/api/network/mihomo/start")
def api_network_mihomo_start():
    try:
        r = npx.start()
    except npx.NetworkError as e:
        audit("network.mihomo_fail", detail={"reason": e.status})
        code = 400 if e.status != "locked" else 423
        raise HTTPException(status_code=code, detail=e.detail) from None
    audit("network.mihomo_start", detail={"pid": r.get("pid"), "port": r.get("mixed_port")})
    return r


@app.post("/api/network/mihomo/stop")
def api_network_mihomo_stop():
    r = npx.stop()
    audit("network.mihomo_stop", detail={})
    return r


def _verify_seats_back(todo: list, attempt: int) -> list:
    """等这批席位的进程回来（一次快照轮询全体，不逐席干等）；回没起来的 [{pane_id, label, detail}]。
    UX20-2b1（窄补订正）：逐格只凭实时前台 pane_fg_engine 明确 tao 才算成功——herdr 快照
    （agent 字段可残留）与快照整体读不到都不绕开实时判定，一律按同一判据走；
    实时未知／其它程序／裸 shell 保留 pending 直到有界超时（RELAUNCH_VERIFY_SECONDS）。"""
    pending = list(todo)
    deadline = time.monotonic() + RELAUNCH_VERIFY_SECONDS
    while pending:
        # UX20-2b1：逐格查实时前台（复用 pane_fg_engine，不另起第二套探测器）；
        # 只有明确 tao 才从 pending 移除；快照残留 agent 与快照不可读都不作证据。
        pending = [(pid, label) for pid, label in pending
                   if pane_fg_engine(pid) != "tao"]
        if not pending or time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    return [{"pane_id": pid, "label": label,
             "detail": f"第 {attempt} 次重启后 {RELAUNCH_VERIFY_SECONDS} 秒内席位进程没有回来"}
            for pid, label in pending]


def restart_idle_engine_seats() -> tuple[int, int, list]:
    """亮灯后重启空闲 claude 席位（README 三十四.5 第 5 条，让它们带上凭据）.

    只动 engine=claude 的席位（纯终端席不在列）。空闲的、以及进程已经不在的（v0.24：以前被当成「忙」
    跳过，救不回来）都重启；有 agent 在座且不是空闲的不动、计入 busy。v0.24：重启完逐席核一遍
    「席位进程回来没有」，没回来的再试一次。回（重启数，因忙碌跳过数，没起来的席位清单）。
    """
    snap = norm_snapshot(get_snapshot(force=True))
    restarted = skipped = 0
    todo: list = []
    for p in snap.get("panes", []):
        if (p.get("engine") or "").lower() not in ("claude", "tao"):
            continue                      # 纯终端／stopped 席不在列（DEV-TAO-3：tao 席也算真引擎）
        status = p.get("agent_status") or "unknown"
        dead = (status == "unknown") and (not p.get("agent"))
        if (status != "idle") and (not dead):
            skipped += 1                  # 忙碌：不动，请稍后手动重启
            continue
        try:
            asyncio.run(_launch(p["pane_id"], force_engine=None))
            restarted += 1
            todo.append((p["pane_id"], p.get("label") or p["pane_id"]))
        except Exception:  # noqa: BLE001 — 单席失败不挡其余
            skipped += 1
    failed = _verify_seats_back(todo, 1)
    if failed:
        again = [(f["pane_id"], f["label"]) for f in failed]
        for pane_id, _label in again:
            try:
                asyncio.run(_launch(pane_id, force_engine=None))
            except Exception:  # noqa: BLE001
                pass
        failed = _verify_seats_back(again, 2)
    audit("llm.relaunch_idle", detail={"restarted": restarted, "busy_skipped": skipped,
                                       "failed": [f["pane_id"] for f in failed]})
    return restarted, skipped, failed


llm_launcher.set_on_lit(restart_idle_engine_seats)   # 亮灯回调：由未就绪变就绪时重启空闲席位


# ---------------------------------------------------------------- v0.15.1 密钥自动替换（Redact）REST
# README 第二十七节 2/3 小节：wiki 入库前强制把密钥原文换成 {{vault:名字}} 代码。
# 全部受登录门禁（auth_gate 统一拦，容器内席位走本机回环旁路）。
# 错误码纪律：401 只留给登录门禁；路径越界/文件太大/非文本一律 400。
# 审计只记文件与命中数，**不记原文**（真值不出现在日志、审计与回包里）。

class VaultRedactBody(BaseModel):
    text: str = ""


class VaultRedactFileBody(BaseModel):
    path: str = ""


class VaultRedactChangedBody(BaseModel):
    paths: list[str] | None = None


class VaultScanBody(BaseModel):
    apply: bool = False


# 错误码映射表：显式写全（漏一个就落 500）——第 21 班验收教训
_REDACT_ERR_CODE = {"bad_path": 400, "not_found": 404, "too_large": 400,
                    "not_text": 400, "locked": 423, "unconfigured": 409,
                    "bad_params": 400, "crypto": 500}


def _redact_values() -> dict[str, str] | None:
    """已登记真值表（解锁态）；未解锁／未配置回 None——此时只跑特征与键名规则."""
    try:
        refs = sec.refs_list()
    except sec.SecretsError:
        return None
    values: dict[str, str] = {}
    for r in refs:
        name = r.get("name") or ""
        if not name or not r.get("has_value"):
            continue
        try:
            values[name] = sec.resolve(name)
        except sec.SecretsError:
            continue
    return values


def _redact_http_error(e: Exception, op: str) -> None:
    status = getattr(e, "status", "crypto")
    detail = getattr(e, "detail", "") or str(e)
    audit(f"vault.{op}_fail", detail={"reason": status})
    raise HTTPException(status_code=_REDACT_ERR_CODE.get(status, 500),
                        detail=detail) from None


def _redact_text_file(path: Path, values: dict[str, str] | None,
                      receipt: bool = False) -> dict:
    """单个文件原地替换（内部共用函数；redact-file 与 redact-changed 走同一逻辑）.

    receipt=True 时，有命中的文件末尾追加一行 `<!-- vault: 已替换 N 处密钥 -->`
    ——让人在 wiki 里看得出「这行曾被替换过」，且不泄露真值。
    """
    text = path.read_text(encoding="utf-8")
    new_text, hits = vr.redact(text, values)
    changed = new_text != text
    if changed:
        if receipt and hits:
            new_text = (new_text.rstrip("\n") + "\n\n"
                        + f"<!-- vault: 已替换 {len(hits)} 处密钥 -->\n")
        tmp = path.with_name(path.name + ".redact.tmp")
        tmp.write_text(new_text, encoding="utf-8")
        tmp.replace(path)
    return {"path": str(path), "hits": hits, "changed": changed}


def _share_root() -> Path:
    return gs.GIT_ROOT.resolve()


def _check_redact_path(raw: str) -> Path:
    """路径红线：只动 /share 下、config/ 以外、≤ 2 MB 的文本文件；越界回 400."""
    if not raw or not raw.strip():
        raise HTTPException(status_code=400, detail="路径不能为空")
    p = Path(raw.strip())
    if not p.is_absolute():
        p = _share_root() / p
    try:
        real = p.resolve()
        root = _share_root()
    except OSError:
        raise HTTPException(status_code=400, detail="路径解析失败") from None
    try:
        real.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400,
                            detail=f"路径越界：只允许 {root} 下的文件") from None
    try:
        real.relative_to(root / "config")
    except ValueError:
        pass
    else:
        raise HTTPException(status_code=400, detail="保险箱目录（config/）不参与替换")
    if not real.is_file():
        raise HTTPException(status_code=404, detail=f"文件不存在: {real}")
    try:
        st = real.stat()
    except OSError:
        raise HTTPException(status_code=404, detail=f"读不了文件: {real}") from None
    if st.st_size > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件超过 2 MB 上限，不参与替换")
    try:
        head = real.read_bytes()[:8192]
    except OSError:
        raise HTTPException(status_code=404, detail=f"读不了文件: {real}") from None
    if b"\x00" in head:
        raise HTTPException(status_code=400, detail=f"不是文本文件，不参与替换: {real}")
    try:
        real.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail=f"不是 UTF-8 文本，不参与替换: {real}")
    except OSError:
        raise HTTPException(status_code=404, detail=f"读不了文件: {real}") from None
    return real


@app.post("/api/vault/redact")
def api_vault_redact(body: VaultRedactBody):
    """文本替换（幂等）：{text} → {text, hits}。未解锁也可用（只跑特征与键名规则）."""
    values = _redact_values()
    new_text, hits = vr.redact(body.text or "", values)
    audit("vault.redact", detail={"hits": len(hits)})
    return {"text": new_text, "hits": hits}


@app.post("/api/vault/redact-file")
def api_vault_redact_file(body: VaultRedactFileBody):
    """单个文件原地替换（只动 /share 下、config/ 以外、≤ 2 MB 的文本文件）."""
    path = _check_redact_path(body.path)
    values = _redact_values()
    try:
        r = _redact_text_file(path, values, receipt=True)
    except (OSError, UnicodeDecodeError) as e:
        raise HTTPException(status_code=400, detail=f"替换失败：{type(e).__name__}") from None
    audit("vault.redact_file", detail={"path": r["path"], "hits": len(r["hits"])})
    return r


def _redact_paths(paths: list[str], values: dict[str, str] | None,
                  receipt: bool = False) -> tuple[list[dict], int]:
    """逐个文件替换（内部共用）：回 (files, total 命中数).

    越界/不存在/太大/非文本的文件跳过（不入库即可），不挡整批。
    """
    files: list[dict] = []
    total = 0
    for raw in paths:
        try:
            path = _check_redact_path(raw)
        except HTTPException:
            continue
        try:
            r = _redact_text_file(path, values, receipt=receipt)
        except (OSError, UnicodeDecodeError):
            continue
        if r["hits"]:
            total += len(r["hits"])
        files.append({"path": r["path"], "hits": r["hits"]})
    return files, total


def _redact_before_commit() -> dict:
    """提交前的强制替换闸：工作区里相对 HEAD 新增/修改的 wiki 文件逐个替换.

    内置 30 分钟快照与网页「提交版本」走这同一个函数（README 27.2 接入点①）。
    """
    try:
        paths = gs.changed_paths("llmwiki")
    except gs.GitStoreError as e:
        print(f"[vault] 提交前替换跳过：{e.detail}", file=sys.stderr, flush=True)
        return {"files": [], "total": 0}
    values = _redact_values()
    files, total = _redact_paths(paths, values, receipt=True)
    if total:
        audit("vault.redact_before_commit", detail={"files": len(files), "hits": total})
    return {"files": files, "total": total}


@app.post("/api/vault/redact-changed")
def api_vault_redact_changed(body: VaultRedactChangedBody | None = None):
    """本次要提交的 wiki 文件逐个替换（commit.sh 用）：{files:[{path, hits}], total}."""
    paths = body.paths if body and body.paths else None
    if paths is None:
        try:
            paths = gs.changed_paths("llmwiki")
        except gs.GitStoreError as e:
            raise HTTPException(status_code=503, detail=e.detail) from None
    values = _redact_values()
    files, total = _redact_paths(paths, values, receipt=True)
    audit("vault.redact_changed", detail={"files": len(files), "hits": total})
    return {"files": files, "total": total}


@app.post("/api/vault/scan-wiki")
def api_vault_scan_wiki(body: VaultScanBody | None = None):
    """全库扫描（默认只读）：回每文件命中与预览；apply=true 先自动提交再落盘."""
    apply = bool(body.apply) if body else False
    values = _redact_values()
    files: list[dict] = []
    total = 0
    if apply:
        # 落盘前先自动提交一次（可回滚）
        try:
            gs.commit("vault: 全库替换前自动提交（可回滚）")
        except gs.GitStoreError as e:
            raise HTTPException(status_code=503, detail=e.detail) from None
    base = _share_root() / "llmwiki"
    for sub in ("raw", "notes", "_meta"):
        d = base / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in _REDACT_TEXT_SUFFIXES:
                continue
            try:
                if p.stat().st_size > 2 * 1024 * 1024:
                    continue
                text = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new_text, hits = vr.redact(text, values)
            if not hits:
                continue
            total += len(hits)
            item = {"path": str(p), "hits": hits,
                    "preview": _redact_preview(new_text)}
            if apply:
                try:
                    tmp = p.with_name(p.name + ".redact.tmp")
                    tmp.write_text(new_text, encoding="utf-8")
                    tmp.replace(p)
                    item["applied"] = True
                except OSError:
                    continue
            files.append(item)
    audit("vault.scan_wiki", detail={"files": len(files), "hits": total, "apply": apply})
    return {"files": files, "total": total, "applied": apply}


_REDACT_TEXT_SUFFIXES = (".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".env",
                         ".ini", ".cfg", ".csv", ".tsv", ".html", ".xml", ".sh", ".py")


def _redact_preview(new_text: str, limit: int = 160) -> str:
    """命中处的预览片段（只给替换后的形态，不含真值原文）."""
    for line in new_text.splitlines():
        if "{{vault:" in line:
            s = line.strip()
            return s[:limit] + ("…" if len(s) > limit else "")
    return ""


# ---------------------------------------------------------------- v0.15.2 「待登记」清单 REST
# README 27.3 GET /api/vault/pending：wiki 里已出现、代码表里还没有对应条目的代码。
# 只读、零替换、零真值；未配置／未解锁时判不了已登记名字 → 只报 auto_ 开头的代码。

_PENDING_CODE_RE = re.compile(r"\{\{vault:([A-Za-z0-9_]+)\}\}")


@app.get("/api/vault/pending")
def api_vault_pending():
    """「待登记」清单：只读扫 /share/llmwiki/{raw,notes,_meta}，列出代码表里没有
    对应条目的 {{vault:名字}} 代码（文件、行号、代码名），不带任何真值。
    未配置或未解锁 → 只报 auto_ 开头的代码（拿不到代码表就判不了已登记名字）。"""
    try:
        known = {r.get("name") for r in sec.refs_list() if r.get("name")}
    except sec.SecretsError as e:
        if e.status not in ("unconfigured", "locked"):
            _redact_http_error(e, "pending")   # 错误码映射表显式补项（第 21 班教训）
        known = None
    base = _share_root() / "llmwiki"
    items: list[dict] = []
    seen: set[tuple[str, int, str]] = set()
    for sub in ("raw", "notes", "_meta"):
        d = base / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in _REDACT_TEXT_SUFFIXES:
                continue
            try:
                if p.stat().st_size > 2 * 1024 * 1024:
                    continue
                text = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if "{{vault:" not in line:
                    continue
                for m in _PENDING_CODE_RE.finditer(line):
                    name = m.group(1)
                    if known is None:
                        if not name.startswith("auto_"):
                            continue           # 判不了已登记名字：只报 auto_ 代码
                    elif name in known:
                        continue               # 已登记，不算待登记
                    key = (str(p), lineno, name)
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append({"path": str(p), "line": lineno, "name": name})
    audit("vault.pending", detail={"count": len(items)})
    return {"items": items, "total": len(items)}


# ---------------------------------------------------------------- v0.13 内置 git REST
# 纯本地仓库，只读查询与恢复；仓库损坏统一 503 降级。

class GitCommitBody(BaseModel):
    message: str = ""


class GitRestoreBody(BaseModel):
    commit: str


def _git_or_503() -> None:
    if not gs.repo_available():
        raise HTTPException(status_code=503, detail="历史版本不可用：/share 还不是 git 仓库")


@app.post("/api/git/commit")
def api_git_commit(body: GitCommitBody):
    _git_or_503()
    msg = (body.message or "").strip()
    if len(msg) > 200:
        raise HTTPException(status_code=400, detail="说明过长（≤200 字）")
    if not msg:
        msg = "手动提交 " + time.strftime("%Y-%m-%d %H:%M:%S")
    # v0.15.1：提交前强制走同一个替换闸（与 30 分钟快照、内置提交同一函数）
    gs.run_pre_commit_hook()
    try:
        info = gs.commit(msg, author=gs.AUTHOR)
    except gs.GitStoreError as e:
        raise HTTPException(status_code=503, detail=e.detail) from None
    if info is None:
        return {"ok": True, "committed": False, "detail": "无变更，未产生新提交"}
    return {"ok": True, "committed": True, "commit": info["short"], "hash": info["hash"]}


@app.get("/api/git/log")
def api_git_log(limit: int = 30):
    _git_or_503()
    try:
        return {"commits": gs.log(limit)}
    except gs.GitStoreError as e:
        raise HTTPException(status_code=503, detail=e.detail) from None


@app.post("/api/git/restore")
def api_git_restore(body: GitRestoreBody):
    _git_or_503()
    if not body.commit.strip():
        raise HTTPException(status_code=400, detail="commit 不能为空")
    try:
        return gs.restore(body.commit.strip())
    except gs.GitStoreError as e:
        code = 404 if e.detail.startswith("提交不存在") else 503
        raise HTTPException(status_code=code, detail=e.detail) from None


# WebDAV Class 1 ＋ 一次性令牌（路由自校验，门禁已放行 /dav/ 前缀）
app.include_router(wd.router)


# ---------------------------------------------------------------- 静态资源

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/terminal", include_in_schema=False)
def terminal_page():
    """第 48a 班（README 四十.29.1 第 3 条）：独立终端窗口——与首页同一份页面，前端按路径进独立模式。"""
    return FileResponse(FRONTEND_DIR / "index.html")


# 第 51 班（README 四十.35.1②）：「看屏幕」独立新窗轻量页——加载 /screen.js，模块加载完自动连接
# /ws/screen（noVNC），支持接管与释放操作权；不引 app.js（不进门禁 boot），主界面点按钮才开这扇窗。
SCREEN_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>🖥 看屏幕 · Tao 工作台</title>
<style>
  html, body { margin: 0; height: 100%; background: #0f1116; color: #e6e8ee; font: 14px/1.5 system-ui, sans-serif; }
  #screen-overlay { position: fixed; inset: 0; display: flex; flex-direction: column; }
  #screen-toolbar { display: flex; align-items: center; gap: 8px; padding: 8px 12px; background: #161923; border-bottom: 1px solid #2a2f3d; }
  #screen-toolbar button { background: #22262f; border: 1px solid #3a4152; color: #e6e8ee; border-radius: 8px; padding: 7px 14px; cursor: pointer; }
  #screen-toolbar button:hover { border-color: #7aa2f7; }
  .screen-badge { font-weight: 700; }
  .screen-viewers { color: #9aa1ad; }
  .screen-spacer { flex: 1; }
  #screen-hint { padding: 6px 12px; color: #9aa1ad; background: #161923; border-top: 1px solid #2a2f3d; }
  #screen-stage { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; }
  #screen-canvas { width: 100%; height: 100%; }
  #toast { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); background: #22262f; border: 1px solid #3a4152; color: #e6e8ee; border-radius: 10px; padding: 10px 16px; }
</style>
</head>
<body>
<div id="screen-overlay" hidden>
  <div id="screen-toolbar">
    <span id="screen-badge" class="screen-badge">连接中…</span>
    <span id="screen-viewers" class="screen-viewers" title="当前观看人数">👀 0</span>
    <button id="screen-take-btn" title="接管操作（同一时刻只有一路能操作）">接管操作</button>
    <button id="screen-release-btn" title="释放操作权，回到只读观看" hidden>释放</button>
    <button id="screen-fit-btn" title="在「适应窗口」与「原始大小」之间切换">适应窗口</button>
    <button id="screen-full-btn" title="画面区全屏">全屏</button>
    <span class="screen-spacer"></span>
    <button id="screen-close-btn" title="关闭看屏幕窗口">关闭窗口</button>
  </div>
  <div id="screen-hint" class="screen-hint">只读观看中——点「接管操作」后才能操作</div>
  <div id="screen-stage">
    <div id="screen-canvas"></div>
  </div>
</div>
<div id="toast" hidden></div>
<script type="module" src="/screen.js"></script>
</body>
</html>
"""


@app.get("/screen", include_in_schema=False)
def screen_page():
    """第 51 班（README 四十.35.1②）：「看屏幕」独立新窗——轻量页加载 /screen.js 自动连接 /ws/screen。"""
    return HTMLResponse(SCREEN_PAGE_HTML)


@app.get("/index.html", include_in_schema=False)
def index_html():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/app.js", include_in_schema=False)
def app_js():
    return FileResponse(FRONTEND_DIR / "app.js", media_type="text/javascript")


@app.get("/screen.js", include_in_schema=False)
def screen_js():
    """v0.17：看屏浮层脚本（静态代码，随首页加载，进登录白名单同 app.js）."""
    return FileResponse(FRONTEND_DIR / "screen.js", media_type="text/javascript")


@app.get("/styles.css", include_in_schema=False)
def styles_css():
    return FileResponse(FRONTEND_DIR / "styles.css", media_type="text/css")


@app.get("/ansi.js", include_in_schema=False)
def ansi_js():
    return FileResponse(FRONTEND_DIR / "ansi.js", media_type="text/javascript")


# 挂载放在最后，避免覆盖上方精确路由
app.mount("/packs", StaticFiles(directory=str(APP_DIR / "packs")), name="packs")
# 2026-12-15（J 定）：界面风格方案「仪表台」样例页，挂在独立地址供人在浏览器里看；
# 纯静态、自包含，不参与产品页面与打包。源在 APP_DIR/design/。
_DESIGN_DIR = APP_DIR / "design"
if _DESIGN_DIR.is_dir():   # 产品镜像不带 design/（它不参与打包）；目录不在就不挂，别让后端起不来
    app.mount("/design", StaticFiles(directory=str(_DESIGN_DIR), html=True), name="design")
# v0.17：noVNC 静态资源（lib/ 整目录＋LICENSE.txt，见 frontend/vendor/novnc/README.md）
app.mount(
    "/vendor/novnc",
    StaticFiles(directory=str(FRONTEND_DIR / "vendor" / "novnc")),
    name="novnc",
)
