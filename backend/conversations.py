#!/usr/bin/env python3
"""v0.25.0 跨席位对话列表与归属（README 四十.12.2、12.3，第 43 班线 A）。

「谁起过谁」：后台线程每 5 秒看一眼各席位当前会话号（走现有的 get_snapshot()），
见到新的「席位 ↔ 会话号」才写盘；列表按归属四步定席位；存起来的只有人改过的
东西（items：名字／置顶／归档）。接口的 404／400 也在这里抛（HTTPException），
路由函数体才能保持一两行。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

KIND = "tao-conversations"
KIND_LEGACY = "ntd-herdr-studio-conversations"   # 读兼容，RENAME-2b 起：旧标记的存档能读；写入只写 KIND 新值
SCHEMA = 1
MAX_RECORDS = 2000
POLL_INTERVAL_S = 5
MAX_TITLE = 80
_LOCK = threading.Lock()

# 完整会话号（15.3：短号接不上；与 main.seat_cmd 同口径）
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def path() -> Path:
    # 与界面配置 ui-config.json 同一个目录（照 ui_config.path() 的取法）
    return Path(os.environ.get("APP_DIR", "/app")) / "data" / "conversations.json"


def _empty() -> dict:
    return {"kind": KIND, "schema": SCHEMA, "owners": {}, "items": {}}


def load() -> dict:
    """读存档。文件不存在 → 空档；坏了挪成 .bad 留证、从空的重新开始、照常应答。"""
    p = path()
    if not p.exists():
        return _empty()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("kind") not in (KIND, KIND_LEGACY):
            raise ValueError("不是本工作台的对话记录文件")
        out = _empty()
        owners, items = raw.get("owners"), raw.get("items")
        if isinstance(owners, dict):
            out["owners"] = {k: v for k, v in owners.items()
                             if isinstance(k, str) and isinstance(v, dict)}
        if isinstance(items, dict):
            out["items"] = {k: v for k, v in items.items()
                            if isinstance(k, str) and isinstance(v, dict)}
        return out
    except (OSError, ValueError):
        try:
            os.replace(p, p.with_name(p.name + ".bad"))
            print(f"[conversations] 记录文件读不出来，已挪成 {p.name}.bad，从空档重新开始",
                  file=sys.stderr, flush=True)
        except OSError:
            pass
        return _empty()


def save(data: dict) -> None:
    """整份覆盖写入：临时文件＋原子替换（照 ui_config.save()），权限 0600。"""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".conversations-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _evict(d: dict, key: str) -> None:
    """上限 2000 条：超了删最久没见过的（seen／touched 最小的）。"""
    if len(d) <= MAX_RECORDS:
        return
    ranked = sorted(d.items(), key=lambda kv: kv[1].get(key) or 0)
    for k, _ in ranked[: len(d) - MAX_RECORDS]:
        d.pop(k, None)


# ---------------------------------------------------------------- 快照与伙伴席

def _snapshot_view() -> dict:
    """规范化快照：只走现有 get_snapshot()（运行期导入，避开循环导入；测试里可替换）。"""
    from . import main  # noqa: PLC0415
    return main.norm_snapshot(main.get_snapshot())


def role_key(label: str) -> str:
    """角色键小写（cap1／solo1／wiki／vnc／footman…），口径照前端 roleKeyOf（app.js 227）：
    footman／solo／cap 前缀特判，其余取 label 本身；席位键是「工作区/席位」时取斜杠后那段。"""
    s = (label or "").strip()
    tail = s.rsplit("/", 1)[-1] if "/" in s else s
    if re.match(r"^footman", tail, re.I):
        return "footman"
    if re.match(r"^solo", tail, re.I):
        return "solo1"
    if re.match(r"^cap", tail, re.I):
        return "cap1"
    return tail.lower()


def partner_seats() -> list[dict]:
    """显示中的伙伴（照前端 uiPartnerSeats() 的口径）：界面配置 partners 的角色对上快照
    里的席位；一个都对不上 → 回落成全部非 shell 席位。cwd 取席位配置的（会话目录就在那）。"""
    from . import main  # noqa: PLC0415
    snap = _snapshot_view()
    cfg = main.uic.load(None)
    roles = {str((p or {}).get("role") or "").strip().lower()
             for p in (cfg.get("partners") or []) if isinstance(p, dict)}
    panes = [p for p in snap.get("panes", []) if isinstance(p, dict)]
    seats = main.load_seats()
    out = []
    for p in panes:
        # 第 47 班甲后半（README 四十.20 A7）：帮手席同 shell 一样不列——配置里残留帮手时，帮手的对话也不进「我的对话」
        if (p.get("role_type") or "").lower() in ("shell", "footman"):
            continue
        rk = role_key(p.get("label") or "")
        if roles and rk not in roles:
            continue
        seat = main.match_seat(p, seats) or {}
        cwd = seat.get("cwd") or p.get("cwd") or ""
        out.append({"pane_id": p.get("pane_id") or "", "label": p.get("seat_key") or p.get("label") or "",
                    "role": rk, "cwd": cwd})
    if not out:  # 一个都对不上：回落成全部非 shell、非帮手席位
        for p in panes:
            if (p.get("role_type") or "").lower() in ("shell", "footman"):
                continue
            seat = main.match_seat(p, seats) or {}
            out.append({"pane_id": p.get("pane_id") or "", "label": p.get("seat_key") or p.get("label") or "",
                        "role": role_key(p.get("label") or ""), "cwd": seat.get("cwd") or p.get("cwd") or ""})
    return out


def partners_with(pane_id: str) -> list[dict]:
    """伙伴清单＋某一位（四十.26.2 A2）：这一位已在伙伴清单里 → 原样返回；没有就追加在
    末尾——追加在末尾才不动 attribute() 第③步「归该组第一位显示中的伙伴」的现口径
    （认不出归属的旧会话仍归第一位显示中的伙伴，在 only_seat 查询里被滤掉）。
    label＝seat_key 或 label；role＝role_key(label)；cwd 与 partner_seats() 同一取法。
    席位不在快照里／是终端席位 → 404。"""
    parts = partner_seats()
    pid = str(pane_id or "").strip()
    if not pid or any(p.get("pane_id") == pid for p in parts):
        return parts
    p = next((x for x in _snapshot_view().get("panes", [])
              if str(x.get("pane_id") or "") == pid), None)
    if p is None:
        raise HTTPException(status_code=404, detail="这个席位不在了")
    if (p.get("role_type") or "").lower() == "shell":
        raise HTTPException(status_code=404, detail="终端席位没有对话")
    from . import main  # noqa: PLC0415
    seat = main.match_seat(p, main.load_seats()) or {}
    label = p.get("seat_key") or p.get("label") or ""
    parts.append({"pane_id": pid, "label": label, "role": role_key(label),
                  "cwd": seat.get("cwd") or p.get("cwd") or ""})
    return parts


# ---------------------------------------------------------------- 归属记录（线程）

def note_session(pane_id: str, label: str, sid: str) -> bool:
    """记「席位 ↔ 会话号」；只有新的才写盘。返回是否写了。"""
    sid = str(sid or "").strip()
    if not sid:
        return False
    with _LOCK:
        data = load()
        if sid in data["owners"]:
            return False
        data["owners"][sid] = {"label": label or "", "pane_id": pane_id or "",
                               "seen": int(time.time())}
        _evict(data["owners"], "seen")
        save(data)
        return True


def scan_once(snapshot: dict | None = None) -> int:
    """把快照里各席位的当前会话号记一遍；返回新增条数。异常不外抛。"""
    try:
        snap = snapshot if snapshot is not None else _snapshot_view()
        added = 0
        for p in snap.get("panes", []):
            sid = _pane_sid(p)   # ANCHOR-1：自研席位的会话锚也记
            if not sid:
                continue
            label = p.get("seat_key") or p.get("label") or ""
            if note_session(str(p.get("pane_id") or ""), label, sid):
                added += 1
        return added
    except Exception as e:  # noqa: BLE001 —— 线程里一律吞掉，只往 stderr 打一行
        print(f"[conversations] 扫描失败（服务照常）: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
        return 0


def start_thread(stop_event: threading.Event) -> threading.Thread:
    """后台线程：每 5 秒取一次快照记会话号（照 git_store.start_snapshot_thread 的样子）。"""
    def _loop() -> None:
        # 首轮等满一个周期再查，避免挤在服务启动那一瞬
        while not stop_event.wait(POLL_INTERVAL_S):
            scan_once()

    t = threading.Thread(target=_loop, name="conversations-ownership", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- 会话文件的小工具

_TS_RE = re.compile(r'"timestamp"\s*:\s*"([^"]+)"')


def _iso_epoch(v: str) -> int | None:
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def file_span(path: Path) -> tuple[int | None, int | None]:
    """started／ended：文件第一行、最后一行带时间戳的记录（秒级）；没有时间就是 None。
    文件大时只读头尾各 64KB，不整读。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            head = fh.read(65536)
            fh.seek(max(0, size - 65536))
            tail = fh.read()
    except OSError:
        return None, None

    def _first_ts(buf: bytes) -> int | None:
        for m in _TS_RE.finditer(buf.decode("utf-8", errors="replace")):
            ep = _iso_epoch(m.group(1))
            if ep is not None:
                return ep
        return None

    def _last_ts(buf: bytes) -> int | None:
        ep = None
        for m in _TS_RE.finditer(buf.decode("utf-8", errors="replace")):
            ep = _iso_epoch(m.group(1)) or ep
        return ep

    return _first_ts(head), _last_ts(tail)


def _title_clean(raw: str) -> str:
    """去首尾空白、压成一行、最多 80 字。"""
    return " ".join(str(raw or "").split())[:MAX_TITLE]


def first_user_of(path: Path) -> str:
    """第一句人话（口径照 transcript.list_sessions：第一段非「<」开头的 user 文字）。
    第 45 班（README 四十.16.4）：只取人的话；只有附件时是「📎 〈文件名〉」。"""
    from . import transcript as tr  # noqa: PLC0415
    from . import uploads  # noqa: PLC0415
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"type": "user"' not in line and '"type":"user"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                t = tr._content_text((rec.get("message") or {}).get("content")).strip()
                if t and not t.startswith("<"):
                    return uploads.title_of(t)
    except OSError:
        pass
    return ""


def _file_for(sid: str) -> Path | None:
    """会话号 → 记录文件（全局定位）。"""
    from . import transcript as tr  # noqa: PLC0415
    try:
        return tr.session_path_by_id(sid)
    except Exception:  # noqa: BLE001
        return None


def pending_kind(path) -> str:
    """这一席在等哪种回答（15.4 列表 pending）：question＝原生提问；feishu＝
    feishu ask 命令的 Bash 卡还没落结果；都没有回空串。"""
    if path is None:
        return ""
    from . import transcript as tr  # noqa: PLC0415
    try:
        msgs, _tel, pq = tr.parse_session(path)
    except Exception:  # noqa: BLE001
        return ""
    if pq is not None:
        return "question"
    for m in reversed(msgs):
        if m.get("role") == "tool":
            ask = m.get("ask") or {}
            if ask.get("kind") == "feishu" and "tool_result" not in m:
                return "feishu"
            break
    return ""


# ---------------------------------------------------------------- 接着聊（15.3）

def _seat_pane(seat: dict | None, snapshot: dict) -> dict | None:
    """伙伴现在的格：按席位键找快照里的 pane（pane_id 会随重启轮换，键不换）。"""
    if not seat or not seat.get("label"):
        return None
    panes = snapshot.get("panes", [])
    for p in panes:
        if (p.get("seat_key") or "") == seat.get("label"):
            return p
    for p in panes:
        if seat.get("pane_id") and p.get("pane_id") == seat.get("pane_id"):
            return p
    return None


# ANCHOR-1（量尺会话锚班）：自研席位（tao 引擎）herdr 恒不报会话号，快照另给一个「自研会话锚」
# self_session_id（backend/main.py pane_telemetry）。「这条对话是不是这一席当前这场」全走下面这个取法。


def _pane_sid(pane: dict | None) -> str:
    """这一格当前的会话号：herdr 报的 agent_session_value 有就用它；没有就用自研会话锚
    self_session_id；都没有回空串。"""
    p = pane or {}
    return str(p.get("agent_session_value") or p.get("self_session_id") or "").strip()


def resume_of(sid: str, seat: dict | None, snapshot: dict) -> dict:
    """15.3（2026-12-08 队长订正版）：这条对话「接着聊」能不能点。reason 只有四种：
    空串（ok=true）／current／busy／no_seat。会话号不完整或记录不在时 read_item
    早就 404 了，到不了这里——404 行为照旧，不在这里改。
    ENG-3（接着聊真做成）：自研席位也接得上——ANCHOR-1 曾在这里挡成 unsupported_engine，
    引擎会按会话文件载入历史之后这一支删掉；「是不是当前这场」仍走 _pane_sid（锚）。"""
    sid = str(sid or "").strip()
    pane = _seat_pane(seat, snapshot)
    if pane is None:
        return {"ok": False, "reason": "no_seat"}
    if _pane_sid(pane) == sid:
        return {"ok": False, "reason": "current"}
    if (pane.get("agent_status") or "") in ("working", "blocked"):
        return {"ok": False, "reason": "busy"}
    return {"ok": True, "reason": ""}


BUSY_TEXT = "这位伙伴正在处理别的事，等一下再接着聊"
OFFLINE_TEXT = "这位伙伴现在不在线，没法接着聊"


def resume_conversation_sync(sid: str, partners: list[dict] | None = None,
                             snapshot: dict | None = None) -> dict:
    """POST /api/conversations/{sid}/resume 的实现（15.3；路由包一层 to_thread）。
    退出旧引擎、带 --resume 重新拉起、等回待命且会话号对上；成不成记审计
    conversation.resume。400／404／409／502／504 的 detail 都是人话。
    ENG-3（接着聊真做成）：自研席位也走这条——拉起器把会话号对应的会话文件传给引擎、
    引擎按它载入历史，这里等快照里的自研会话锚等于旧号（herdr 报了号的席位照旧用号）。"""
    from . import main as studio_main  # noqa: PLC0415
    sid = str(sid or "").strip()
    if not _UUID_RE.match(sid):
        raise HTTPException(status_code=400, detail="这条对话的会话号不完整，接不上")
    path = _file_for(sid)
    if path is None:
        raise HTTPException(status_code=404, detail="这条对话的记录不在了")
    parts = partners if partners is not None else partner_seats()
    snap = snapshot if snapshot is not None else _snapshot_view()
    seat, _legacy = attribute(sid, parts, snapshot=snap)
    pane = _seat_pane(seat, snap)
    pane_id = str((pane or {}).get("pane_id") or "")
    if pane is None:
        _audit_resume(studio_main, pane_id, sid, False, "no_seat")
        raise HTTPException(status_code=409, detail=OFFLINE_TEXT)
    if _pane_sid(pane) == sid:
        _audit_resume(studio_main, pane_id, sid, True, "already")
        return {"ok": True, "already": True, "session_id": sid,
                "pane_id": pane_id, "state": "current"}
    if (pane.get("agent_status") or "") in ("working", "blocked"):
        _audit_resume(studio_main, pane_id, sid, False, "busy")
        raise HTTPException(status_code=409, detail=BUSY_TEXT)
    prev_cur = _pane_sid(pane)   # 重拉前这一格的会话号（自研席位＝锚）；等待循环里「还是它」就接着等
    meta = studio_main.pane_meta(pane_id)
    seats = studio_main.load_seats()
    key = str(meta.get("seat_key") or "")
    seat_cfg = seats.get(key) or {
        "role_type": meta.get("role_type") or "footman",
        "model": "glm-5.3-flash[1m]", "effort": "max",
        "cwd": meta.get("cwd") or "/app/workspace",
    }
    seat_cfg["engine"] = "tao"
    cmd = studio_main.seat_cmd(seat_cfg, session_id=sid, seat_key=key)
    launched = studio_main._exit_and_run(pane_id, cmd)
    if not launched:
        _audit_resume(studio_main, pane_id, sid, False, "old_engine")
        raise HTTPException(status_code=504,
                            detail="旧引擎没有退出来，席位没能重新拉起：请稍后重试")
    seat_cfg["pane_id"] = pane_id
    seats[key] = seat_cfg
    studio_main.save_seats(seats)
    studio_main.get_snapshot(force=True)
    deadline = time.monotonic() + studio_main.WAKE_TIMEOUT
    status = "unknown"
    cur = ""
    while time.monotonic() < deadline:
        time.sleep(2.0)
        try:
            pm = studio_main.pane_meta(pane_id)
        except HTTPException:
            continue
        status = pm.get("agent_status") or "unknown"
        # ENG-3：自研席位 herdr 不报会话号——改看快照里的自研会话锚（herdr 报了号就还是用号）
        cur = studio_main.pane_session_id(pm)
        if status == "idle" and cur == sid:
            break
        # ENG-3：靠锚给号的席位，快照里的锚最多晚一两拍才换到新进程的会话文件——读到的还是重拉前
        # 那个号就接着等，不判成「接错了」（原版 claude 席位 herdr 报的号不走这条，一字不动）
        if cur == prev_cur and not (pm.get("agent_session_value") or ""):
            continue
        if status == "idle" and cur and cur != sid:
            _audit_resume(studio_main, pane_id, sid, False,
                          f"session_mismatch（现在是 {cur[:8]}）")
            raise HTTPException(
                status_code=502,
                detail=f"席位起来了，但会话号不是它（现在是 {cur[:8]}…）：请改开那条对话")
    if not (status == "idle" and cur == sid):
        _audit_resume(studio_main, pane_id, sid, False, f"wake_timeout（{status}）")
        raise HTTPException(
            status_code=504,
            detail=f"恢复超时（{studio_main.WAKE_TIMEOUT}s，agent_status={status}）；请稍后重试")
    _audit_resume(studio_main, pane_id, sid, True, "resumed")
    return {"ok": True, "already": False, "session_id": sid,
            "pane_id": pane_id, "state": "current"}


def _audit_resume(studio_main, pane_id: str, sid: str, ok: bool, reason: str) -> None:
    studio_main.audit("conversation.resume", pane_id,
                      {"session_id": sid, "ok": ok, "reason": reason})


# ---------------------------------------------------------------- 归属四步（12.2）

def attribute(sid: str, parts: list[dict], snapshot: dict | None = None,
              persist: bool = True, group_hint: str = "",
              owners: dict | None = None) -> tuple[dict | None, bool]:
    """定一个会话归谁。返回 (seat 视图 | None=不列, legacy)。
    ①后端记过 → 那个席位；②它是某席位当前的会话 → 那个席位（顺手记下）；③都认不出 →
    该组第一位显示中的伙伴并标 legacy；④归到的席位不是显示中的伙伴 → 不列（None）。
    owners＝调用方已 load() 过的归属记录（列表一次只读一遍存档）；不传才自己读。"""
    sid = str(sid or "").strip()
    label = pane_id = ""
    legacy = False
    if owners is None:
        owners = load().get("owners", {})
    row = owners.get(sid)
    if row is not None:
        label, pane_id = str(row.get("label") or ""), str(row.get("pane_id") or "")
    else:
        panes = (snapshot if snapshot is not None else _snapshot_view()).get("panes", [])
        cur = next((p for p in panes if _pane_sid(p) == sid), None)   # ANCHOR-1：自研席位按会话锚认
        if cur is not None:
            label = str(cur.get("seat_key") or cur.get("label") or "")
            pane_id = str(cur.get("pane_id") or "")
            if persist:
                try:
                    note_session(pane_id, label, sid)
                except Exception as e:  # noqa: BLE001 —— 记不上不拦应答
                    print(f"[conversations] 记归属失败（照常应答）: {type(e).__name__}: {e}",
                          file=sys.stderr, flush=True)
        else:
            from . import transcript as tr  # noqa: PLC0415
            hint = group_hint
            if not hint:
                f = _file_for(sid)
                hint = f.parent.name if f is not None else ""
            grp = [p for p in parts if tr._munge_cwd(p.get("cwd") or "") == hint]
            pt = grp[0] if grp else (parts[0] if parts else None)
            if pt is None:
                return None, False
            label, pane_id = pt["label"], pt["pane_id"]
            legacy = True
    if label and label not in {p.get("label") for p in parts}:
        return None, legacy  # ④ 帮手席不列
    return {"pane_id": pane_id, "label": label, "role": role_key(label)}, legacy


# ---------------------------------------------------------------- 列表／回看／改名

# T-UX-3 班（J 真机反馈第 3 件）：tao 引擎席位 herdr 恒不报 agent_session_value，「当前会话」
# 按会话号匹配会全部落空 → 所有对话都成 past＋legacy，刚聊的那条点开就进只读回看。
# 兜底：会话号认不出时，本组目录里「最新且窗口内还在写」的会话文件视为当前对话。
# 只动展示态（state／legacy），不动归属；组里任一席位有会话号（claude 组）就不走兜底。
# ANCHOR-1（量尺会话锚班）：自研席位有了会话锚（self_session_id）就按号精确匹配——「当前」与行上状态
# 都跟着锚走；这里的兜底只在锚也拿不到时（tao-agent 不在前台、进程信息读不到）才起作用。
LIVE_FALLBACK_S = 600


def _looks_live_without_session(path: Path | None, panes: list[dict] | None = None) -> bool:
    """tao 兜底判定：该组没有任何席位报会话号（会话盲组）＋会话文件是组目录里最新的
    *.jsonl＋LIVE_FALLBACK_S 内还在写。panes＝快照格子（判会话盲组用）。"""
    if path is None:
        return False
    try:
        if time.time() - path.stat().st_mtime > LIVE_FALLBACK_S:
            return False
        dir_key = path.parent.name
        for p in (panes or []):
            if _pane_sid(p):   # ANCHOR-1：有 herdr 会话号或自研会话锚都算
                from . import transcript as tr  # noqa: PLC0415
                if tr._munge_cwd(p.get("cwd") or "") == dir_key:
                    return False   # 组里有权威会话号：信精确匹配，不兜底
        newest = max(path.parent.glob("*.jsonl"), key=lambda f: f.stat().st_mtime)
        return newest.name == path.name
    except (OSError, ValueError):
        return False


def _item_view(sid: str, path: Path | None, seat: dict | None, legacy: bool,
               snapshot: dict, items: dict) -> dict:
    from . import transcript as tr  # noqa: PLC0415
    sid = str(sid)
    row = items.get(sid) or {}
    name = str(row.get("name") or "").strip()
    fu_raw = first_user_of(path) if path is not None else ""
    fu = _title_clean(fu_raw)
    panes = snapshot.get("panes", [])
    cur = next((p for p in panes if _pane_sid(p) == sid), None)   # ANCHOR-1：自研席位按会话锚认当前
    fb = False
    if cur is None:
        f = path if path is not None else _file_for(sid)
        apid = str((seat or {}).get("pane_id") or "")
        ap = next((p for p in panes if apid and str(p.get("pane_id") or "") == apid), None)
        if ap is not None and str(ap.get("agent_session_value") or "").strip():
            fb = False   # 归属席位自己有会话号：信精确匹配，不兜底（T-UX-3 收窄）
        else:
            fb = _looks_live_without_session(f, panes)
    state = "current" if (cur is not None or fb) else "past"
    mtime = int(path.stat().st_mtime) if path is not None else 0
    started, ended = file_span(path) if path is not None else (None, None)
    return {
        "session_id": sid,
        "session_short_id": sid[:8],
        "seat": seat or {"pane_id": "", "label": "", "role": ""},
        "title": name or fu,
        "first_user": fu,
        "named": bool(name),
        "pinned": bool(row.get("pinned")),
        "archived": bool(row.get("archived")),
        "state": state,
        "status": (cur or {}).get("agent_status") if cur is not None else None,
        "legacy": bool(legacy) and not fb,
        "mtime": mtime,
        "mtime_text": time.strftime("%m-%d %H:%M", time.localtime(mtime)) if mtime else "",
        "started": started,
        "ended": ended,
    }


def list_items(persist: bool = True, partners: list[dict] | None = None,
               archived: bool = False, snapshot: dict | None = None,
               only_seat: str | None = None) -> dict:
    """跨席位对话列表（12.2 归属四步＋不列的三种；12.3 第一条接口）。
    四十.26.2 A1：only_seat＝只留归到这一席的条目（帮手与没勾成伙伴的席位展开时取数）；
    按席位键比、不按格号——归属记录里的格号可能是这一席重启前的。"""
    from . import transcript as tr  # noqa: PLC0415
    parts = partners if partners is not None else partner_seats()
    snap = snapshot if snapshot is not None else _snapshot_view()
    store = load()
    only_key = ""
    if only_seat:
        pt0 = next((p for p in parts if str(p.get("pane_id") or "") == only_seat), None)
        only_key = str((pt0 or {}).get("label") or "")
    out: list[dict] = []
    seen_cwds: set[str] = set()
    for pt in parts:  # 每个组（同一工作目录）枚举一次：最近 50 个会话
        cwd = pt.get("cwd") or ""
        munged = tr._munge_cwd(cwd)
        if not cwd or munged in seen_cwds:
            continue
        seen_cwds.add(munged)
        for s in tr.list_sessions(cwd):
            sid = s.get("session_id") or ""
            if not sid:
                continue
            seat, legacy = attribute(sid, parts, snapshot=snap, persist=persist, group_hint=munged,
                                     owners=store["owners"])
            if seat is None:  # 帮手席不列
                continue
            fu = _title_clean(s.get("first_user") or "")
            if not fu:  # 第一句取不到文字的不列
                continue
            view = _item_view(sid, None, seat, legacy, snap, store["items"])
            view["first_user"] = fu          # list_sessions 已扫过头一行，复用
            view["title"] = view["title"] or fu
            path = _file_for(sid)
            # 15.4：当前对话且这席 agent_status 是 blocked 才去读记录判，在等回答的带 pending
            if view["state"] == "current" and view["status"] == "blocked":
                pk = pending_kind(path)
                if pk:
                    view["pending"] = pk
            view["mtime"] = int(s.get("mtime") or 0)
            view["mtime_text"] = time.strftime("%m-%d %H:%M",
                                               time.localtime(view["mtime"])) if view["mtime"] else ""
            started, ended = file_span(path) if path is not None else (None, None)
            view["started"], view["ended"] = started, ended
            out.append(view)
    out.sort(key=lambda it: (it["archived"], not it["pinned"], -it["mtime"]))
    if not archived:
        out = [it for it in out if not it["archived"]]
    if only_seat:
        out = [it for it in out if (it["seat"] or {}).get("label") == only_key]
    return {"kind": KIND, "schema": SCHEMA, "items": out}


def changed_files_for(view: dict, msgs: list[dict], parts: list[dict], path) -> tuple[list[dict], str]:
    """成果清单（线 C）：归到的席位在本组（组目录名＝席位 cwd 的末段）才查；
    找不到那一席、或 cwd 是空的，就不算成果。changed_files 按契约不抛异常、全程只读。
    成果口径收口（12.7 第 4 条；15.4 跟改一处）：全程没调用过工具的纯聊天不算成果——
    git 存档口径会把同组席位在同一时间段改的文件也列进来（张冠李戴），一条 role=tool
    都没有就回空；AskUserQuestion 只问问题不算工具动作。
    四十.18.2：回看与成果预览（conversation_preview）共用这一个函数，取清单同一次算法。"""
    from . import conversation_files as cf  # noqa: PLC0415
    files: list[dict] = []
    files_source = "none"
    label = str(view["seat"].get("label") or "")
    pt = next((p for p in parts if p.get("label") == label), None) if label else None
    if pt is not None and str(pt.get("cwd") or "").rstrip("/"):
        group = os.path.basename(str(pt["cwd"]).rstrip("/"))
        files, files_source = cf.changed_files(group, view["started"], view["ended"], path)
    if not any(m.get("role") == "tool" and (m.get("ask") or {}).get("kind") != "question"
               for m in msgs):
        files, files_source = [], "none"
    return files, files_source


def read_item(sid: str, partners: list[dict] | None = None, snapshot: dict | None = None) -> dict:
    """单条只读回看（12.3 第二条接口）。会话不存在 → 404。"""
    from . import transcript as tr  # noqa: PLC0415
    data = tr.read_session_by_id("", sid)
    if data is None or not data.get("messages"):
        # 空 JSONL（刚启动还没说话）按不存在算（12.2：一句人话都没有的不列）
        raise HTTPException(status_code=404, detail=f"会话不存在: {sid}")
    path = _file_for(sid)
    parts = partners if partners is not None else partner_seats()
    snap = snapshot if snapshot is not None else _snapshot_view()
    seat, legacy = attribute(sid, parts, snapshot=snap, persist=True,
                             group_hint=path.parent.name if path is not None else "")
    msgs = data["messages"]
    store = load()
    view = _item_view(sid, path, seat, legacy, snap, store["items"])
    total = _count_messages(path) if path is not None else len(msgs)
    files, files_source = changed_files_for(view, msgs, parts, path)
    resume = resume_of(sid, seat, snap)
    return {
        "session_id": view["session_id"],
        "session_short_id": view["session_short_id"],
        "title": view["title"],
        "seat": view["seat"],
        "legacy": view["legacy"],
        "state": view["state"],
        "started": view["started"],
        "ended": view["ended"],
        "truncated": total > tr.MAX_MESSAGES,
        "messages": msgs,
        "files": files,
        "files_source": files_source,
        "resume": resume,
    }


def _count_messages(path: Path | None) -> int:
    """全程数一遍消息条数（入列口径与 parse_session 一致：user 文字、assistant 文字／
    thinking／工具卡），判 truncated 用；只数不存。"""
    if path is None:
        return 0
    n = 0
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                rtype = rec.get("type")
                if rtype == "user":
                    content = (rec.get("message") or {}).get("content")
                    if isinstance(content, list):
                        n += sum(1 for b in content
                                 if isinstance(b, dict) and b.get("type") == "text"
                                 and (b.get("text") or "").strip())
                    elif isinstance(content, str) and content.strip() and not content.strip().startswith("<"):
                        n += 1
                elif rtype == "assistant":
                    for b in (rec.get("message") or {}).get("content") or []:
                        if not isinstance(b, dict):
                            continue
                        bt = b.get("type")
                        if bt == "tool_use":
                            n += 1
                        elif bt == "text" and (b.get("text") or "").strip():
                            n += 1
                        elif bt == "thinking" and (b.get("thinking") or "").strip():
                            n += 1
    except OSError:
        return 0
    return n


def update_item(sid: str, patch: dict, partners: list[dict] | None = None,
                snapshot: dict | None = None) -> dict:
    """改名／置顶／归档（12.3 第三条接口）。校验、返回这一条的最新样子；会话不存在
    → 404；name 去首尾空白后超过 80 字（或类型不对）→ 400。"""
    from . import transcript as tr  # noqa: PLC0415
    path = _file_for(sid)
    if path is None:
        raise HTTPException(status_code=404, detail=f"会话不存在: {sid}")
    name = patch.get("name")
    pinned, archived_ = patch.get("pinned"), patch.get("archived")
    if name is not None and not isinstance(name, str):
        raise HTTPException(status_code=400, detail="name 得是文字")
    if name is not None and len(name.strip()) > MAX_TITLE:
        raise HTTPException(status_code=400, detail="名字太长（80 字以内）")
    for k, v in (("pinned", pinned), ("archived", archived_)):
        if v is not None and not isinstance(v, bool):
            raise HTTPException(status_code=400, detail=f"{k} 得是 true／false")
    touched = int(time.time())
    with _LOCK:
        store = load()
        items = store["items"]
        row = items.get(sid) or {}
        changed = False
        if name is not None:
            nm = name.strip()
            if nm:
                if row.get("name") != nm:
                    row["name"], changed = nm, True
            elif row.get("name") is not None:  # 空串＝改回「用第一句话」
                row.pop("name", None)
                changed = True
        if pinned is not None and row.get("pinned") != pinned:
            row["pinned"], changed = pinned, True
        if archived_ is not None and row.get("archived") != archived_:
            row["archived"], changed = archived_, True
        if changed:
            row["touched"] = touched
            items[sid] = row
            _evict(items, "touched")
            save(store)
    parts = partners if partners is not None else partner_seats()
    snap = snapshot if snapshot is not None else _snapshot_view()
    # 空补丁（什么都没改）不写任何盘，连归属记录也不顺手记
    seat, legacy = attribute(sid, parts, snapshot=snap, persist=changed,
                             group_hint=path.parent.name)
    return _item_view(sid, path, seat, legacy, snap, store["items"])
