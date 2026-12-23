#!/usr/bin/env python3
"""v0.25.0 第 45 班线 Q（README 四十.16.3、16.4）：对话里传文件的后端。

收哪些、怎么认、暂存与挪进 /share/上传、话怎么组怎么认，规则全在 README
四十.16.3／16.4；接口层的路由在 main.py，这里只放规则本体。出错的 detail
原文逐字照 16.3。MAX_BYTES、MAX_FILES、STAGE_DIR、SHARE_UPLOAD_DIR 是模块级
变量，单测整目录换到临时目录。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

from fastapi import HTTPException

APP_DIR = Path(os.environ.get("APP_DIR", "/app"))
AUDIT_PATH = APP_DIR / "data" / "audit.jsonl"

MAX_BYTES = 50 * 1024 * 1024      # 单个文件上限（50 MB）
MAX_FILES = 9                     # 一句话最多带几个
MAX_NAME = 120                    # 清洗后的文件名上限（保后缀）
STALE_SECONDS = 48 * 3600         # 暂存文件没人发的保质期
STAGE_DIR = APP_DIR / "data" / "uploads"          # 暂存区
SHARE_UPLOAD_DIR = Path("/share/上传")             # 发话后挪进去的地方

SENTINEL = "请看看我传的文件。"
HEADER_RE = re.compile(r"^【附件】(\d+) 个文件（工作台自动附上）：$")
ITEM_RE = re.compile(r"^(\d+)\. (.+)$")
HINT = ("（附件读法：文本和图片用 Read 工具直接打开；"
        "Word／Excel／PPT／PDF 在终端运行 studio-read \"文件路径\" 读出文字。）")

KIND_SUFFIXES = {
    "image": ("jpg", "jpeg", "png", "gif", "webp"),
    "pdf": ("pdf",),
    "word": ("docx",),
    "excel": ("xlsx",),
    "ppt": ("pptx",),
    "text": ("txt", "md", "csv", "tsv", "json", "xml", "html", "htm", "log",
             "yaml", "yml", "ini", "toml", "py", "js", "ts", "sh", "bat",
             "sql", "tex", "r"),
}
TYPE_NAMES = {"image": "图片", "pdf": "PDF", "word": "Word 文档",
              "excel": "Excel 表格", "ppt": "PPT", "text": "文本文件"}
OLD_SUFFIX_DETAILS = {
    "doc": "这是老版本的 Word 文件（.doc）：用 Word 打开后另存为 .docx 再传，或者放进工作文件夹。",
    "xls": "这是老版本的 Excel 表格（.xls）：用 Excel 打开后另存为 .xlsx 再传，或者放进工作文件夹。",
    "ppt": "这是老版本的 PPT（.ppt）：用 PowerPoint 打开后另存为 .pptx 再传，或者放进工作文件夹。",
}
NOT_ACCEPTED_DETAIL = "这种文件这里先收不了，先放进工作文件夹，再跟伙伴说文件名。"
MISMATCH_DETAIL = ("这个文件打不开，不像真正的{kind}文件（可能改过后缀，"
                   "或者没下载完）。换一个再传。")
MISSING_DETAIL = "有个文件没传上来，去掉它再发"
MOVE_DETAIL = "文件存不进工作文件夹，没发出去"
REMOVE_DETAIL = "这个待发文件不在了，刷新一下再看看。"
EMPTY_DETAIL = "这是个空文件（0 字节），没法传。"
NO_NAME_DETAIL = "没收到文件名，换个方式再传一次。"

_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class MoveError(Exception):
    """挪进 /share/上传 失败（磁盘满、权限等）——路由翻成 507。"""


def audit(action: str, pane_id: str = "", detail: Any = None) -> None:
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "action": action,
               "pane_id": pane_id, "detail": detail}
        with AUDIT_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 类型与名字

def suffix_of(name: str) -> str:
    s = str(name or "")
    return s.rsplit(".", 1)[-1].lower() if "." in s else ""


def kind_of(name: str) -> str | None:
    """按后缀认类型（不分大小写）；不收的后缀回 None。"""
    suf = suffix_of(name)
    for kind, sufs in KIND_SUFFIXES.items():
        if suf in sufs:
            return kind
    return None


def clean_name(raw: str) -> str:
    """文件名清洗（16.3）：取最后一段（\\ 也当分隔符）、去控制字符、去开头的
    点和空格、最长 120 字（保后缀）；._ 开头的不要，洗完是空的回空串。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = s.replace("\\", "/").rsplit("/", 1)[-1]
    s = "".join(ch for ch in s if ord(ch) >= 32 and ord(ch) != 127)
    if s.startswith("._"):
        raise HTTPException(status_code=400, detail="这个文件名不合适，改个名再传。")
    s = s.lstrip(". ")
    if not s:
        return ""
    if len(s) > MAX_NAME:
        dot = s.rfind(".")
        if dot > 0:
            suf = s[dot:]
            keep = MAX_NAME - len(suf)
            s = (s[:keep] + suf) if keep > 0 else s[:MAX_NAME]
        else:
            s = s[:MAX_NAME]
    return s


# ---------------------------------------------------------------- 内容核对

def check_bytes(kind: str, path, name: str = "") -> None:
    """后缀要和内容对得上（16.3 规则 2）；对不上抛 415。

    后缀取**清洗后的原文件名**（补做 1：暂存文件是 16 位号、没有后缀，不能拿
    它认格式——真图片曾因此全被 415 拦下）。"""
    suf = suffix_of(name) if name else suffix_of(str(path))
    ok = False
    if kind == "image":
        ok = _check_image(path, suf)
    elif kind == "pdf":
        ok = _check_pdf(path)
    elif kind in ("word", "excel", "ppt"):
        ok = _check_office(kind, path)
    elif kind == "text":
        ok = _check_text(path)
    if not ok:
        raise HTTPException(
            status_code=415,
            detail=MISMATCH_DETAIL.format(kind=TYPE_NAMES[kind]))


def _check_image(path, suf: str) -> bool:
    from PIL import Image  # noqa: PLC0415
    want = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG",
            "gif": "GIF", "webp": "WEBP"}.get(suf)
    if want is None:
        return False
    try:
        with Image.open(path) as img:
            if (img.format or "") != want:
                return False
            img.verify()
        return True
    except Exception:  # noqa: BLE001
        return False


def _check_pdf(path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(5) == b"%PDF-"
    except OSError:
        return False


def _check_office(kind: str, path) -> bool:
    want = {"word": "word/", "excel": "xl/", "ppt": "ppt/"}[kind]
    try:
        with zipfile.ZipFile(path) as zf:
            return any(n.startswith(want) for n in zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def _check_text(path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192)
    except OSError:
        return False
    if not head or b"\x00" in head:
        return False
    return _decodable(head)


def _decodable(head: bytes) -> bool:
    """按 UTF-8 或 GB18030 解得开；尾部 4 字节内多字节字符被 8 KB 截断不算解不开。"""
    for enc in ("utf-8", "gb18030"):
        try:
            head.decode(enc)
            return True
        except UnicodeDecodeError as e:
            if e.start >= len(head) - 4:
                return True
    return False


# ---------------------------------------------------------------- 暂存区

def sweep_stale() -> int:
    """清暂存区里超过 48 小时没人发的文件（启动时和每次上传时顺手清）。"""
    n = 0
    if not STAGE_DIR.is_dir():
        return n
    cutoff = time.time() - STALE_SECONDS
    for f in STAGE_DIR.iterdir():
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


def size_detail(n: int) -> str:
    return (f"这个文件有 {n / (1024 * 1024):.1f} MB，太大了（一个文件最大 50 MB）。"
            "压缩一下、拆开传，或者放进工作文件夹。")


def stage(pane_id: str, data: bytes, name: str) -> dict:
    """收一个附件：清洗名字、认类型、存暂存区（旁挂同名 .json）。"""
    if not data:
        raise HTTPException(status_code=400, detail=EMPTY_DETAIL)
    cleaned, kind = _accept_name(name)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STAGE_DIR / f".w45tmp-{secrets.token_hex(8)}"
    tmp.write_bytes(data)
    try:
        return _finish_stage(pane_id, tmp, cleaned, kind)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _accept_name(name: str) -> tuple[str, str]:
    cleaned = clean_name(name)
    if not cleaned:
        raise HTTPException(status_code=400, detail=NO_NAME_DETAIL)
    kind = kind_of(cleaned)
    if kind is None:
        suf = suffix_of(cleaned)
        if suf in OLD_SUFFIX_DETAILS:
            raise HTTPException(status_code=415, detail=OLD_SUFFIX_DETAILS[suf])
        raise HTTPException(status_code=415, detail=NOT_ACCEPTED_DETAIL)
    return cleaned, kind


def _finish_stage(pane_id: str, tmp: Path, cleaned: str, kind: str) -> dict:
    uid = secrets.token_hex(8)
    dest = STAGE_DIR / uid
    os.replace(tmp, dest)
    try:
        if dest.stat().st_size == 0:
            raise HTTPException(status_code=400, detail=EMPTY_DETAIL)
        check_bytes(kind, dest, cleaned)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    size = dest.stat().st_size
    rec = {"id": uid, "pane_id": pane_id, "name": cleaned, "size": size,
           "kind": kind, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    (STAGE_DIR / f"{uid}.json").write_text(
        json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    audit("pane.upload", pane_id,
          {"id": uid, "name": cleaned, "size": size, "kind": kind})
    return {"ok": True, "upload": {"id": uid, "name": cleaned,
                                   "size": size, "kind": kind}}


async def _drain(request: Any) -> None:
    """提前回错之前把请求体边读边丢（不落盘），最多读到 2×MAX_BYTES 就停——
    不掐连接，浏览器才收得到那句人话（补做二 1）。读丢失败不挡回错。"""
    cap = 2 * MAX_BYTES
    got = 0
    try:
        async for chunk in request.stream():
            got += len(chunk)
            if got > cap:
                return
    except Exception:  # noqa: BLE001
        pass


async def handle_upload(pane_id: str, request: Any, name: str) -> dict:
    """上传接口主体（16.3）：名字先审——空名、不收的后缀、老格式先判出 400／415；
    Content-Length 超了判出 413。这三种提前回错之前先把正文边读边丢（最多
    2×MAX_BYTES，补做二 1），不然浏览器还在传就被掐断、收不到那句人话。
    没长度的正文边收边数（写暂存），超了就停、删掉暂存。不看 Content-Type。"""
    sweep_stale()
    early: HTTPException | None = None
    cleaned = kind = ""
    try:
        cleaned, kind = _accept_name(name)
    except HTTPException as e:
        early = e
    if early is None:
        cl = (request.headers.get("content-length") or "").strip()
        if cl.isdigit() and int(cl) > MAX_BYTES:
            early = HTTPException(status_code=413, detail=size_detail(int(cl)))
    if early is not None:
        await _drain(request)
        raise early
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STAGE_DIR / f".w45tmp-{secrets.token_hex(8)}"
    total = 0
    try:
        with tmp.open("wb") as fh:
            async for chunk in request.stream():
                fh.write(chunk)
                total += len(chunk)
                if total > MAX_BYTES:
                    raise HTTPException(status_code=413, detail=size_detail(total))
        return _finish_stage(pane_id, tmp, cleaned, kind)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _load_stage(uid: str) -> dict | None:
    if not _ID_RE.match(str(uid or "")):
        return None
    side = STAGE_DIR / f"{uid}.json"
    data = STAGE_DIR / str(uid)
    if not side.is_file() or not data.is_file():
        return None
    try:
        rec = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def dedupe_ids(ids: list) -> list[str]:
    out: list[str] = []
    for i in ids or []:
        i = str(i)
        if i not in out:
            out.append(i)
    return out


def take(pane_id: str, ids: list) -> list[dict]:
    """发话前核对附件（16.3 规则 5 的③）：重复只算一个；有不存在的、别的格的、
    已经发过的回 404；超过 9 个回 400。"""
    ids = dedupe_ids(ids)
    if len(ids) > MAX_FILES:
        raise HTTPException(status_code=400,
                            detail=f"一次最多带 {MAX_FILES} 个文件，先少发几个。")
    recs = []
    for i in ids:
        rec = _load_stage(i)
        if rec is None or rec.get("pane_id") != pane_id:
            raise HTTPException(status_code=404, detail=MISSING_DETAIL)
        recs.append(rec)
    return recs


def remove(pane_id: str, uid: str) -> dict:
    """去掉一个没发出的附件（16.3）：不存在、不是这一格的、已经发过 → 404。"""
    rec = _load_stage(uid)
    if rec is None or rec.get("pane_id") != pane_id:
        raise HTTPException(status_code=404, detail=REMOVE_DETAIL)
    try:
        (STAGE_DIR / str(uid)).unlink(missing_ok=True)
        (STAGE_DIR / f"{uid}.json").unlink(missing_ok=True)
    except OSError:
        pass
    audit("pane.upload_remove", pane_id, {"id": str(uid)})
    return {"ok": True, "id": str(uid)}


# ---------------------------------------------------------------- 挪进 /share/上传

def _short_of(session_id: str) -> str:
    s = re.sub(r"[^0-9A-Za-z-]", "", str(session_id or ""))[:8]
    return s or "新对话"


def _unique_path(d: Path, name: str) -> Path:
    if not (d / name).exists():
        return d / name
    stem, dot, suf = name.rpartition(".")
    n = 2
    while True:
        cand = f"{stem} ({n}){dot}{suf}" if dot else f"{name} ({n})"
        if not (d / cand).exists():
            return d / cand
        n += 1


def move_in_all(recs: list[dict], session_id: str) -> list[dict]:
    """把这一句的全部附件挪进 /share/上传/〈日期〉-〈会话短号〉/（补做 4）：
    两步走——先把全部拷成目标目录下的 .w45part-〈号〉，都拷成了再逐个改成
    正式名（原名保留、重名加「 (2)」）；中途任何一个失败就删掉已拷的、暂存
    原样留着，抛 MoveError（路由翻 507，一个字不发）。全成了才删暂存与旁挂
    .json。"""
    day = time.strftime("%Y%m%d")
    d = SHARE_UPLOAD_DIR / f"{day}-{_short_of(session_id)}"
    token = secrets.token_hex(8)
    parts: list[tuple[Path, dict]] = []
    renamed: list[Path] = []
    try:
        d.mkdir(parents=True, exist_ok=True)
        for rec in recs:
            part = d / f".w45part-{token}-{rec['id']}"
            shutil.copyfile(STAGE_DIR / rec["id"], part)
            parts.append((part, rec))
        moved = []
        for part, rec in parts:
            dest = _unique_path(d, rec["name"])
            os.replace(part, dest)
            renamed.append(dest)
            moved.append({**rec, "path": str(dest)})
    except (OSError, shutil.Error) as e:
        for part, _rec in parts:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        for dest in renamed:
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
        raise MoveError(str(e)) from e
    for rec in moved:
        try:
            (STAGE_DIR / rec["id"]).unlink(missing_ok=True)
            (STAGE_DIR / f"{rec['id']}.json").unlink(missing_ok=True)
        except OSError:
            pass
    return moved


def move_in(rec: dict, session_id: str) -> dict:
    """挪一个（单附件即全部，语义同 move_in_all）。"""
    return move_in_all([rec], session_id)[0]


# ---------------------------------------------------------------- 话的组与认

def build_message(text: str, moved: list[dict]) -> str:
    """人的话（没打字补一句）＋空行＋附件抬头＋每行「序号. 完整路径」＋读法。"""
    body = (text or "").strip() or SENTINEL
    lines = [body, "", f"【附件】{len(moved)} 个文件（工作台自动附上）："]
    lines += [f"{i}. {m['path']}" for i, m in enumerate(moved, 1)]
    lines.append(HINT)
    return "\n".join(lines)


def split_message(text: str) -> tuple[str, list | None]:
    """认附件段（16.4）：从最后一个抬头行起，往后恰好 N 行都是
    「序号. /share/上传/…」才算附件段；认不出整段照原样、没有附件。
    返回 (人的话, 附件列表或 None)。"""
    lines = str(text or "").split("\n")
    idx = None
    for i, ln in enumerate(lines):
        if HEADER_RE.match(ln):
            idx = i
    if idx is None:
        return (text, None)
    n = int(HEADER_RE.match(lines[idx]).group(1))
    if n <= 0 or idx + n > len(lines) - 1:
        return (text, None)
    atts = []
    for ln in lines[idx + 1: idx + 1 + n]:
        m = ITEM_RE.match(ln)
        if m is None:
            return (text, None)
        p = m.group(2)
        prefix = str(SHARE_UPLOAD_DIR)
        if prefix.endswith("/"):
            prefix = prefix[:-1]
        if not p.startswith(prefix + "/"):
            return (text, None)
        atts.append({"name": p.rsplit("/", 1)[-1], "path": p})
    human = "\n".join(lines[:idx]).strip()
    return (human, atts)


def title_of(text: str) -> str:
    """对话标题用的人话（16.4）：有附件段时只取人的话；人没打字、只有附件时
    是「📎 〈文件名〉」。没有附件段时原样返回（调用方照旧截 80 字）。"""
    human, atts = split_message(text)
    if not atts:
        return text
    if not human or human == SENTINEL:
        return "📎 " + "、".join(a["name"] for a in atts)
    return human
