"""tao v0.3 · 沙箱内轻量工单板。

持久化 /app/data/workorders.json。字段：id, workspace_id, workspace_label,
from_pane_id, from_label, to_pane_id, to_label, title, body,
status[queued/running/receipt_pending/accepted/rejected], created_at, updated_at, note。
严禁触碰宿主 workmode-inflight。
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

WO_PATH = Path("/app/data/workorders.json")
_LOCK = threading.Lock()
STATUSES = ("queued", "running", "receipt_pending", "accepted", "rejected")


def _load() -> list[dict]:
    try:
        data = json.loads(WO_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items: list[dict]) -> None:
    WO_PATH.parent.mkdir(parents=True, exist_ok=True)
    WO_PATH.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def list_orders(workspace_id: str | None = None, status: str | None = None) -> list[dict]:
    items = _load()
    if workspace_id:
        items = [w for w in items if w.get("workspace_id") == workspace_id]
    if status:
        items = [w for w in items if w.get("status") == status]
    return sorted(items, key=lambda w: w.get("created_at", ""), reverse=True)


def create_order(**fields) -> dict:
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    wo = {
        "id": f"WO-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}",
        "workspace_id": fields.get("workspace_id", ""),
        "workspace_label": fields.get("workspace_label", ""),
        "from_pane_id": fields.get("from_pane_id", ""),
        "from_label": fields.get("from_label", ""),
        "to_pane_id": fields.get("to_pane_id", ""),
        "to_label": fields.get("to_label", ""),
        "title": fields.get("title", ""),
        "body": fields.get("body", ""),
        "status": "queued",
        "created_at": now,
        "updated_at": now,
        "note": fields.get("note", ""),
    }
    with _LOCK:
        items = _load()
        items.insert(0, wo)
        _save(items)
    return wo


def update_order(wo_id: str, status: str | None = None, note: str | None = None) -> dict | None:
    with _LOCK:
        items = _load()
        wo = next((w for w in items if w.get("id") == wo_id), None)
        if wo is None:
            return None
        if status:
            if status not in STATUSES:
                raise ValueError(f"非法状态: {status}（允许 {STATUSES}）")
            wo["status"] = status
        if note is not None:
            wo["note"] = note
        wo["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        _save(items)
    return wo
