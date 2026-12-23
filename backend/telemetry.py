"""tao v0.3 · Token 配额与终端元数据遥测。

- get_quota(): 用容器内 ANTHROPIC_BASE_URL origin + ANTHROPIC_AUTH_TOKEN 调
  GET <origin>/api/monitor/usage/quota/limit（与宿主 mars-usage 同口径：
  limits[] 按 unit=3,number=5 取 5h 窗、unit=6,number=1 取周窗；
  used=currentValue、total=usage、used_pct=percentage、resetEpoch=nextResetTime/1000）。
  30 秒内存缓存，?refresh=1 强刷。返回体严禁含任何密钥。
- parse_terminal_meta(): 从 Claude 欢迎屏纯文本解析 model/effort/permission_mode。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request

from . import llm_launcher  # v0.21：环境里没有凭据时回退到首页启动器（README 三十四.5 第 9 条）

CACHE_TTL = 30.0
_quota_cache: tuple[float, dict] | None = None


def _credentials() -> tuple[str, str]:
    base = os.environ.get("ANTHROPIC_BASE_URL", "")
    token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")
    if base and token:
        return base.rstrip("/"), token
    return llm_launcher.current_creds()   # 启动器未就绪时回两个空串


def _relative_time(epoch_sec: float) -> str:
    """距 reset 倒计时紧凑文案（与 mars-usage relativeTime 同风格）。"""
    if not epoch_sec:
        return ""
    mins = int((epoch_sec - time.time()) / 60)
    if mins <= 0:
        return "now"
    hrs, rm = divmod(mins, 60)
    if hrs >= 48:
        return f"{hrs // 24}d{hrs % 24}h"
    if hrs >= 1:
        return f"{hrs}h{rm:02d}m"
    return f"{rm}m"


def _window_cell(limits: list, unit: int, number: int, window_sec: int) -> dict | None:
    l = next((x for x in limits if x.get("unit") == unit and x.get("number") == number), None)
    if not l:
        return None
    now = time.time()
    used_pct = float(l.get("percentage") or 0)
    reset_epoch = float(l.get("nextResetTime") or 0) / 1000
    remain_pct = 100.0 - used_pct
    remain_time_pct = max(0.0, min(100.0, ((reset_epoch - now) / window_sec) * 100)) if reset_epoch else None
    elapsed_raw = 100.0 - remain_time_pct if remain_time_pct is not None else None
    # diff_pct = 剩余用量% − 剩余时间%（raw 口径；负数=用量剩得比时间少=烧得比时间快，
    # 同 mars-usage：|diff| 以 ±10 为界定色）
    diff_raw = (remain_pct - remain_time_pct) if remain_time_pct is not None else None
    if (used_pct > 80 or (diff_raw is not None and diff_raw < -10)):
        level = "red"
    elif used_pct >= 60 or (diff_raw is not None and diff_raw <= 10):
        level = "yellow"
    else:
        level = "green"
    return {
        "used": float(l.get("currentValue") or 0),
        "total": float(l.get("usage") or 0),
        "remaining": max(0.0, float(l.get("usage") or 0) - float(l.get("currentValue") or 0)),
        "used_pct": round(used_pct, 1),
        "remaining_pct": round(remain_pct, 1),
        "time_elapsed_pct": round(elapsed_raw, 1) if elapsed_raw is not None else None,
        "diff_pct": round(diff_raw, 1) if diff_raw is not None else None,
        "reset_epoch": reset_epoch,
        "reset_in_text": _relative_time(reset_epoch),
        "level": level,
    }


def get_quota(force: bool = False) -> dict:
    global _quota_cache
    now = time.monotonic()
    if not force and _quota_cache and now - _quota_cache[0] < CACHE_TTL:
        return _quota_cache[1]
    base, token = _credentials()
    if not base or not token:
        out = {"ok": False, "error": "容器内未配置 ANTHROPIC_BASE_URL/AUTH_TOKEN"}
        _quota_cache = (now, out)
        return out
    origin = re.match(r"https?://[^/]+", base)
    url = (origin.group(0) if origin else base) + "/api/monitor/usage/quota/limit"
    try:
        req = urllib.request.Request(url, headers={"Authorization": token, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        limits = ((body.get("data") or {}).get("limits")) if isinstance(body, dict) else None
        if not isinstance(limits, list):
            raise ValueError("响应无 data.limits 字段")
        five_h = _window_cell(limits, 3, 5, 5 * 3600)
        week = _window_cell(limits, 6, 1, 7 * 86400)
        out = {
            "ok": True,
            "provider": "zhipu-glm",
            "five_hour": five_h,
            "weekly": week,
            "capsule": (
                f"⚡ GLM 5h 剩{round(100 - (five_h or {}).get('used_pct', 0))}%"
                f" · 周剩{round(100 - (week or {}).get('used_pct', 0))}%"
                f" ({(week or {}).get('diff_pct', 0):+})" if five_h and week else ""
            ),
            "seats": seat_token_totals(),
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    _quota_cache = (time.monotonic(), out)
    return out


def seat_token_totals() -> dict:
    """汇总沙箱全部活跃席位累计 tokens（读运行根 projects 下 JSONL）。

    sessions 按含 usage 的会话文件数计（一个 .jsonl 一个会话），turns 按
    含 usage 的 assistant 记录数计——绝不做逐行计数（首验打回缺陷）。
    运行根由 backend.runtime_paths 统一选址（UX20-2b2 规格 1）。
    """
    import glob

    totals = {"sessions": 0, "turns": 0, "input": 0, "output": 0,
              "cache_read": 0, "cache_creation": 0}
    from .runtime_paths import resolve_runtime_home
    home = str(resolve_runtime_home())
    for f in glob.glob(f"{home}/projects/*/*.jsonl"):
        file_turns = 0
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"usage"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    u = ((rec.get("message") or {}).get("usage")) if isinstance(rec, dict) else None
                    if not isinstance(u, dict):
                        continue
                    file_turns += 1
                    totals["input"] += int(u.get("input_tokens") or 0)
                    totals["output"] += int(u.get("output_tokens") or 0)
                    totals["cache_read"] += int(u.get("cache_read_input_tokens") or 0)
                    totals["cache_creation"] += int(u.get("cache_creation_input_tokens") or 0)
        except OSError:
            continue
        if file_turns:
            totals["sessions"] += 1
            totals["turns"] += file_turns
    totals["context_total"] = totals["input"] + totals["cache_read"] + totals["cache_creation"]
    return totals


MODEL_RE = re.compile(r"(glm-[0-9.]+(?:\[\d+m\])?|claude-[a-z0-9.-]+)", re.I)
EFFORT_RE = re.compile(r"effort[:\s]+(low|medium|high|max)", re.I)
PERM_RE = re.compile(r"(accept edits on|plan mode on|bypass permissions on|auto-accept)", re.I)


def parse_terminal_meta(plain_text: str) -> dict:
    """从 Claude 欢迎屏纯文本辅助解析 model/effort/permission_mode。"""
    meta: dict = {}
    m = MODEL_RE.search(plain_text or "")
    if m:
        meta["terminal_model"] = m.group(1)
    m = EFFORT_RE.search(plain_text or "")
    if m:
        meta["terminal_effort"] = m.group(1).lower()
    m = PERM_RE.search(plain_text or "")
    if m:
        meta["permission_mode"] = "acceptEdits" if "accept" in m.group(1).lower() else m.group(1)
    return meta
