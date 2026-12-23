"""tao v0.8 · WebDAV Class 1 ＋ 一次性挂载令牌（零新依赖）.

- 最小 WebDAV Class 1：OPTIONS/PROPFIND/PROPPATCH/MKCOL/GET(Range)/HEAD/PUT/DELETE/COPY/MOVE。
  不实现 LOCK/UNLOCK（路由方法表里不声明 → Starlette 自动 405）；根固定 /share。
- 路径硬约束：unquote 后 posixpath.normpath → Path("/share", rel).resolve() 必须
  is_relative_to("/share")；含 ..、空字节、指向 /share 外的符号链接一律 403；
  .stfolder/.stignore/Tao.md 及迁移期旧名 CLAUDE.md/claude.md 对 WebDAV 不可见
  （列表不列、直访 404）。
- 一次性挂载令牌：复用 auth._sign/_b64（HMAC-SHA256），形如 mt_<payload>.<sig>；
  payload {"tid": 12字节hex, "exp": epoch, "name": 设备名}；内存表 _MOUNT_TOKENS
  记 tid→{name,exp,revoked,last_used,hits}；校验（签名＋未过期＋未吊销）失败一律 403
  （不区分原因，防探测）。不用 Cookie、不用 Basic Auth——挂载命令里不出现用户口令。
- 审计：mount.dav_access（tid、方法、路径仅前两级、状态码；采样 1/20 或仅非 2xx），
  绝不记令牌明文。token_create/token_revoke 由 main.py 侧记（含来源 IP）。
"""

from __future__ import annotations

import json
import mimetypes
import os
import posixpath
import re
import secrets
import shutil
import threading
import time
from email.utils import formatdate
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape as xesc

from fastapi import APIRouter, Request
from fastapi.responses import Response

from . import auth

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
_AUDIT_PATH = APP_DIR / "data" / "audit.jsonl"

DAV_ROOT = Path("/share")
# v0.13：保险箱与绑定信息对桌面文件盘不可见（sops 目录、age 公钥、加密私钥、飞书绑定）
# v0.15：迁移归档 feishu.env.sops.migrated 一并隐藏（不落 .sops 后缀，精确名兜住）
# UX20-1：Tao.md 正式隐藏；CLAUDE.md/claude.md 为迁移期兼容隐藏条目
HIDDEN_NAMES = {".stfolder", ".stignore", "Tao.md", "CLAUDE.md", "claude.md",
                "sops", ".age.pub", "age.key.age", "feishu.json",
                "feishu.env.sops.migrated"}

DEFAULT_TTL_S = 2 * 3600
MAX_TTL_S = 12 * 3600
MIN_TTL_S = 60

_ALLOW = "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, MKCOL, COPY, MOVE"
_DAV_METHODS = [
    "OPTIONS", "PROPFIND", "PROPPATCH", "MKCOL", "GET", "HEAD",
    "PUT", "DELETE", "COPY", "MOVE",
]

router = APIRouter()

# --------------------------------------------------------------- 一次性挂载令牌

_LOCK = threading.Lock()
_MOUNT_TOKENS: dict[str, dict[str, Any]] = {}
_dav_seq = 0


def _audit(action: str, detail: Any) -> None:
    try:
        _AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "action": action,
            "pane_id": "",
            "detail": detail,
        }
        with _AUDIT_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def create_mount_token(device_name: str, ttl_s: Optional[int] = None) -> dict:
    """生成 mt_<payload>.<sig>；明文只在返回值里出现一次，表里只存元数据。"""
    tid = secrets.token_hex(12)
    ttl = min(max(int(ttl_s or DEFAULT_TTL_S), MIN_TTL_S), MAX_TTL_S)
    exp = int(time.time()) + ttl
    name = (device_name or "").strip()[:80] or "未命名设备"
    payload = auth._b64(json.dumps({"tid": tid, "exp": exp, "name": name}, ensure_ascii=False).encode("utf-8"))
    token = "mt_" + payload + "." + auth._sign(payload)
    with _LOCK:
        _MOUNT_TOKENS[tid] = {
            "name": name, "exp": exp, "revoked": False,
            "last_used": None, "hits": 0,
        }
    return {"token": token, "tid": tid, "exp": exp, "name": name}


def list_tokens() -> list[dict]:
    now = time.time()
    with _LOCK:
        for tid in [t for t, r in _MOUNT_TOKENS.items() if r["exp"] <= now]:
            _MOUNT_TOKENS.pop(tid, None)
        return [
            {
                "tid": tid, "name": r["name"], "exp": r["exp"],
                "last_used": r["last_used"], "hits": r["hits"],
            }
            for tid, r in _MOUNT_TOKENS.items()
            if not r["revoked"]
        ]


def revoke_token(tid: str) -> bool:
    with _LOCK:
        row = _MOUNT_TOKENS.get(tid)
        if row is None:
            return False
        row["revoked"] = True
        return True


def check_mount_token(token: str) -> Optional[dict]:
    """校验 mt_<payload>.<sig>：签名＋未过期＋未吊销；任一失败一律 None（→403）。"""
    if not token or not token.startswith("mt_") or token.count(".") != 1:
        return None
    payload, sig = token[3:].split(".")
    if not payload or not sig:
        return None
    if not hmac_sig_ok(payload, sig):
        return None
    try:
        data = json.loads(auth._unb64(payload))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    tid, exp = data.get("tid"), data.get("exp")
    if not isinstance(tid, str) or not isinstance(exp, (int, float)):
        return None
    if time.time() >= exp:
        return None
    with _LOCK:
        row = _MOUNT_TOKENS.get(tid)
        if row is None or row["revoked"]:
            return None
        row["last_used"] = time.time()
        row["hits"] += 1
    return {"tid": tid, "exp": int(exp), "name": data.get("name") or row["name"]}


def hmac_sig_ok(payload: str, sig: str) -> bool:
    import hmac as _hmac
    try:
        return _hmac.compare_digest(
            auth._sign(payload).encode("ascii"), sig.encode("ascii")
        )
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------- 路径安全

def _is_vault_pattern(name: str) -> bool:
    """保险箱模式名：*.age／*.sops（config/ 下任意层级一律隐藏）。"""
    return name.endswith(".age") or name.endswith(".sops")


def _parts_vault_hidden(parts: list[str]) -> bool:
    """config/ 下任意层级命中密钥模式 → True（精确名已由 HIDDEN_NAMES 兜住）。"""
    return bool(parts) and parts[0] == "config" and any(_is_vault_pattern(p) for p in parts)


def resolve_dav_path(raw_rel: str) -> tuple[Optional[Path], Optional[int]]:
    """rel 路径 → (安全绝对路径, None) 或 (None, 403/404)。"""
    rel_in = unquote(raw_rel or "")
    if "\x00" in rel_in:
        return None, 403
    rel = posixpath.normpath(rel_in)
    if rel in ("/", "."):
        rel = ""
    if rel.startswith("/") or rel == ".." or rel.startswith("../"):
        return None, 403
    parts = [p for p in rel.split("/") if p]
    if any(p in HIDDEN_NAMES for p in parts):
        return None, 404
    if _parts_vault_hidden(parts):
        return None, 404
    target = (DAV_ROOT.joinpath(*parts)).resolve()
    try:
        if not target.is_relative_to(DAV_ROOT.resolve()):
            return None, 403
    except (OSError, ValueError):
        return None, 403
    return target, None


def resolve_dest(dest: str, token: str) -> tuple[Optional[Path], Optional[int]]:
    """Destination 头（绝对 URL 或绝对路径）→ 与请求同令牌下的安全路径。"""
    if not dest:
        return None, 400
    path = urlsplit(dest).path
    prefix = f"/dav/{token}"
    if not (path == prefix or path.startswith(prefix + "/")):
        return None, 502
    # 去掉前导 "/"：resolve_dav_path 期望相对路径（带 "/" 会被当绝对路径拒绝）
    return resolve_dav_path(path[len(prefix):].lstrip("/"))


# --------------------------------------------------------------- WebDAV 语义

def _is_hidden(p: Path) -> bool:
    if p.name in HIDDEN_NAMES:
        return True
    try:
        rel = p.resolve().relative_to(DAV_ROOT.resolve())
    except (OSError, ValueError):
        return False
    return _parts_vault_hidden(list(rel.parts))


def _http_date(mtime: float) -> str:
    return formatdate(mtime, usegmt=True)


def _prop_block(p: Path, is_dir: bool) -> str:
    bits = [
        f"<D:displayname>{xesc(p.name or 'AI工作区')}</D:displayname>",
        "<D:resourcetype><D:collection/></D:resourcetype>" if is_dir else "<D:resourcetype/>",
        f"<D:getlastmodified>{_http_date(p.stat().st_mtime)}</D:getlastmodified>",
    ]
    if is_dir:
        bits.append("<D:iscollection>1</D:iscollection>")
    else:
        st = p.stat()
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        bits.append(f"<D:getcontentlength>{st.st_size}</D:getcontentlength>")
        bits.append(f"<D:getcontenttype>{xesc(ctype)}</D:getcontenttype>")
    return "".join(bits)


def _response_entry(href: str, p: Path, is_dir: bool) -> str:
    return (
        "<D:response><D:href>" + xesc(href) + "</D:href>"
        "<D:propstat><D:prop>" + _prop_block(p, is_dir) +
        "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
    )


def _multistatus(entries: list[str]) -> Response:
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:multistatus xmlns:D="DAV:">' + "".join(entries) + "</D:multistatus>"
    )
    return Response(content=xml, status_code=207, media_type='application/xml; charset="utf-8"')


def _propfind(token: str, target: Path, depth: str) -> Response:
    depth = (depth or "0").strip().lower()
    if depth not in ("0", "1"):
        return Response(status_code=400, content="only Depth 0/1 supported")
    is_dir = target.is_dir()
    entries = []
    href_base = quote(f"/dav/{token}", safe="/")
    self_href = href_base + ("/" if is_dir else "")
    entries.append(_response_entry(self_href, target, is_dir))
    if depth == "1" and is_dir:
        try:
            children = sorted(target.iterdir(), key=lambda x: x.name)
        except OSError:
            children = []
        for c in children:
            if _is_hidden(c):
                continue
            href = quote(f"/dav/{token}/{c.relative_to(DAV_ROOT).as_posix()}", safe="/")
            entries.append(_response_entry(href, c, c.is_dir()))
    return _multistatus(entries)


def _proppatch(token: str, target: Path) -> Response:
    rel = target.relative_to(DAV_ROOT).as_posix()
    href = quote(f"/dav/{token}/{rel}", safe="/") if rel else quote(f"/dav/{token}/", safe="")
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:multistatus xmlns:D="DAV:"><D:response><D:href>' + xesc(href) +
        '</D:href><D:propstat><D:prop/><D:status>HTTP/1.1 200 OK</D:status>'
        "</D:propstat></D:response></D:multistatus>"
    )
    return Response(content=xml, status_code=207, media_type='application/xml; charset="utf-8"')


_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _parse_range(header: str, size: int) -> Optional[tuple[int, int]]:
    """单区间 Range；格式非法返回 None（→ 整文件 200）；越界返回空区间哨兵 (-1,-1)。"""
    m = _RANGE_RE.match((header or "").strip())
    if not m or (not m.group(1) and not m.group(2)):
        return None
    if m.group(1) == "":  # 后缀区间 bytes=-N
        n = int(m.group(2))
        if n == 0 or size == 0:
            return (-1, -1)
        start = max(0, size - n)
        return (start, size - 1)
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else size - 1
    if start >= size:
        return (-1, -1)
    return (start, min(end, size - 1))


# --------------------------------------------------------------- 主处理器

async def _dav(request: Request, token: str, dpath: str = "") -> Response:
    global _dav_seq
    info = check_mount_token(token)
    method = request.method.upper()

    def deny(status: int = 403) -> Response:
        _maybe_audit_dav(info, method, dpath, status)
        return Response(status_code=status, content=("forbidden" if status == 403 else ""))

    if info is None:
        # 无效令牌：一律 403，不区分原因（防探测）
        return deny(403)

    target, err = resolve_dav_path(dpath)
    if err is not None:
        return deny(err)

    status = 500
    try:
        if method == "OPTIONS":
            status = 200
            return _dav_audit(Response(
                status_code=200,
                headers={"DAV": "1", "Allow": _ALLOW, "MS-Author-Via": "DAV",
                         "Content-Length": "0"},
            ), info, method, dpath, status)

        if method == "PROPFIND":
            if not target.exists():
                status = 404
                return deny(404)
            resp = _propfind(token, target, request.headers.get("depth", "0"))
            return _dav_audit(resp, info, method, dpath, 207)

        if method == "PROPPATCH":
            if not target.exists():
                status = 404
                return deny(404)
            return _dav_audit(_proppatch(token, target), info, method, dpath, 207)

        if method in ("GET", "HEAD"):
            if target.is_dir():
                status = 404
                return deny(404)
            if not target.is_file():
                status = 404
                return deny(404)
            size = target.stat().st_size
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            headers = {
                "Accept-Ranges": "bytes",
                "Last-Modified": _http_date(target.stat().st_mtime),
                "ETag": f'"{int(target.stat().st_mtime * 1e9):x}-{size:x}"',
            }
            rng = _parse_range(request.headers.get("range", ""), size)
            if rng == (-1, -1):
                status = 416
                return deny(416)
            if rng is None:
                from fastapi.responses import FileResponse
                status = 200
                resp: Response = FileResponse(target, media_type=ctype, headers=headers)
                if method == "HEAD":
                    resp = Response(status_code=200, media_type=ctype,
                                    headers={**headers, "Content-Length": str(size)})
                return _dav_audit(resp, info, method, dpath, status)
            start, end = rng
            length = end - start + 1
            with target.open("rb") as f:
                f.seek(start)
                data = f.read(length)
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            status = 206
            resp = Response(content=data if method == "GET" else b"",
                            status_code=206, media_type=ctype, headers=headers)
            return _dav_audit(resp, info, method, dpath, status)

        if method == "PUT":
            if target.is_dir() or dpath.endswith("/"):
                status = 409
                return deny(409)
            parent = target.parent
            if not parent.is_dir():
                status = 409
                return deny(409)
            existed = target.exists()
            tmp = parent / f".davput-{secrets.token_hex(6)}"
            try:
                with tmp.open("wb") as f:
                    async for chunk in request.stream():
                        if chunk:
                            f.write(chunk)
                os.replace(tmp, target)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            status = 204 if existed else 201
            resp = Response(status_code=status)
            return _dav_audit(resp, info, method, dpath, status)

        if method == "MKCOL":
            if target.exists():
                status = 405
                return deny(405)
            if not target.parent.is_dir():
                status = 409
                return deny(409)
            target.mkdir()
            status = 201
            return _dav_audit(Response(status_code=201), info, method, dpath, 201)

        if method == "DELETE":
            if target == DAV_ROOT.resolve() or not target.exists():
                status = 403 if target == DAV_ROOT.resolve() else 404
                return deny(status)
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            status = 204
            return _dav_audit(Response(status_code=204), info, method, dpath, 204)

        if method in ("COPY", "MOVE"):
            dest, derr = resolve_dest(request.headers.get("destination", ""), token)
            if derr is not None:
                return deny(derr)
            root = DAV_ROOT.resolve()
            if dest == root or target == root:
                status = 403
                return deny(403)
            if not target.exists():
                status = 404
                return deny(404)
            if dest == target:
                status = 403
                return deny(403)
            if not dest.parent.is_dir():
                status = 409
                return deny(409)
            overwrite = (request.headers.get("overwrite", "T").upper() != "F")
            existed = dest.exists()
            if existed and not overwrite:
                status = 412
                return deny(412)
            if existed:
                if dest.is_dir():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            if target.is_dir():
                shutil.copytree(target, dest)
            else:
                shutil.copyfile(target, dest)
            if method == "MOVE":
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            status = 204 if existed else 201
            return _dav_audit(Response(status_code=status), info, method, dpath, status)

        # 其余方法（POST/LOCK/UNLOCK…）：路由方法表未声明，正常到不了这里
        status = 405
        return deny(405)
    except PermissionError:
        return deny(403)
    except OSError:
        return deny(404)


def _dav_audit(resp: Response, info: dict, method: str, dpath: str, status: int) -> Response:
    _maybe_audit_dav(info, method, dpath, status)
    return resp


def _maybe_audit_dav(info: Optional[dict], method: str, dpath: str, status: int) -> None:
    """采样 1/20 或仅非 2xx；只记 tid、方法、路径前两级、状态码（令牌明文绝不入审计）。"""
    global _dav_seq
    _dav_seq += 1
    if status < 300 and _dav_seq % 20 != 1:
        return
    levels = [p for p in (dpath or "").split("/") if p][:2]
    _audit("mount.dav_access", {
        "tid": info["tid"] if info else "?",
        "method": method,
        "path": "/".join(levels),
        "status": status,
    })


@router.api_route("/dav/{token}", methods=_DAV_METHODS)
async def dav_no_slash(request: Request, token: str) -> Response:
    return await _dav(request, token, "")


@router.api_route("/dav/{token}/{dpath:path}", methods=_DAV_METHODS)
async def dav_handler(request: Request, token: str, dpath: str) -> Response:
    return await _dav(request, token, dpath)


# --------------------------------------------------------------- 挂载命令

def build_instructions(mount_url: str) -> dict:
    """三平台 rclone 命令文本（与 README 第十七节第 3 条一致）。"""
    url = mount_url
    q_vol = "AI工作区"
    return {
        "windows": {
            "prereq": (
                "1) 安装 WinFsp：https://winfsp.dev/rel/ （用本页的一键挂载脚本会自动装；手动装的话装完重启电脑或重新登录）\n"
                "2) 安装 rclone：https://rclone.org/downloads/ 下载 windows-amd64 zip，"
                "解压得到 rclone.exe（可放进 PATH，或记住其完整路径）"
            ),
            "config": f"rclone config create studio webdav url={url} vendor=other pacer_min_sleep=0",
            "mount": (
                f'rclone mount studio: X: --vfs-cache-mode off --network-mode '
                f'--volname "{q_vol}" --dir-cache-time 5s --poll-interval 0\n'
                "（把 X: 换成你想用的盘符；保持窗口开着＝保持挂载，关闭窗口即卸载）"
            ),
            "unmount": (
                "rclone rc mount/unmount mount_point=X: || taskkill /IM rclone.exe /F\n"
                "（断开后若盘符仍在，请右键弹出，或执行本命令）"
            ),
        },
        "macos": {
            "prereq": (
                "1) brew install --cask macfuse  （按提示允许系统扩展）\n"
                "2) brew install rclone"
            ),
            "config": f"rclone config create studio webdav url={url} vendor=other pacer_min_sleep=0",
            "mount": (
                f'mkdir -p "$HOME/AI工作区" && rclone mount studio: "$HOME/AI工作区" '
                f"--vfs-cache-mode off --daemon --dir-cache-time 5s --poll-interval 0"
            ),
            "unmount": 'umount "$HOME/AI工作区" || diskutil unmount "$HOME/AI工作区"',
        },
        "linux": {
            "prereq": "安装 rclone 与 fuse3（发行版包管理器，如 apt install rclone fuse3）",
            "config": f"rclone config create studio webdav url={url} vendor=other pacer_min_sleep=0",
            "mount": (
                f'mkdir -p "$HOME/AI工作区" && rclone mount studio: "$HOME/AI工作区" '
                f"--vfs-cache-mode off --daemon --dir-cache-time 5s --poll-interval 0"
            ),
            "unmount": 'fusermount -u "$HOME/AI工作区"',
        },
    }
