#!/usr/bin/env python3
"""tao-media · 影音中心后端（工单 tao-media-1224 第1轮，scope.md 1/2/3）.

职责（最小完整链）：
- 本地媒体库 + 下载任务共用一份数据（Agent 入口 backend/media_cli.py 与网页界面同源）。
- 下载走外置 aria2（JSON-RPC，可选件，不捆绑不自动安装），磁力优先，也收 http(s) 直链。
- 未完成任务不入库；任务完成且文件是媒体扩展名才自动登记进库。
- 流式播放端点：登录门禁由 main.py auth_gate 统一拦（/api/media/*），文件端点支持 HTTP Range。
- 路径安全：只登记/播放白名单根（roots）下的文件；文件端点按库内 id 寻址、不收路径参数。

红线自证：不转码、不截图、不跑桌面；不内置第三方内容或站点搜索（B站等属个人选装，
不在本模块）；RPC secret 只落 0600 配置、任何接口不回显；库条目删除只注销不删文件。
纯标准库＋FastAPI 既有依赖，零新增第三方组件。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

KIND = "tao-media"
SCHEMA = 1

AUDIO_EXTS = {"mp3", "flac", "m4a", "aac", "ogg", "oga", "opus", "wav", "wma", "ape"}
VIDEO_EXTS = {"mp4", "m4v", "mkv", "webm", "avi", "mov", "ts", "flv", "wmv"}

CONTENT_TYPES = {
    "mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "aac": "audio/aac",
    "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "wav": "audio/wav",
    "wma": "audio/x-ms-wma", "ape": "audio/x-ape",
    "mp4": "video/mp4", "m4v": "video/mp4", "mkv": "video/x-matroska",
    "webm": "video/webm", "avi": "video/x-msvideo", "mov": "video/quicktime",
    "ts": "video/mp2t", "flv": "video/x-flv", "wmv": "video/x-ms-wmv",
}

# 磁力优先；直链只收 http(s)——不收 ftp/文件共享等，防 SSRF 面扩大之外的怪协议。
_URI_RX = re.compile(r"^(magnet:\?xt=urn:btih:[0-9a-zA-Z]+|https?://\S+)$")

RPC_TIMEOUT = 2.5
CHUNK = 256 * 1024


class MediaError(ValueError):
    """入参/路径/状态不合法；str(e) 给人看。"""


class Aria2Error(RuntimeError):
    """aria2 调用失败（未配置/无连接/拒答）；kind 标记给 UI 的状态。"""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind = kind  # not_configured | unreachable | bad_response


# ---------------------------------------------------------------- 路径与配置

def media_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "media"


def default_inbox(data_dir: Path) -> Path:
    return media_dir(data_dir) / "inbox"


def config_path(data_dir: Path) -> Path:
    return media_dir(data_dir) / "config.json"


def library_path(data_dir: Path) -> Path:
    return media_dir(data_dir) / "library.json"


def downloads_path(data_dir: Path) -> Path:
    return media_dir(data_dir) / "downloads.json"


def default_config(data_dir: Path) -> dict:
    return {
        "kind": KIND + "-config", "schema": SCHEMA,
        "aria2": {"url": "", "secret": ""},
        "roots": [str(default_inbox(data_dir)), "/share/download"],
        "inbox": "",
    }


def load_config(data_dir: Path) -> dict:
    p = config_path(data_dir)
    cfg = default_config(data_dir)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in ("aria2", "roots", "inbox"):
                    if k in raw:
                        cfg[k] = raw[k]
                if isinstance(raw.get("aria2"), dict):
                    cfg["aria2"] = {"url": str(raw["aria2"].get("url") or ""),
                                    "secret": str(raw["aria2"].get("secret") or "")}
        except Exception:  # noqa: BLE001 — 配置坏了回出厂，不挡服务
            pass
    return cfg


def save_config(data_dir: Path, cfg: dict) -> dict:
    out = default_config(data_dir)
    for k in ("aria2", "roots", "inbox"):
        if k in cfg:
            out[k] = cfg[k]
    p = config_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(p, out)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return out


def normalize_roots(cfg: dict, data_dir: Path) -> list[Path]:
    roots = []
    inbox = str(cfg.get("inbox") or "").strip()
    if inbox:
        roots.append(Path(inbox))
    roots.append(default_inbox(data_dir))
    for r in cfg.get("roots") or []:
        if isinstance(r, str) and r.strip():
            roots.append(Path(r.strip()))
    out, seen = [], set()
    for r in roots:
        if not r.is_absolute():
            continue
        rp = r.resolve()
        if rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def _atomic_write(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(p: Path, fallback: Any) -> Any:
    if not p.is_file():
        return fallback
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return fallback


# ---------------------------------------------------------------- 媒体类型与路径守卫

def media_kind(filename: str) -> str | None:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def content_type_of(path: Path) -> str:
    ext = path.suffix.lstrip(".").lower()
    return CONTENT_TYPES.get(ext, "application/octet-stream")


def under_roots(p: Path, roots: list[Path]) -> bool:
    """realpath 归一后判断是否落在任一白名单根下（含根本身）。"""
    try:
        rp = Path(p).resolve()
    except OSError:
        return False
    for r in roots:
        if rp == r or r in rp.parents:
            return True
    return False


def _entry_id(resolved: Path) -> str:
    return hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- 媒体库

def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def load_library(data_dir: Path) -> list[dict]:
    data = _read_json(library_path(data_dir), [])
    return data if isinstance(data, list) else []


def save_library(data_dir: Path, entries: list[dict]) -> None:
    _atomic_write(library_path(data_dir), entries)


def _build_entry(p: Path, roots: list[Path], source: str) -> dict:
    """构造库条目（不落盘）；路径守卫统一在这里把关。"""
    if not roots:
        raise MediaError("媒体根目录没有配置")
    if not p.is_absolute():
        raise MediaError("只收绝对路径")
    if not under_roots(p, roots):
        raise MediaError("路径不在媒体根目录白名单内")
    kind = media_kind(p.name)
    if not kind:
        raise MediaError("不是认识的音频/视频扩展名")
    if not p.is_file():
        raise MediaError("文件不存在（未完成任务不入库；等下载完成或选已有文件）")
    rp = p.resolve()
    st = rp.stat()
    return {
        "id": _entry_id(rp), "kind": kind, "title": rp.stem, "path": str(rp),
        "size": int(st.st_size), "mtime": int(st.st_mtime),
        "added_at": _now(), "source": source if source in ("local", "download", "bili") else "local",  # tao-bili-1224 加 bili 来源
    }


def add_file_entries(data_dir: Path, paths: list[str], source: str = "download") -> dict:
    """一批文件：逐个校验、全过后一次落盘（review-r2 第3轮：同批先有效后坏也不得
    部分入库；校验抛错发生在任何写之前，已有库不受影响；不以清库回滚）。
    已在库的条目按 id 原地更新，不产生重复。"""
    cfg = load_config(data_dir)
    roots = normalize_roots(cfg, data_dir)
    built = [_build_entry(Path(str(raw or "").strip()), roots, source) for raw in paths]
    entries = load_library(data_dir)
    by_id = {e.get("id"): e for e in entries if isinstance(e, dict)}
    fresh = 0
    for entry in built:
        old = by_id.get(entry["id"])
        if old:
            old.update({k: entry[k] for k in ("kind", "title", "size", "mtime")})
        else:
            entries.append(entry)
            by_id[entry["id"]] = entry
            fresh += 1
    save_library(data_dir, entries)
    return {"added": fresh, "entries": built}


def add_file_entry(data_dir: Path, raw_path: str, source: str = "local") -> dict:
    """单文件登记（不复制、不移动、不转码）；批量入库走 add_file_entries。"""
    r = add_file_entries(data_dir, [raw_path], source)
    e = dict(r["entries"][0])
    if r["added"] == 0:
        e["existing"] = True
    return e


def remove_entry(data_dir: Path, mid: str) -> bool:
    """只从库里注销，不动磁盘上的文件。"""
    entries = load_library(data_dir)
    left = [e for e in entries if e.get("id") != mid]
    if len(left) == len(entries):
        return False
    save_library(data_dir, left)
    return True


def list_library(data_dir: Path) -> dict:
    entries = [e for e in load_library(data_dir) if isinstance(e, dict)]
    entries.sort(key=lambda e: str(e.get("added_at") or ""), reverse=True)
    return {"audio": [e for e in entries if e.get("kind") == "audio"],
            "video": [e for e in entries if e.get("kind") == "video"]}


def get_entry(data_dir: Path, mid: str) -> dict:
    for e in load_library(data_dir):
        if e.get("id") == mid:
            return e
    raise MediaError("库里没有这条媒体")


# ---------------------------------------------------------------- aria2 外置客户端

def aria2_configured(cfg: dict) -> bool:
    return bool(str(cfg.get("aria2", {}).get("url") or "").strip())


def _rpc(cfg: dict, method: str, params: list) -> Any:
    url = str(cfg.get("aria2", {}).get("url") or "").strip()
    if not url:
        raise Aria2Error("not_configured", "还没有配 aria2 RPC 地址")
    secret = str(cfg.get("aria2", {}).get("secret") or "")
    payload = json.dumps({"jsonrpc": "2.0", "id": "tao-media", "method": method,
                          "params": ([f"token:{secret}"] if secret else []) + params}).encode("utf-8")
    req = urllib.request.Request(url, data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=RPC_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Aria2Error("unreachable", f"aria2 连不上: {type(e).__name__}") from e
    if isinstance(data, dict) and data.get("error"):
        raise Aria2Error("bad_response", str(data["error"].get("message") or data["error"]))
    if not isinstance(data, dict) or "result" not in data:
        raise Aria2Error("bad_response", "aria2 回包不对")
    return data["result"]


def masked_aria2(cfg: dict) -> dict:
    """给 UI/CLI 的 aria2 视图：secret 一律不回显。"""
    url = str(cfg.get("aria2", {}).get("url") or "").strip()
    sp = urlsplit(url)
    shown = f"{sp.scheme}://{sp.hostname}" + (f":{sp.port}" if sp.port else "") + (sp.path or "") if sp.scheme else ""
    return {"configured": aria2_configured(cfg), "url": shown,
            "has_secret": bool(str(cfg.get("aria2", {}).get("secret") or ""))}


def aria2_state(cfg: dict) -> str:
    if not aria2_configured(cfg):
        return "not_configured"
    try:
        _rpc(cfg, "aria2.getVersion", [])
        return "ok"
    except Aria2Error as e:
        return e.kind if e.kind in ("unreachable", "bad_response") else "unreachable"


# ---------------------------------------------------------------- 下载任务

ACTIVE_STATUSES = ("active", "waiting")


def load_downloads(data_dir: Path) -> list[dict]:
    data = _read_json(downloads_path(data_dir), [])
    return data if isinstance(data, list) else []


def save_downloads(data_dir: Path, tasks: list[dict]) -> None:
    _atomic_write(downloads_path(data_dir), tasks)


def add_uri(data_dir: Path, uri: str) -> dict:
    uri = str(uri or "").strip()
    if not _URI_RX.match(uri):
        raise MediaError("只收磁力链接（magnet:?xt=urn:btih:…）或 http(s) 直链")
    cfg = load_config(data_dir)
    inbox = _inbox_of(cfg, data_dir)
    inbox.mkdir(parents=True, exist_ok=True)
    gid = _rpc(cfg, "aria2.addUri", [[uri], {"dir": str(inbox)}])
    if not isinstance(gid, str) or not gid:
        raise Aria2Error("bad_response", "aria2 没回 gid")
    task = {"id": "t" + secrets.token_hex(6), "gid": gid, "uri": uri,
            "name": uri if uri.startswith("magnet:") else urlsplit(uri).path.rsplit("/", 1)[-1] or uri,
            "status": "active", "size": 0, "completed": 0, "speed": 0, "error": "",
            "added_at": _now(), "updated_at": _now(), "media_ids": []}
    tasks = load_downloads(data_dir)
    tasks.insert(0, task)
    save_downloads(data_dir, tasks)
    return task


def _inbox_of(cfg: dict, data_dir: Path) -> Path:
    inbox = str(cfg.get("inbox") or "").strip()
    p = Path(inbox) if inbox else default_inbox(data_dir)
    if not p.is_absolute():
        p = default_inbox(data_dir)
    return p


def _task_action(data_dir: Path, tid: str, action: str) -> dict:
    tasks = load_downloads(data_dir)
    task = next((t for t in tasks if t.get("id") == tid), None)
    if not task:
        raise MediaError("没有这条下载任务")
    cfg = load_config(data_dir)
    if action in ("pause", "unpause"):
        _rpc(cfg, f"aria2.{action}", [task["gid"]])
        task["status"] = "paused" if action == "pause" else "active"
    elif action == "remove":
        _rpc(cfg, "aria2.forceRemove", [task["gid"]])
        tasks = [t for t in tasks if t.get("id") != tid]
        save_downloads(data_dir, tasks)
        return {"removed": True}
    task["updated_at"] = _now()
    save_downloads(data_dir, tasks)
    return task


def pause_task(data_dir: Path, tid: str) -> dict:
    return _task_action(data_dir, tid, "pause")


def resume_task(data_dir: Path, tid: str) -> dict:
    return _task_action(data_dir, tid, "unpause")


def remove_task(data_dir: Path, tid: str) -> dict:
    return _task_action(data_dir, tid, "remove")


def _harvest(data_dir: Path, task: dict, status: dict) -> None:
    """任务完成→同批选中媒体文件全部校验完、再一次原子入库（review-r2 第3轮）。
    空／缺失／不符不能冒完成：任何一项不过，任务记 error、库里一个文件都不进
    （先有效后坏也不得部分入库，不以清库回滚）；修好后重试入库不重复。"""
    roots = normalize_roots(load_config(data_dir), data_dir)
    problems, ok_paths = [], []
    files = status.get("files") or []
    if not files:
        problems.append("aria2 报完成但没带文件清单")
    for f in files:
        path = str(f.get("path") or "")
        if str(f.get("selected", "true")) != "true":
            continue                       # 合集里未选中的文件：不校验、不入库
        kind = media_kind(Path(path).name) if path else None
        if not path or not kind:
            continue                       # 选中的非媒体文件（readme 等）不进库，也不冒完成
        p = Path(path)
        want = int(f.get("length") or 0)
        if not under_roots(p, roots):
            problems.append(f"{p.name}: 不在媒体根目录白名单内")
            continue
        if not p.is_file():
            problems.append(f"{p.name}: 磁盘上缺失")
            continue
        have = p.stat().st_size
        if have <= 0:
            problems.append(f"{p.name}: 0 字节空文件")
            continue
        if want > 0 and have != want:
            problems.append(f"{p.name}: 大小不符（aria2 报 {want}，磁盘 {have}）")
            continue
        ok_paths.append(str(p))
    ids = []
    if not problems and ok_paths:
        try:
            r = add_file_entries(data_dir, ok_paths, source="download")
            ids = [e["id"] for e in r["entries"]]
        except MediaError as e:            # 校验与落盘之间文件被动过等边角：整批拒绝
            problems.append(str(e))
    if problems or not ids:
        task["status"] = "error"
        task["error"] = "完成校验未过：" + ("；".join(problems) if problems else "没有可入库的媒体文件")
        task["media_ids"] = []
    else:
        task["media_ids"] = ids
        task["status"] = "done"


def _tell(cfg: dict, gid: str) -> dict:
    return _rpc(cfg, "aria2.tellStatus", [gid,
                                          ["status", "totalLength", "completedLength",
                                           "downloadSpeed", "bittorrent", "errorMessage",
                                           "files", "followedBy"]])


def refresh(data_dir: Path) -> dict:
    """按需轮询 aria2，更新任务进度、收完成入库。aria2 连不上时任务原样保留。

    磁力元数据交接（aria2.followedBy）：元数据 gid 完成（files 为空）≠ 下载完成；
    真正的文件下载在 followedBy 的新 gid 上——本函数保持任务 id 不变、把 task.gid
    换成新 gid 继续跟踪，暂停/继续/移除等控制操作因此自动指向实际下载。
    review-r1 补：done 却没有入库文件的旧任务也重查一次，自愈假完成。"""
    tasks = load_downloads(data_dir)
    cfg = load_config(data_dir)
    state = aria2_state(cfg)
    if state == "ok":
        for task in tasks:
            tracked = task.get("status") in ACTIVE_STATUSES + ("paused",)
            # 自愈两类：旧版假完成（done 无入库文件）；完成校验未过（aria2 侧已 complete，
            # 只是文件校验没过——修好后 refresh 重查即可，任务与库不重置；aria2 真错误仍冻结）
            heal = (task.get("status") == "done" and not task.get("media_ids")) \
                or (task.get("status") == "error" and str(task.get("error") or "").startswith("完成校验未过"))
            if not tracked and not heal:
                continue
            try:
                st = _tell(cfg, task["gid"])
                fb = [str(g) for g in (st.get("followedBy") or [])]
                if fb and fb[-1] != task["gid"]:
                    task["gid"] = fb[-1]
                    task["meta_phase"] = "followed"   # 已从元数据交接进实际下载（可观测）
                    st = _tell(cfg, task["gid"])
            except Aria2Error as e:
                if e.kind == "bad_response":
                    task["status"], task["error"] = "error", str(e)
                    task["updated_at"] = _now()
                continue  # unreachable：整轮放弃更干净，但逐任务试可让坏 gid 先暴露；无连接时全部 continue
            ast = str(st.get("status") or "")
            bt = st.get("bittorrent") or {}
            info = (bt.get("info") or {}) if isinstance(bt, dict) else {}
            if info.get("name") and task["uri"].startswith("magnet:"):
                task["name"] = str(info["name"])
            task["size"] = int(st.get("totalLength") or 0)
            task["completed"] = int(st.get("completedLength") or 0)
            task["speed"] = int(st.get("downloadSpeed") or 0)
            task["error"] = str(st.get("errorMessage") or "")
            if ast == "complete":
                _harvest(data_dir, task, st)
            elif ast in ("active", "waiting", "paused"):
                task["status"] = ast
            elif ast == "error":
                task["status"] = "error"
            elif ast == "removed":
                task["status"] = "error"
                task["error"] = task["error"] or "任务在 aria2 里被移除"
            task["updated_at"] = _now()
        save_downloads(data_dir, tasks)
    return downloads_view(data_dir, state=state)


def downloads_view(data_dir: Path, state: str | None = None) -> dict:
    cfg = load_config(data_dir)
    tasks = [t for t in load_downloads(data_dir) if isinstance(t, dict)]
    if state is None:
        state = aria2_state(cfg)
    return {"tasks": tasks, "aria2": {**masked_aria2(cfg), "state": state}}


def overview(data_dir: Path) -> dict:
    lib = list_library(data_dir)
    cfg = load_config(data_dir)
    state = aria2_state(cfg)
    return {"library": lib,
            "downloads": {"tasks": [t for t in load_downloads(data_dir) if isinstance(t, dict)],
                          "aria2": {**masked_aria2(cfg), "state": state}},
            "roots": [str(r) for r in normalize_roots(cfg, data_dir)],
            "inbox": str(_inbox_of(cfg, data_dir))}


# ---------------------------------------------------------------- Range 流式

def parse_range(header: str | None, size: int) -> tuple[int, int] | str | None:
    """→ (start, end) 含端点；None=没有/不支持的 Range（整文件 200）；"invalid"=416。"""
    if not header:
        return None
    m = re.match(r"^bytes=(\d*)-(\d*)$", header.strip())
    if not m or (m.group(1) == "" and m.group(2) == ""):
        return None  # 多段 Range（带逗号）与空 Range 都按整文件给
    if size <= 0:
        return "invalid"
    if m.group(1) == "":            # bytes=-N 后缀语义
        n = int(m.group(2))
        if n == 0:
            return "invalid"
        start = max(0, size - n)
        return (start, size - 1)
    start = int(m.group(1))
    if start >= size:
        return "invalid"
    end = size - 1 if m.group(2) == "" else min(int(m.group(2)), size - 1)
    if end < start:
        return "invalid"
    return (start, end)


def _iter_file(path: Path, start: int, end: int):
    with path.open("rb") as f:
        f.seek(start)
        left = end - start + 1
        while left > 0:
            n = min(CHUNK, left)
            chunk = f.read(n)
            if not chunk:
                break
            left -= len(chunk)
            yield chunk


def file_response(data_dir: Path, mid: str, range_header: str | None) -> StreamingResponse | FileResponse:
    entry = get_entry(data_dir, mid)
    p = Path(entry["path"])
    if not under_roots(p, normalize_roots(load_config(data_dir), data_dir)):
        raise MediaError("文件不在媒体根目录白名单内（可能根目录被改过）")
    if not p.is_file():
        raise MediaError("文件已不在磁盘上")
    size = p.stat().st_size
    etag = f'"m{int(p.stat().st_mtime_ns):x}-s{size:x}"'
    headers = {"Accept-Ranges": "bytes", "ETag": etag,
               "Content-Disposition": f"inline; filename*=UTF-8''{quote(p.name)}"}
    rng = parse_range(range_header, size)
    if rng == "invalid":
        return StreamingResponse(iter([]), status_code=416,
                                 headers={**headers, "Content-Range": f"bytes */{size}"})
    if rng is None:
        return StreamingResponse(_iter_file(p, 0, size - 1), headers=headers,
                                 media_type=content_type_of(p))
    start, end = rng
    return StreamingResponse(_iter_file(p, start, end), status_code=206,
                             headers={**headers, "Content-Range": f"bytes {start}-{end}/{size}"},
                             media_type=content_type_of(p))


# ---------------------------------------------------------------- HTTP 层（路由）

class UriBody(BaseModel):
    uri: str


class AddFileBody(BaseModel):
    path: str


class ConfigBody(BaseModel):
    aria2_url: str = ""
    aria2_secret: str = ""      # 留空＝保持原 secret 不变
    inbox: str = ""
    roots: list[str] = []


def router(data_dir: Path, frontend_dir: Path) -> APIRouter:
    r = APIRouter()

    def _media(e: MediaError) -> HTTPException:
        return HTTPException(status_code=400, detail=str(e))

    def _aria(e: Aria2Error) -> HTTPException:
        code = 503 if e.kind in ("not_configured", "unreachable") else 502
        return HTTPException(status_code=code, detail=str(e))

    @r.get("/media.js", include_in_schema=False)
    def media_js():
        return FileResponse(Path(frontend_dir) / "media.js", media_type="text/javascript")

    @r.get("/media.css", include_in_schema=False)
    def media_css():
        return FileResponse(Path(frontend_dir) / "media.css", media_type="text/css")

    @r.get("/api/media/overview")
    def api_overview():
        return overview(data_dir)

    @r.post("/api/media/refresh")
    def api_refresh():
        try:
            return refresh(data_dir)
        except MediaError as e:
            raise _media(e)
        except Aria2Error as e:
            raise _aria(e)

    @r.post("/api/media/downloads")
    def api_add_download(body: UriBody):
        try:
            add_uri(data_dir, body.uri)
        except MediaError as e:
            raise _media(e)
        except Aria2Error as e:
            raise _aria(e)
        return refresh(data_dir)

    @r.post("/api/media/downloads/{tid}/pause")
    def api_pause(tid: str):
        try:
            pause_task(data_dir, tid)
        except MediaError as e:
            raise _media(e)
        except Aria2Error as e:
            raise _aria(e)
        return refresh(data_dir)

    @r.post("/api/media/downloads/{tid}/resume")
    def api_resume(tid: str):
        try:
            resume_task(data_dir, tid)
        except MediaError as e:
            raise _media(e)
        except Aria2Error as e:
            raise _aria(e)
        return refresh(data_dir)

    @r.post("/api/media/downloads/{tid}/remove")
    def api_remove(tid: str):
        try:
            remove_task(data_dir, tid)
        except MediaError as e:
            raise _media(e)
        except Aria2Error as e:
            raise _aria(e)
        return refresh(data_dir)

    @r.post("/api/media/library/add-file")
    def api_add_file(body: AddFileBody):
        try:
            entry = add_file_entry(data_dir, body.path)
        except MediaError as e:
            raise _media(e)
        return {"entry": entry, "library": list_library(data_dir)}

    @r.delete("/api/media/library/{mid}")
    def api_remove_entry(mid: str):
        if not remove_entry(data_dir, mid):
            raise HTTPException(status_code=404, detail="库里没有这条媒体")
        return {"library": list_library(data_dir)}

    @r.get("/api/media/config")
    def api_get_config():
        cfg = load_config(data_dir)
        return {"aria2": masked_aria2(cfg), "inbox": str(cfg.get("inbox") or ""),
                "roots": [str(x) for x in normalize_roots(cfg, data_dir)]}

    @r.put("/api/media/config")
    def api_put_config(body: ConfigBody):
        cfg = load_config(data_dir)
        url = str(body.aria2_url or "").strip()
        if url and not re.match(r"^https?://\S+$", url):
            raise HTTPException(status_code=400, detail="aria2 RPC 地址要是 http(s)://…/jsonrpc 这种")
        if url or str(body.aria2_url or "").strip() == "":
            cfg["aria2"]["url"] = url
        if str(body.aria2_secret or ""):
            cfg["aria2"]["secret"] = str(body.aria2_secret)
        cfg["inbox"] = str(body.inbox or "").strip()
        roots = [s.strip() for s in (body.roots or []) if isinstance(s, str) and s.strip()]
        for s in roots:
            if not s.startswith("/"):
                raise HTTPException(status_code=400, detail="媒体根目录只收绝对路径")
        if roots:
            cfg["roots"] = roots
        save_config(data_dir, cfg)
        return api_get_config()

    @r.get("/api/media/file/{mid}")
    def api_file(mid: str, request: Request):
        try:
            return file_response(data_dir, mid, request.headers.get("range"))
        except MediaError as e:
            raise _media(e)

    return r
