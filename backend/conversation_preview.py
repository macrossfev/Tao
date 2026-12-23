"""会话成果预览（补缺口班 G1，README 四十.18.2）。

两个路由挂在 main.py 的 /api/conversations 那一组：
  GET /api/conversations/{sid}/preview?path=…  → JSON（文本带内容；图片／PDF 带 url）
  GET /api/conversations/{sid}/raw?path=…      → 图片／PDF 二进制＋四个头；别的 kind → 400

取清单与回看接口同一次算法：走 conversations.read_item（里面调 conversations.changed_files_for）。
八条规则按先后：①会话不存在 → 404（照 read_item 的那句）；②path 必须与成果清单里某一项
逐字相同，不在 → 400；③清单里是 D → gone；④真实路径必须仍在根的 realpath 之内且是普通
文件，不满足 → 404；⑤按后缀定 kind（svg 不收，能带脚本）；⑥图片超 20 MB、PDF 超 50 MB
→ none，文本只读前 256 KB；⑦文本读到 \\0 → none，解码先 UTF-8 严格、再 GB18030、再 UTF-8
替换符；⑧全程只读、不把裸异常抛给页面（出错回一句人话）。
"""
from __future__ import annotations

import os
import urllib.parse

from fastapi import HTTPException, Response

from . import conversations as cv
from . import git_store as gs

# ⑤ 后缀表（不分大小写）。svg 不收：svg 能带脚本，不当图片预览。
IMAGE_CT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif", ".webp": "image/webp"}
PDF_CT = {".pdf": "application/pdf"}
TEXT_EXTS = (".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".log",
             ".py", ".js", ".ts", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".yaml", ".yml",
             ".toml", ".ini", ".cfg", ".conf", ".xml", ".html", ".htm", ".css", ".sql",
             ".diff", ".patch")

IMAGE_LIMIT = 20 * 1024 * 1024
PDF_LIMIT = 50 * 1024 * 1024
TEXT_LIMIT = 256 * 1024

NOT_IN_LIST = "这个文件不在这次对话的成果清单里"
MISSING = "找不到这个文件"
GONE_REASON = "这个文件后来被删了，看不了"
NONE_EXT_REASON = "这种文件这里看不了，请到工作文件夹里打开"
NONE_BIG_REASON = "文件太大，这里看不了，请到工作文件夹里打开"
NONE_BIN_REASON = "这是二进制文件，这里看不了"


def _root() -> str:
    return str(gs.GIT_ROOT)


def _pack(sid: str, path: str, change: str, kind: str, reason: str = "",
          text: str = "", truncated: bool = False, url: str = "", size: int | None = None) -> dict:
    return {"session_id": sid, "path": path, "change": change,
            "name": os.path.basename(path), "size": size, "kind": kind, "reason": reason,
            "url": url, "text": text, "truncated": truncated}


def preview(sid: str, path: str, partners: list[dict] | None = None) -> dict:
    """GET …/preview。返回 18.2 契约的十一个键；错误一律 HTTPException 带人话。"""
    try:
        item = cv.read_item(sid, partners=partners)
        files = {f["path"]: f for f in item.get("files") or []}
        if path not in files:
            raise HTTPException(status_code=400, detail=NOT_IN_LIST)
        entry = files[path]
        change = str(entry.get("change") or "")
        if change == "D":
            return _pack(sid, path, change, "gone", reason=GONE_REASON)
        root = os.path.realpath(_root())
        real = os.path.realpath(os.path.join(root, path))
        if real != root and not real.startswith(root + os.sep):
            raise HTTPException(status_code=404, detail=MISSING)
        if not os.path.isfile(real):
            raise HTTPException(status_code=404, detail=MISSING)
        try:
            size = os.path.getsize(real)
        except OSError:
            raise HTTPException(status_code=404, detail=MISSING)  # noqa: B904
        suffix = os.path.splitext(path)[1].lower()
        if suffix in IMAGE_CT or suffix in PDF_CT:
            kind = "image" if suffix in IMAGE_CT else "pdf"
            if size > (IMAGE_LIMIT if kind == "image" else PDF_LIMIT):
                return _pack(sid, path, change, "none", reason=NONE_BIG_REASON, size=size)
            url = "/api/conversations/%s/raw?path=%s" % (sid, urllib.parse.quote(path, safe=""))
            return _pack(sid, path, change, kind, url=url, size=size)
        if suffix not in TEXT_EXTS:
            return _pack(sid, path, change, "none", reason=NONE_EXT_REASON, size=size)
        try:
            with open(real, "rb") as f:
                head = f.read(TEXT_LIMIT)
        except OSError:
            raise HTTPException(status_code=404, detail=MISSING)  # noqa: B904
        truncated = size > len(head)
        if b"\x00" in head:
            return _pack(sid, path, change, "none", reason=NONE_BIN_REASON, size=size)
        try:
            body = head.decode("utf-8")
        except UnicodeDecodeError as e:
            # 截断恰好切在多字节字符中间时，坏的是末尾半个字——丢掉末尾几个字节、解前半截
            # （G1 首验补：整篇会被误判成 GB18030 解成乱码）
            if truncated and e.start >= len(head) - 3:
                body = head[:e.start].decode("utf-8")
            else:
                try:
                    body = head.decode("gb18030")
                except UnicodeDecodeError as e2:
                    if truncated and e2.start >= len(head) - 4:
                        body = head[:e2.start].decode("gb18030")
                    else:
                        body = head.decode("utf-8", "replace")
        return _pack(sid, path, change, "text", text=body, truncated=truncated, size=size)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — 规则⑧：不把裸异常抛给页面
        raise HTTPException(status_code=500, detail="这里读不出这个文件，请稍后再试。")  # noqa: B904


def raw(sid: str, path: str, partners: list[dict] | None = None) -> Response:
    """GET …/raw。只给 kind 是 image／pdf 的：200 二进制＋四个头；别的 kind → 400。"""
    try:
        info = preview(sid, path, partners=partners)
        if info["kind"] not in ("image", "pdf"):
            raise HTTPException(status_code=400,
                                detail=info["reason"] or NONE_EXT_REASON)
        suffix = os.path.splitext(path)[1].lower()
        ct = IMAGE_CT.get(suffix) or PDF_CT.get(suffix) or "application/octet-stream"
        real = os.path.realpath(os.path.join(os.path.realpath(_root()), path))
        try:
            with open(real, "rb") as f:
                data = f.read()
        except OSError:
            raise HTTPException(status_code=404, detail=MISSING)  # noqa: B904
        name = info["name"]
        return Response(content=data, media_type=ct, headers={
            "Content-Disposition": "inline; filename*=UTF-8''" + urllib.parse.quote(name, safe=""),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        })
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 — 规则⑧
        raise HTTPException(status_code=500, detail="这里读不出这个文件，请稍后再试。")  # noqa: B904
