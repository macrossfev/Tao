"""可插拔皮肤/人物包加载器与校验。"""

from __future__ import annotations

import json
import os
from pathlib import Path

PACKS_DIR = Path(os.environ.get("PACKS_DIR", "/app/packs"))

WORKBENCHES = ("tao-chat", "tao-code", "tao-multi")

REQUIRED_KEYS = {"id", "name", "description", "theme", "roles"}
REQUIRED_THEME_KEYS = {
    "--bg", "--panel", "--border", "--text", "--muted", "--accent", "--radius",
}
REQUIRED_ROLE_KEYS = {"display_name", "title", "avatars"}


def _validate(data: dict, source: Path) -> list[str]:
    errs: list[str] = []
    for k in REQUIRED_KEYS:
        if k not in data:
            errs.append(f"{source.name}: 缺少必填键 {k}")
    theme = data.get("theme", {})
    for k in REQUIRED_THEME_KEYS:
        if k not in theme:
            errs.append(f"{source.name}: theme 缺少 {k}")
    for rid, role in data.get("roles", {}).items():
        for k in REQUIRED_ROLE_KEYS:
            if k not in role:
                errs.append(f"{source.name}: 角色 {rid} 缺少 {k}")
    return errs


def list_packs() -> list[dict]:
    out: list[dict] = []
    if not PACKS_DIR.is_dir():
        return out
    for name in WORKBENCHES:
        d = PACKS_DIR / name
        pj = d / "pack.json"
        if not (d.is_dir() and pj.is_file()):
            continue
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            out.append({"id": d.name, "name": d.name, "error": f"pack.json 解析失败: {e}"})
            continue
        errs = _validate(data, pj)
        theme = data.get("theme", {})
        out.append(
            {
                "id": data.get("id", d.name),
                "name": data.get("name", d.name),
                "description": data.get("description", ""),
                "valid": not errs,
                "errors": errs,
                "roles_count": len(data.get("roles", {})),
                "theme_preview": {
                    k: theme.get(k) for k in ("--bg", "--accent", "--radius") if k in theme
                },
            }
        )
    return out


def get_pack(pack_id: str) -> dict | None:
    if pack_id not in WORKBENCHES:
        return None
    pj = PACKS_DIR / pack_id / "pack.json"
    if not pj.is_file():
        return None
    data = json.loads(pj.read_text(encoding="utf-8"))
    data.setdefault("id", pack_id)
    if data["id"] != pack_id:
        data["id"] = pack_id
    data["_validation_errors"] = _validate(data, pj)
    return data
