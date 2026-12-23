"""tao v0.6 · 口令门禁（纯标准库，零新增依赖）.

- 会话令牌：b64(json{exp}).b64(HMAC-SHA256(secret, payload))；secret 每次进程启动
  secrets.token_bytes(32) 生成、仅存内存（容器重启全员重新登录）。
- Cookie：studio_session = <token>；HttpOnly; SameSite=Strict; Path=/; Max-Age=604800。
- 同来源 IP 连续 5 次口令失败锁 60 秒（内存计数，返回 429）。
- 口令只读环境变量 STUDIO_ADMIN_PASSWORD；不落地、不入日志与审计（只记来源 IP）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Optional

COOKIE_NAME = "studio_session"
COOKIE_MAX_AGE = 604800  # 7 天
FAIL_LOCK_LIMIT = 5
FAIL_LOCK_SECONDS = 60

_SECRET = secrets.token_bytes(32)

# {ip: [连续失败次数, 锁定截止 epoch]}
_fails: dict[str, list] = {}


def auth_required() -> bool:
    return os.environ.get("STUDIO_AUTH_REQUIRED", "1") != "0"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _sign(payload: str) -> str:
    return _b64(hmac.new(_SECRET, payload.encode("ascii"), hashlib.sha256).digest())


def issue_token(ttl: int = COOKIE_MAX_AGE) -> str:
    payload = _b64(json.dumps({"exp": int(time.time()) + ttl}).encode("utf-8"))
    return payload + "." + _sign(payload)


def check_token(token: Optional[str]) -> bool:
    if not token or token.count(".") != 1:
        return False
    payload, sig = token.split(".")
    if not payload or not sig:
        return False
    if not hmac.compare_digest(_sign(payload).encode("ascii"), sig.encode("ascii")):
        return False
    try:
        data = json.loads(_unb64(payload))
    except Exception:  # noqa: BLE001
        return False
    exp = data.get("exp") if isinstance(data, dict) else None
    return isinstance(exp, (int, float)) and time.time() < exp


def check_password(password: str) -> bool:
    want = os.environ.get("STUDIO_ADMIN_PASSWORD", "")
    if not want:  # 环境变量缺失 = 拒绝一切登录（fail closed）
        return False
    return hmac.compare_digest(str(password or "").encode("utf-8"), want.encode("utf-8"))


def locked(ip: str) -> bool:
    st = _fails.get(ip)
    return bool(st and st[1] and st[1] > time.time())


def lock_remaining(ip: str) -> int:
    st = _fails.get(ip)
    if st and st[1] and st[1] > time.time():
        return int(st[1] - time.time()) + 1
    return 0


def note_fail(ip: str) -> int:
    st = _fails.setdefault(ip, [0, 0.0])
    st[0] += 1
    if st[0] >= FAIL_LOCK_LIMIT:
        st[1] = time.time() + FAIL_LOCK_SECONDS
    return st[0]


def note_ok(ip: str) -> None:
    _fails.pop(ip, None)


def cookie_header(token: str) -> str:
    return (
        f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; Path=/; "
        f"Max-Age={COOKIE_MAX_AGE}"
    )


def clear_cookie_header() -> str:
    return f"{COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
