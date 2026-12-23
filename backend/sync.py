"""tao v0.6 ·「同步到桌面」后端（经回环调 Syncthing REST，纯标准库 urllib）.

- Syncthing 管理面 http://127.0.0.1:8384，API Key 读 /run/syncthing-studio-apikey（0600，
  由 syncthing/up.sh 写出，tao 容器 :ro 挂载）；Key 绝不进源码/日志/审计/前端。
- 共享夹固定 ai-workspace（v0.7 起 sendreceive 双向，path=/share）；对外只暴露加/接纳/删与状态查询。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, List, Optional

SYNCTHING_URL = "http://127.0.0.1:8384"
KEY_PATH = "/run/syncthing-studio-apikey"
FOLDER_ID = "ai-workspace"
DEVICE_ID_RE = re.compile(r"^[A-Z0-9]{7}(-[A-Z0-9]{7}){7}$")  # 真实 Syncthing ID：8 组×7 位（连字符共 63 字符）
TIMEOUT = 8


class SyncError(Exception):
    """Syncthing 不可达或 REST 调用失败。"""


class SyncNotFound(Exception):
    """目标设备不在（待处理）列表里。"""


def _key() -> Optional[str]:
    try:
        k = Path(KEY_PATH).read_text(encoding="utf-8").strip()
        return k or None
    except OSError:
        return None


def apikey_available() -> bool:
    return _key() is not None


def _req(method: str, path: str, body: Any = None) -> Any:
    key = _key()
    if not key:
        raise SyncError("API Key 文件不可读")
    data = None
    headers = {"X-API-Key": key}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(SYNCTHING_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise SyncError(f"syncthing REST {method} {path} -> HTTP {e.code}") from e
    except (urllib.error.URLError, OSError) as e:
        raise SyncError(f"syncthing 不可达: {e}") from e
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


def _self_id() -> str:
    st = _req("GET", "/rest/system/status") or {}
    return st.get("myID") or ""


def _validate_device_id(device_id: str, self_id: str = "") -> None:
    if not isinstance(device_id, str) or not DEVICE_ID_RE.match(device_id):
        raise ValueError("设备 ID 格式不对（应为 7 组、每组 7 位大写字母数字，连字符分隔）")
    if self_id and device_id == self_id:
        raise ValueError("不能对自身的设备 ID 执行该操作")


def _restart_if_needed() -> bool:
    rr = _req("GET", "/rest/config/restart-required") or {}
    if rr.get("restartRequired"):
        _req("POST", "/rest/system/restart")
        return True
    return False


def _find_folder() -> Optional[dict]:
    for f in _req("GET", "/rest/config/folders") or []:
        if isinstance(f, dict) and f.get("id") == FOLDER_ID:
            return f
    return None


def _ensure_shared(device_id: str) -> None:
    folder = _find_folder()
    if folder is None:
        raise SyncError("共享夹 ai-workspace 不存在（syncthing 配置异常）")
    ids = [d.get("deviceID") for d in folder.get("devices", [])]
    if device_id not in ids:
        folder.setdefault("devices", []).append({"deviceID": device_id})
        _req("PUT", "/rest/config/folders/" + FOLDER_ID, folder)


def _pending_devices() -> dict:
    """GET /rest/cluster/pending/devices 在 v1.29 实测返回「以设备 ID 为键的字典」
    （形如 {"YUGIQ4F-…": {"name": …, "time": …}}），没有 "devices" 包装层；
    为兼容可能的包装形态，两种结构都认。"""
    data = _req("GET", "/rest/cluster/pending/devices")
    if isinstance(data, dict):
        inner = data.get("devices")
        if isinstance(inner, dict):
            return inner
        return data
    return {}


def get_status() -> dict:
    out: dict[str, Any] = {
        "enabled": False,
        "my_device_id": "",
        "folder": {"id": FOLDER_ID, "label": "AI工作区", "share_type": "sendreceive",
                   "path": "/share"},
        "devices": [],
        "pending": [],
        "error": "",
    }
    if not _key():
        out["error"] = "API Key 文件不可读（/run/syncthing-studio-apikey 未挂载）"
        return out
    try:
        st = _req("GET", "/rest/system/status") or {}
        my_id = st.get("myID") or ""
        conns = (_req("GET", "/rest/system/connections") or {}).get("connections", {}) or {}
        devs = _req("GET", "/rest/config/devices") or []
        folder = _find_folder()
        pending = _pending_devices()
    except SyncError as e:
        out["error"] = str(e)
        return out
    out["enabled"] = True
    out["my_device_id"] = my_id
    if isinstance(folder, dict):
        out["folder"] = {
            "id": FOLDER_ID,
            "label": folder.get("label") or "AI工作区",
            "share_type": folder.get("type") or "sendreceive",
            "path": folder.get("path") or "/share",
        }
    for d in devs:
        if not isinstance(d, dict):
            continue
        did = d.get("deviceID") or ""
        c = conns.get(did, {}) or {}
        out["devices"].append({
            "device_id": did,
            "name": d.get("name") or "",
            "address": c.get("address") or "",
            "connected": bool(c.get("connected")),
            "paused": bool(d.get("paused")),
            "client_version": c.get("clientVersion") or "",
            "self": did == my_id,
        })
    for pid, info in pending.items():
        info = info or {}
        out["pending"].append({
            "device_id": pid,
            "name": info.get("name") or "",
            "address": info.get("address") or "",
            "time": info.get("time") or "",
        })
    out["pending"].sort(key=lambda p: p.get("time") or "")
    return out


def add_device(device_id: str, name: str) -> dict:
    my = _self_id()
    _validate_device_id(device_id, my)
    clean_name = (name or "").strip()[:80] or "桌面设备"
    devs = _req("GET", "/rest/config/devices") or []
    if any(isinstance(d, dict) and d.get("deviceID") == device_id for d in devs):
        _ensure_shared(device_id)  # 幂等：已在设备列表则只确保共享
        _restart_if_needed()
        return {"ok": True, "already": True}
    dev = {
        "deviceID": device_id,
        "name": clean_name,
        "addresses": ["dynamic"],
        "autoAcceptFolders": False,
        "introducer": False,
        "paused": False,
    }
    _req("POST", "/rest/config/devices", dev)
    _ensure_shared(device_id)
    _restart_if_needed()
    return {"ok": True, "already": False}


def accept_device(device_id: str) -> dict:
    _validate_device_id(device_id)
    pend = _pending_devices()
    if device_id not in pend:
        raise SyncNotFound("待处理列表里没有这台设备")
    info = pend.get(device_id) or {}
    name = (info.get("name") or "").strip() or "桌面设备"
    r = add_device(device_id, name)
    return {"ok": True, "name": name, "already": r.get("already", False)}


def remove_device(device_id: str) -> dict:
    my = _self_id()
    _validate_device_id(device_id, my)  # 同时挡下对自身 ID 的移除
    devs = _req("GET", "/rest/config/devices") or []
    if not any(isinstance(d, dict) and d.get("deviceID") == device_id for d in devs):
        return {"ok": True, "removed": False}
    # 注意：syncthing 的 PUT /rest/config/devices 只增改、忽略移除，
    # 必须用单设备 DELETE 端点（实测 v1.29，列表 PUT 移除被静默丢弃）
    _req("DELETE", "/rest/config/devices/" + device_id)
    folder = _find_folder()
    if folder is not None:
        folder["devices"] = [
            d for d in folder.get("devices", []) if d.get("deviceID") != device_id
        ]
        _req("PUT", "/rest/config/folders/" + FOLDER_ID, folder)
    _restart_if_needed()
    return {"ok": True, "removed": True}
