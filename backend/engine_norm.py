"""UX20-2b1（2026-12-20）：产品引擎标识唯一归一入口（main 与 seed 同源）。

产品自己的持久状态与启动契约统一为 tao；旧 seats 配置里的 claude 只作输入兼容
（读时内存归一，不批量重写用户文件）。真实前台进程与第三方协议字段（herdr 的
agent='claude' 等）是另一回事——实时证据不在本模块归一，照实上报。"""

from __future__ import annotations

CANONICAL = ("tao", "stopped")          # 新值域；纯终端 shell 由调用方原分支处理


def norm_engine(v: str | None, fallback: str = "tao") -> str:
    """engine 归一：旧 claude→tao、standby（旧假人值）→stopped；值域 tao|stopped。
    非法/空值回 fallback（默认 tao）；不认识的原样值（如 shell）由调用方各自分支处理。"""
    v = (v or "").strip().lower()
    if v == "standby":
        return "stopped"
    if v == "claude":                    # 旧引擎名：仅输入兼容，落库一律写 tao
        return "tao"
    if v in CANONICAL:
        return v
    return fallback


def normalize_seats(seats: dict) -> dict:
    """读旧 seats.json 的内存归一：仅把旧值（claude／standby）换成规范值并原址返回；
    其它字段与 pane/workspace/session ID 一律不动；shell／stopped／tao 保持原样。"""
    for seat in (seats or {}).values():
        if not isinstance(seat, dict):
            continue
        v = (seat.get("engine") or "").strip().lower()
        if v in ("claude", "standby"):
            seat["engine"] = norm_engine(v)
    return seats
