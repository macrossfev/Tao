#!/usr/bin/env python3
"""v0.25.0 单测·第 45 班线 Q：对话里传文件——上传、发话带附件、会话记录认附件
与标题、docs_read（README 四十.16.3～16.5、16.8）.

纪律（同 test_v0250_asks）：不发 HTTP、不碰真实数据目录——APP_DIR、AUDIT_PATH、
SEATS_PATH、uploads.STAGE_DIR、uploads.SHARE_UPLOAD_DIR 全指临时目录、
transcript.PROJECTS 指临时目录、pane_meta／_ensure_awake／hc 用替身，
直接调函数与路由函数。上传请求用 starlette.Request＋receive 替身。

跑法（容器内）：python3 tests/test_v0250_uploads.py   （标准库 unittest）
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from starlette.requests import Request

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from backend import conversations as cv  # noqa: E402
from backend import docs_read  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402
from backend import uploads  # noqa: E402

S1 = "11111111-1111-1111-1111-111111111111"
S_OTHER = "22222222-2222-2222-2222-222222222222"
TS = "2026-12-09T05:00:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
}

PANE1 = "P1"
PANE2 = "P2"


# ---------------------------------------------------------------- 样例料

def _zip_bytes(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n in entries:
            zf.writestr(n, "x")
    return buf.getvalue()


def _docx_bytes() -> bytes:
    return _zip_bytes(["[Content_Types].xml", "word/document.xml"])


def _xlsx_bytes() -> bytes:
    return _zip_bytes(["xl/workbook.xml"])


def _pptx_bytes() -> bytes:
    return _zip_bytes(["ppt/presentation.xml"])


def _png_bytes(w=64, h=48) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 60, 60)).save(buf, format="PNG")
    return buf.getvalue()


def _jpg_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 16), (60, 200, 60)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_pdf(path: Path, text="StudioReadSample") -> None:
    """最小可用 PDF（带 xref，pdfinfo/pdftotext 读得出）。"""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(buf))
        buf += f"{i} 0 obj\n{body}\nendobj\n".encode()
    xref = len(buf)
    buf += f"xref\n0 {len(objs) + 1}\n".encode()
    buf += b"0000000000 65535 f \n"
    for off in offsets:
        buf += f"{off:010d} 00000 n \n".encode()
    buf += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    path.write_bytes(bytes(buf))


def _attach_msg(text="帮我看看这两份", files=(("合同.docx", "20261209-ab/合同.docx"),
                                             ("报 价 单.xlsx", "20261209-ab/报 价 单.xlsx"))):
    pre = str(uploads.SHARE_UPLOAD_DIR).rstrip("/")
    lines = [text, "", f"【附件】{len(files)} 个文件（工作台自动附上）："]
    lines += [f"{i}. {pre}/{p}" for i, (_, p) in enumerate(files, 1)]
    lines.append(uploads.HINT)
    return "\n".join(lines)


def _user_rec(text, ts=TS):
    return json.dumps({"type": "user", "timestamp": ts,
                       "message": {"content": text}}, ensure_ascii=False)


def _user_blocks_rec(text, ts=TS):
    return json.dumps({"type": "user", "timestamp": ts,
                       "message": {"content": [{"type": "text", "text": text}]}},
                      ensure_ascii=False)


def _ask_tool_rec(ts=TS):
    return json.dumps({"type": "assistant", "timestamp": ts,
                       "message": {"content": [{"type": "tool_use", "id": "toolu_1",
                                                "name": "AskUserQuestion",
                                                "input": {"questions": [
                                                    {"header": "午饭", "question": "吃什么？",
                                                     "multiSelect": False,
                                                     "options": [{"label": "面条", "description": "汤"}]}]}}]}},
                      ensure_ascii=False)


def _req(chunks, headers=None):
    """上传接口的替身请求（starlette.Request＋receive，不发 HTTP）。
    替身的块队列挂在返回值的 _w45_queue 上，供断言「块被取走了没有」。"""
    hs = [(k.lower().encode(), str(v).encode()) for k, v in (headers or {}).items()]
    queue = list(chunks)

    async def receive():
        if queue:
            body = queue.pop(0)
            return {"type": "http.request", "body": body, "more_body": bool(queue)}
        return {"type": "http.disconnect"}

    req = Request({"type": "http", "method": "POST", "path": "/x",
                   "headers": hs, "query_string": b""}, receive=receive)
    req._w45_queue = queue
    return req


def _screen(with_head: str | None = None) -> str:
    """替身屏：两条长横线之间是输入框；with_head 给出留在框里的话头。"""
    sep = "─" * 60
    line = f"❯ {with_head}" if with_head else "❯"
    return f"{sep}\n{line}\n{sep}\n* idle"


# ---------------------------------------------------------------- 基座

class _Base(unittest.TestCase):
    def setUp(self):
        self._old_app = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        self._old_projects = tr.PROJECTS
        tr.PROJECTS = Path(self._tmp.name) / "projects"
        tr.PROJECTS.mkdir()
        self._old_seats_path = studio_main.SEATS_PATH
        studio_main.SEATS_PATH = Path(self._tmp.name) / "data" / "seats.json"
        self._old_audit_path = studio_main.AUDIT_PATH
        studio_main.AUDIT_PATH = Path(self._tmp.name) / "data" / "audit.jsonl"
        self._old_fs_audit = __import__("backend.feishu", fromlist=["AUDIT_PATH"]).AUDIT_PATH
        __import__("backend.feishu", fromlist=["AUDIT_PATH"]).AUDIT_PATH = \
            Path(self._tmp.name) / "data" / "audit.jsonl"
        self._old_up_audit = uploads.AUDIT_PATH
        uploads.AUDIT_PATH = Path(self._tmp.name) / "data" / "audit.jsonl"
        self._old_stage = uploads.STAGE_DIR
        uploads.STAGE_DIR = Path(self._tmp.name) / "data" / "uploads"
        self._old_share = uploads.SHARE_UPLOAD_DIR
        uploads.SHARE_UPLOAD_DIR = Path(self._tmp.name) / "share" / "上传"
        studio_main.save_seats(json.loads(json.dumps(SEATS)))
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}, {"role": "solo1"}],
                  "features": []}, [])
        self._old_view = cv._snapshot_view
        self.pane_state = {
            "pane_id": PANE1, "seat_key": "cap1/cap1", "label": "cap1",
            "ws_label": "cap1", "agent_session_value": S1, "agent_status": "idle",
            "role_type": "captain", "engine": "claude", "cwd": "",
        }
        self.snap = {"panes": [self.pane_state]}
        cv._snapshot_view = lambda: self.snap
        self._patches: list = []

    def tearDown(self):
        for p in self._patches:
            p.stop()
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        studio_main.AUDIT_PATH = self._old_audit_path
        import backend.feishu as fsmod
        fsmod.AUDIT_PATH = self._old_fs_audit
        uploads.AUDIT_PATH = self._old_up_audit
        uploads.STAGE_DIR = self._old_stage
        uploads.SHARE_UPLOAD_DIR = self._old_share
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def patch(self, *targets, **kwargs):
        p = mock.patch.object(*targets, **kwargs)
        p.start()
        self._patches.append(p)
        return p

    def write_session(self, sid, group, records):
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{sid}.jsonl"
        f.write_text("\n".join(records) + "\n", encoding="utf-8")
        return f

    def stage_ok(self, name, data, pane_id=PANE1):
        """存一个能过的样例，返回 upload 回包。"""
        out = uploads.stage(pane_id, data, name)
        self.assertTrue(out["ok"])
        return out["upload"]

    def audit_rows(self, action=None):
        p = uploads.AUDIT_PATH
        rows = []
        if p.is_file():
            rows = [json.loads(l) for l in
                    p.read_text(encoding="utf-8").splitlines() if l.strip()]
        return [r for r in rows if action is None or r["action"] == action]

    def _fake_awake(self):
        seen = []

        async def fake(_meta):
            seen.append(_meta)
            return {"awoke": False}

        self.patch(studio_main, "_ensure_awake", fake)
        return seen

    def _wire_hc(self, screens=None):
        """发话替身：send_text/send_keys 记账，read_pane 给屏（发话后读屏核对用）。
        screens 可传常驻屏（callable，每次读都返回它）或一张张的列表（读完回默认屏）。"""
        calls = {"text": [], "keys": []}
        self.patch(studio_main.hc, "send_text", lambda pid, t: calls["text"].append(t))
        self.patch(studio_main.hc, "send_keys", lambda pid, *ks: calls["keys"].extend(ks))
        seq = list(screens) if screens is not None and not callable(screens) else None
        sticky = screens if callable(screens) else None

        def read_pane(pid, lines=30, fmt="ansi", source="visible"):
            if sticky is not None:
                return sticky()
            if seq:
                return seq.pop(0)
            return _screen()

        self.patch(studio_main.hc, "read_pane", read_pane)
        return calls

    def _meta_patch(self):
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))


# ================================================================ 16.3 类型表

class TestKindTable(_Base):
    def test_kinds_case_insensitive(self):
        self.assertEqual(uploads.kind_of("照片.PNG"), "image")
        self.assertEqual(uploads.kind_of("a.jpeg"), "image")
        self.assertEqual(uploads.kind_of("a.webp"), "image")
        self.assertEqual(uploads.kind_of("说明.PDF"), "pdf")
        self.assertEqual(uploads.kind_of("报告.DocX"), "word")
        self.assertEqual(uploads.kind_of("表.XLSX"), "excel")
        self.assertEqual(uploads.kind_of("片.pptx"), "ppt")
        self.assertEqual(uploads.kind_of("a.r"), "text")
        self.assertEqual(uploads.kind_of("脚本.SH"), "text")
        self.assertEqual(uploads.kind_of("数据.TSV"), "text")

    def test_not_accepted_suffixes(self):
        for n in ("包.zip", "老文档.doc", "老表.xls", "老片.ppt", "视频.mp4",
                  "音频.mp3", "无后缀", "包.tar.gz", "程序.exe"):
            self.assertIsNone(uploads.kind_of(n), n)


# ================================================================ 16.3 文件名清洗

class TestCleanName(_Base):
    def test_take_last_segment(self):
        self.assertEqual(uploads.clean_name("../../etc/passwd.txt"), "passwd.txt")
        self.assertEqual(uploads.clean_name("C:\\Users\\我\\报 表 v2.docx"), "报 表 v2.docx")
        self.assertEqual(uploads.clean_name("a/b/c.png"), "c.png")

    def test_control_chars_and_leading(self):
        self.assertEqual(uploads.clean_name("a\x01b\x7f.png"), "ab.png")
        self.assertEqual(uploads.clean_name("  ...档案.pdf"), "档案.pdf")

    def test_underscore_dot_rejected(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.clean_name("._foo.png")
        self.assertEqual(cm.exception.status_code, 400)

    def test_max_120_keeps_suffix(self):
        long = "长" * 200 + ".docx"
        out = uploads.clean_name(long)
        self.assertEqual(len(out), 120)
        self.assertTrue(out.endswith(".docx"))
        self.assertEqual(uploads.clean_name("x" * 150), "x" * 120)

    def test_empty_after_clean(self):
        self.assertEqual(uploads.clean_name(""), "")
        self.assertEqual(uploads.clean_name("..."), "")
        self.assertEqual(uploads.clean_name("正常.txt"), "正常.txt")


# ================================================================ 16.3 后缀与内容核对（真流程）

class TestCheckBytesFlow(_Base):
    """补做 1：核对内容的用例一律走真流程（handle_upload 进），不许只喂
    check_bytes——内部函数拿不到原始后缀这类错，只有真流程抓得到。"""

    def _up(self, name, data):
        return asyncio.run(uploads.handle_upload(PANE1, _req([data]), name))

    def test_images_real_flow_all_suffixes(self):
        from PIL import Image
        cases = [("甲.jpg", _jpg_bytes(), "image"), ("乙.jpeg", _jpg_bytes(), "image"),
                 ("丙.png", _png_bytes(), "image")]
        for name, data, kind in cases:
            out = self._up(name, data)
            self.assertEqual(out["upload"]["kind"], kind, name)
        buf = io.BytesIO()
        Image.new("RGB", (8, 8)).convert("P").save(buf, format="GIF")
        self.assertEqual(self._up("丁.gif", buf.getvalue())["upload"]["kind"], "image")
        buf = io.BytesIO()
        Image.new("RGB", (8, 8)).save(buf, format="WEBP")
        self.assertEqual(self._up("戊.webp", buf.getvalue())["upload"]["kind"], "image")

    def test_pdf_word_excel_ppt_text_real_flow(self):
        d = Path(self._tmp.name) / "flow"
        d.mkdir()
        _make_pdf(d / "样.pdf")
        self.assertEqual(self._up("样.pdf", (d / "样.pdf").read_bytes())["upload"]["kind"], "pdf")
        self.assertEqual(self._up("文档.docx", _docx_bytes())["upload"]["kind"], "word")
        self.assertEqual(self._up("表.xlsx", _xlsx_bytes())["upload"]["kind"], "excel")
        self.assertEqual(self._up("片.pptx", _pptx_bytes())["upload"]["kind"], "ppt")
        self.assertEqual(self._up("记.txt", "你好，studio-read。".encode("utf-8"))["upload"]["kind"], "text")
        self.assertEqual(self._up("gb.txt", "报价单：宣纸二十刀，一共六百元。".encode("gb18030"))["upload"]["kind"], "text")

    def test_mismatch_real_flow_415(self):
        # 改名过的 docx（zip 里没有 word/）、内容是 PNG 的 .gif 等——真流程到 415
        cases = [("假的.docx", _zip_bytes(["xl/a.xml"])),
                 ("假图.gif", _png_bytes()),
                 ("假pdf.pdf", b"%PDG-1.4 hello"),
                 ("假word.docx", b"not zip"),
                 ("假表.xlsx", b"PK\x03\x04 broken"),
                 ("假片.pptx", b"plain text"),
                 ("空字节.txt", b"ab\x00cd"),
                 ("乱码.txt", b"\xff\xff\xff\xff" * 10)]
        for name, data in cases:
            with self.assertRaises(studio_main.HTTPException) as cm:
                self._up(name, data)
            self.assertEqual(cm.exception.status_code, 415, name)


# ================================================================ 16.3 暂存、挪进去全程

class TestStageAndMove(_Base):
    def test_stage_stores_bytes_and_sidecar(self):
        up = self.stage_ok("合同 v1.docx", _docx_bytes())
        self.assertEqual(set(up), {"id", "name", "size", "kind"})
        self.assertEqual((up["name"], up["kind"]), ("合同 v1.docx", "word"))
        data = uploads.STAGE_DIR / up["id"]
        self.assertEqual(data.read_bytes(), _docx_bytes())
        side = json.loads((uploads.STAGE_DIR / f"{up['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(side["pane_id"], PANE1)
        self.assertEqual((side["name"], side["size"], side["kind"]),
                         (up["name"], up["size"], up["kind"]))

    def test_move_in_full(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        rec = json.loads((uploads.STAGE_DIR / f"{up['id']}.json").read_text(encoding="utf-8"))
        moved = uploads.move_in(rec, S1)
        day = uploads.move_in and __import__("time").strftime("%Y%m%d")
        want_dir = uploads.SHARE_UPLOAD_DIR / f"{day}-11111111"
        self.assertEqual(Path(moved["path"]).parent, want_dir)
        self.assertEqual(Path(moved["path"]).name, "合同.docx")
        self.assertEqual(Path(moved["path"]).read_bytes(), _docx_bytes())
        self.assertFalse((uploads.STAGE_DIR / up["id"]).exists())
        self.assertFalse((uploads.STAGE_DIR / f"{up['id']}.json").exists())

    def test_move_in_without_session(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        rec = json.loads((uploads.STAGE_DIR / f"{up['id']}.json").read_text(encoding="utf-8"))
        moved = uploads.move_in(rec, "")
        day = __import__("time").strftime("%Y%m%d")
        self.assertEqual(Path(moved["path"]).parent.name, f"{day}-新对话")

    def test_move_in_renames_on_conflict(self):
        ids = []
        for _ in range(3):
            up = self.stage_ok("合同.docx", _docx_bytes())
            rec = json.loads((uploads.STAGE_DIR / f"{up['id']}.json").read_text(encoding="utf-8"))
            ids.append(uploads.move_in(rec, S1)["path"])
        names = sorted(Path(p).name for p in ids)
        self.assertEqual(names, ["合同 (2).docx", "合同 (3).docx", "合同.docx"])

    def test_take_after_move_is_404(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        rec = json.loads((uploads.STAGE_DIR / f"{up['id']}.json").read_text(encoding="utf-8"))
        uploads.move_in(rec, S1)
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.take(PANE1, [up["id"]])
        self.assertEqual(cm.exception.status_code, 404)


# ================================================================ 16.3 核对的分支

class TestTakeBranches(_Base):
    def test_missing_is_404(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.take(PANE1, ["0123456789abcdef"])
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(cm.exception.detail, uploads.MISSING_DETAIL)

    def test_other_pane_is_404(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"), pane_id=PANE2)
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.take(PANE1, [up["id"]])
        self.assertEqual(cm.exception.status_code, 404)

    def test_bad_id_shape_is_404(self):
        with self.assertRaises(studio_main.HTTPException):
            uploads.take(PANE1, ["../../etc/passwd"])

    def test_more_than_nine_is_400(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.take(PANE1, [f"{i:016x}" for i in range(10)])
        self.assertEqual(cm.exception.status_code, 400)

    def test_duplicates_counted_once(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        recs = uploads.take(PANE1, [up["id"], up["id"], up["id"]])
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["id"], up["id"])


# ================================================================ 16.3／16.4 话的组与认

class TestBuildAndSplit(_Base):
    def test_build_with_text(self):
        moved = [{"path": "/share/上传/20261209-ab/报 价 单.xlsx"},
                 {"path": "/share/上传/20261209-ab/合同（新）.docx"}]
        msg = uploads.build_message("看看这两份", moved)
        self.assertEqual(
            msg,
            "看看这两份\n"
            "\n"
            "【附件】2 个文件（工作台自动附上）：\n"
            "1. /share/上传/20261209-ab/报 价 单.xlsx\n"
            "2. /share/上传/20261209-ab/合同（新）.docx\n"
            + uploads.HINT)

    def test_build_without_text_uses_sentinel(self):
        msg = uploads.build_message("   ", [{"path": "/share/上传/20261209-ab/a.txt"}])
        self.assertTrue(msg.startswith(uploads.SENTINEL + "\n\n【附件】"))

    def test_split_round_trip(self):
        msg = _attach_msg()
        pre = str(uploads.SHARE_UPLOAD_DIR).rstrip("/")
        human, atts = uploads.split_message(msg)
        self.assertEqual(human, "帮我看看这两份")
        self.assertEqual(atts, [{"name": "合同.docx", "path": f"{pre}/20261209-ab/合同.docx"},
                                {"name": "报 价 单.xlsx", "path": f"{pre}/20261209-ab/报 价 单.xlsx"}])

    def test_no_header_is_untouched(self):
        self.assertEqual(uploads.split_message("普通一句话"), ("普通一句话", None))
        self.assertEqual(uploads.split_message(""), ("", None))

    def test_human_text_with_header_line_stays_whole(self):
        text = ("看这个格式抄一遍：\n【附件】1 个文件（工作台自动附上）：\n"
                "1. 别照抄我这段话")
        human, atts = uploads.split_message(text)
        self.assertIsNone(atts)
        self.assertEqual(human, text)

    def test_unrecognized_header_keeps_whole(self):
        # 行数不够、不是上传目录开头、没有编号——都整段照原样
        pre = str(uploads.SHARE_UPLOAD_DIR).rstrip("/")
        cases = [
            f"【附件】2 个文件（工作台自动附上）：\n1. {pre}/20261209-ab/a.txt",
            "【附件】1 个文件（工作台自动附上）：\n1. /data/别处/a.txt",
            "【附件】1 个文件（工作台自动附上）：\n没有编号的一行",
        ]
        for t in cases:
            self.assertEqual(uploads.split_message(t), (t, None), t)

    def test_last_header_wins(self):
        quoted = "【附件】1 个文件（工作台自动附上）："
        real = _attach_msg(files=(("a.txt", "20261209-ab/a.txt"),))
        text = quoted + "\n\n" + real
        pre = str(uploads.SHARE_UPLOAD_DIR).rstrip("/")
        human, atts = uploads.split_message(text)
        self.assertEqual(atts, [{"name": "a.txt", "path": f"{pre}/20261209-ab/a.txt"}])
        self.assertIn(quoted, human)   # 人话里引的那段还在

    def test_title_of(self):
        self.assertEqual(uploads.title_of(_attach_msg()), "帮我看看这两份")
        self.assertEqual(uploads.title_of(_attach_msg(text="")),
                         "📎 合同.docx、报 价 单.xlsx")
        plain = "就一句普通话"
        self.assertEqual(uploads.title_of(plain), plain)


# ================================================================ 16.3 接口分支

class TestUploadInterface(_Base):
    def test_empty_body_400(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, _req([b""]), "a.txt"))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(cm.exception.detail, "这是个空文件（0 字节），没法传。")

    def test_no_name_400(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, _req([b"abc"]), ""))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(cm.exception.detail, "没收到文件名，换个方式再传一次。")

    def test_too_large_with_content_length(self):
        n = uploads.MAX_BYTES + 1
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, _req([b"x"], {"content-length": n}),
                                              "a.txt"))
        self.assertEqual(cm.exception.status_code, 413)
        self.assertEqual(cm.exception.detail, uploads.size_detail(n))
        # 不看正文、没暂存：暂存目录没建出来
        self.assertFalse(uploads.STAGE_DIR.exists()
                         and list(uploads.STAGE_DIR.iterdir()))

    def test_too_large_counted_without_length(self):
        self.patch(uploads, "MAX_BYTES", 100)
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, _req([b"x" * 60, b"y" * 60]), "a.txt"))
        self.assertEqual(cm.exception.status_code, 413)
        self.assertEqual(cm.exception.detail, uploads.size_detail(120))
        self.assertEqual([p.name for p in uploads.STAGE_DIR.iterdir()
                          if p.name.startswith(".w45tmp")], [])   # 暂存删掉

    def test_size_boundary_exact_max_passes(self):
        self.patch(uploads, "MAX_BYTES", 100)
        out = asyncio.run(uploads.handle_upload(PANE1, _req([b"x" * 100]), "a.txt"))
        self.assertEqual(out["upload"]["size"], 100)

    def test_not_accepted_and_old_formats(self):
        cases = [
            ("包.zip", b"PK\x03\x04", 415, "这种文件这里先收不了，先放进工作文件夹，再跟伙伴说文件名。"),
            ("老文档.doc", b"x", 415,
             "这是老版本的 Word 文件（.doc）：用 Word 打开后另存为 .docx 再传，或者放进工作文件夹。"),
            ("老表.xls", b"x", 415,
             "这是老版本的 Excel 表格（.xls）：用 Excel 打开后另存为 .xlsx 再传，或者放进工作文件夹。"),
            ("老片.ppt", b"x", 415,
             "这是老版本的 PPT（.ppt）：用 PowerPoint 打开后另存为 .pptx 再传，或者放进工作文件夹。"),
        ]
        for name, data, code, detail in cases:
            with self.assertRaises(studio_main.HTTPException) as cm:
                asyncio.run(uploads.handle_upload(PANE1, _req([data]), name))
            self.assertEqual(cm.exception.status_code, code, name)
            self.assertEqual(cm.exception.detail, detail, name)

    def test_mismatch_415(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, _req([b"notapngatall"]), "a.png"))
        self.assertEqual(cm.exception.status_code, 415)
        self.assertEqual(cm.exception.detail,
                         "这个文件打不开，不像真正的图片文件（可能改过后缀，"
                         "或者没下载完）。换一个再传。")

    def test_response_key_set_exact(self):
        out = asyncio.run(uploads.handle_upload(PANE1, _req(["你好".encode("utf-8")]),
                                                "回包键.txt"))
        self.assertEqual(set(out), {"ok", "upload"})
        self.assertEqual(set(out["upload"]), {"id", "name", "size", "kind"})

    def test_name_checked_before_body(self):
        # 补做 5：不收的后缀先判出 415；补做二 1：回之前正文照样读掉
        req = _req([b"xx"], {"content-length": str(uploads.MAX_BYTES + 1)})
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, req, "包.zip"))
        self.assertEqual(cm.exception.status_code, 415)
        self.assertEqual(cm.exception.detail, uploads.NOT_ACCEPTED_DETAIL)
        self.assertEqual(req._w45_queue, [])   # 正文那块也被读丢了

    def test_drains_body_before_early_errors(self):
        # 补做二 1：三种提前回错回之前，替身的块都被取走了（浏览器收得到那句人话）
        cases = [
            ("没名字", "", None, 400),
            ("不收", "包.zip", None, 415),
            ("CL超了", "a.txt", str(uploads.MAX_BYTES + 1), 413),
        ]
        for label, name, cl, code in cases:
            headers = {"content-length": cl} if cl else None
            req = _req([b"k1", b"k2", b"k3"], headers)
            with self.assertRaises(studio_main.HTTPException) as cm:
                asyncio.run(uploads.handle_upload(PANE1, req, name))
            self.assertEqual(cm.exception.status_code, code, label)
            self.assertEqual(req._w45_queue, [], label)   # 三块全被取走

    def test_drain_caps_at_two_max_bytes(self):
        # 边读边丢最多 2×MAX_BYTES 就停——再大也不陪它耗
        self.patch(uploads, "MAX_BYTES", 10)
        req = _req([b"x" * 15, b"y" * 15, b"z" * 15],
                   {"content-length": "11"})
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, req, "a.txt"))
        self.assertEqual(cm.exception.status_code, 413)
        self.assertEqual(req._w45_queue, [b"z" * 15])   # 读丢到 30 字节停手，第三块不取


# ================================================================ 16.3 删除接口

class TestRemove(_Base):
    def test_remove_ok_then_404(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        out = uploads.remove(PANE1, up["id"])
        self.assertEqual(out, {"ok": True, "id": up["id"]})
        self.assertFalse((uploads.STAGE_DIR / up["id"]).exists())
        self.assertFalse((uploads.STAGE_DIR / f"{up['id']}.json").exists())
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.remove(PANE1, up["id"])
        self.assertEqual(cm.exception.status_code, 404)

    def test_remove_other_pane_404(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"), pane_id=PANE2)
        with self.assertRaises(studio_main.HTTPException):
            uploads.remove(PANE1, up["id"])

    def test_remove_bad_id_404(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            uploads.remove(PANE1, "not-a-valid-id!")
        self.assertEqual(cm.exception.status_code, 404)

    def test_route_delete(self):
        self.patch(studio_main, "pane_meta", lambda pid: dict(self.pane_state))
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        out = asyncio.run(studio_main.api_pane_upload_delete(PANE1, up["id"]))
        self.assertTrue(out["ok"])
        with self.assertRaises(studio_main.HTTPException):
            asyncio.run(studio_main.api_pane_upload_delete(PANE1, up["id"]))


# ================================================================ 16.3 规则 5 发话的顺序

class TestPromptFlow(_Base):
    def _wire(self):
        return self._wire_hc()   # 默认给一张「话已发走」的屏（读屏核对不补按）

    def test_prompt_with_attachments_sends_composed(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        self._meta_patch()
        calls = self._wire()
        seen = self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="看看这份", attachments=[up["id"]])))
        want = uploads.build_message("看看这份", [{"path": out["attachments"][0]["path"]}])
        self.assertEqual(calls["text"], [want])   # 发出的话逐字＝组出来的那段
        self.assertEqual(calls["keys"], ["enter"])
        self.assertEqual(out["sent"], "看看这份")   # sent 仍是人打的那段
        self.assertEqual(set(out), {"ok", "sent", "clear_first", "awoke", "attachments"})
        self.assertEqual(set(out["attachments"][0]), {"id", "name", "path"})
        self.assertEqual(out["attachments"][0]["id"], up["id"])
        self.assertTrue(out["attachments"][0]["path"].startswith(str(uploads.SHARE_UPLOAD_DIR)))
        self.assertFalse((uploads.STAGE_DIR / up["id"]).exists())   # 暂存删掉
        self.assertEqual(len(seen), 1)   # 唤醒照旧走到了

    def test_prompt_without_attachments_unchanged(self):
        self._meta_patch()
        calls = self._wire()
        self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="就一句话", clear_first=False)))
        self.assertEqual(calls["text"], ["就一句话"])
        self.assertEqual(out, {"ok": True, "sent": "就一句话",
                               "clear_first": False, "awoke": False})

    def test_prompt_only_attachments_text_empty_ok(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        self._meta_patch()
        calls = self._wire()
        self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="", attachments=[up["id"]])))
        self.assertEqual(out["sent"], "")
        self.assertTrue(calls["text"][0].startswith(uploads.SENTINEL))

    def test_gate_before_everything(self):
        # blocked 且有待答提问：409、零按键、文件不挪、唤醒不走
        f = self.write_session(S1, "/share/cap1", [_user_rec("帮我看看"), _ask_tool_rec()])
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        self.pane_state["agent_status"] = "blocked"
        self._meta_patch()
        calls = self._wire()
        seen = self._fake_awake()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text="继续吧", attachments=[up["id"]])))
        self.assertEqual(cm.exception.status_code, 409)
        self.assertEqual(cm.exception.detail, "这位伙伴在等您回答，先答了再发话")
        self.assertEqual(calls, {"text": [], "keys": []})
        self.assertEqual(seen, [])
        self.assertTrue((uploads.STAGE_DIR / up["id"]).exists())   # 文件没挪
        f.unlink()

    def test_missing_attachment_no_send_no_wake(self):
        self._meta_patch()
        calls = self._wire()
        seen = self._fake_awake()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text="看看", attachments=["0123456789abcdef"])))
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(calls, {"text": [], "keys": []})
        self.assertEqual(seen, [])

    def test_move_failure_507_no_send(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        blocker = Path(self._tmp.name) / "blocker"
        blocker.write_text("我是文件，不是目录")
        uploads.SHARE_UPLOAD_DIR = blocker / "上传"   # mkdir 必失败
        self._meta_patch()
        calls = self._wire()
        self._fake_awake()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text="看看", attachments=[up["id"]])))
        self.assertEqual(cm.exception.status_code, 507)
        self.assertEqual(cm.exception.detail, "文件存不进工作文件夹，没发出去")
        self.assertEqual(calls, {"text": [], "keys": []})   # 一个字不发
        self.assertTrue((uploads.STAGE_DIR / up["id"]).exists())   # 留在暂存区

    def test_too_many_attachments_400_before_wake(self):
        self._meta_patch()
        calls = self._wire()
        seen = self._fake_awake()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text="看看",
                                              attachments=[f"{i:016x}" for i in range(10)])))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(calls, {"text": [], "keys": []})
        self.assertEqual(seen, [])

    def test_empty_text_and_no_attachments_400(self):
        self._meta_patch()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text="   ")))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(cm.exception.detail, "text 不能为空")


# ================================================================ 补做 2：发话后读屏核对补按回车

class TestPromptScreenResubmit(_Base):
    TEXT = "帮我核对这份合作协议的全部条款"
    HEAD = TEXT[:12]   # 第一个非空行的头 12 个字

    def test_sent_first_press_no_resubmit(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        self._meta_patch()
        calls = self._wire_hc([_screen()])   # 屏上没有这句话——一发就走
        seen = self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text=self.TEXT, attachments=[up["id"]])))
        self.assertEqual(calls["keys"], ["enter"])   # 只按一次
        self.assertTrue(out["ok"])
        self.assertNotIn("resubmit", self.audit_rows("pane.prompt")[-1]["detail"])
        self.assertEqual(len(seen), 1)

    def test_second_press_sends(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        self._meta_patch()
        calls = self._wire_hc([_screen(self.HEAD), _screen()])   # 第一次没走、第二次走
        self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text=self.TEXT, attachments=[up["id"]])))
        self.assertEqual(calls["keys"], ["enter", "enter"])   # 补按了一次
        self.assertTrue(out["ok"])
        self.assertEqual(self.audit_rows("pane.prompt")[-1]["detail"]["resubmit"], 1)

    def test_three_presses_still_left_502(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        self._meta_patch()
        calls = self._wire_hc(lambda: _screen(self.HEAD))   # 一直留着
        self._fake_awake()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text=self.TEXT, attachments=[up["id"]])))
        self.assertEqual(cm.exception.status_code, 502)
        self.assertEqual(cm.exception.detail,
                         "话已经打进去了，但没发出去：请到右边终端里按一下回车")
        self.assertEqual(calls["keys"], ["enter", "enter", "enter"])   # 首按＋最多再按 2 次
        self.assertEqual(self.audit_rows("pane.prompt")[-1]["detail"]["resubmit"], 2)

    def test_screen_updates_only_after_second_repress(self):
        # 补做二 2 改严：新画面第二次补按之后才出现——按满三次、第三次读屏才走、200
        up = self.stage_ok("合同.docx", _docx_bytes())
        self._meta_patch()
        calls = self._wire_hc([_screen(self.HEAD), _screen(self.HEAD), _screen()])
        self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text=self.TEXT, attachments=[up["id"]])))
        self.assertEqual(calls["keys"], ["enter", "enter", "enter"])
        self.assertTrue(out["ok"])
        self.assertEqual(self.audit_rows("pane.prompt")[-1]["detail"]["resubmit"], 2)

    def test_unrecognized_screen_no_press(self):
        # 屏上认不出两条长横线——不补按（认不出就不乱按）
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        self._meta_patch()
        calls = self._wire_hc(["随便什么屏，没有横线"])
        self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text=self.TEXT, attachments=[up["id"]])))
        self.assertEqual(calls["keys"], ["enter"])
        self.assertTrue(out["ok"])

    def test_no_attachments_also_checked(self):
        # 没附件的发话同样读屏核对
        self._meta_patch()
        calls = self._wire_hc([_screen(self.HEAD), _screen()])
        self._fake_awake()
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text=self.TEXT)))
        self.assertEqual(calls["keys"], ["enter", "enter"])
        self.assertEqual(out["sent"], self.TEXT)


# ================================================================ 补做 3：清屏后等新会话号

class TestPromptClearWaitsSession(_Base):
    def test_moves_after_session_changes(self):
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        calls = self._wire_hc()
        self._fake_awake()
        state = {"n": 0}

        def meta_fake(pid):
            state["n"] += 1
            if state["n"] >= 2:   # 入口那次 meta 之后（清屏完），会话号换了
                self.pane_state["agent_session_value"] = S_OTHER
            return dict(self.pane_state)

        self.patch(studio_main, "pane_meta", meta_fake)
        out = asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="看看", clear_first=True,
                                          attachments=[up["id"]])))
        day = time.strftime("%Y%m%d")
        self.assertIn(f"{day}-{S_OTHER[:8]}",
                      out["attachments"][0]["path"])   # 目录名是新会话短号
        self.assertNotIn(S1[:8], out["attachments"][0]["path"])


# ================================================================ 补做 4：挪文件要么全成要么不动

class TestMoveAllOrNothing(_Base):
    def test_second_failure_leaves_nothing(self):
        up1 = self.stage_ok("甲.txt", "甲".encode("utf-8"))
        up2 = self.stage_ok("乙.txt", "乙".encode("utf-8"))
        # 先走路由：替身让第二次拷失败 → 507、一个字没发、暂存都在、目标目录空
        self._meta_patch()
        calls = self._wire_hc()
        self._fake_awake()
        real_copy = uploads.shutil.copyfile
        n = {"k": 0}

        def flaky(src, dst):
            n["k"] += 1
            if n["k"] == 2:
                raise OSError("第二次拷失败")
            return real_copy(src, dst)

        self.patch(uploads.shutil, "copyfile", flaky)
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_pane_prompt(
                PANE1, studio_main.PromptBody(text="看看",
                                              attachments=[up1["id"], up2["id"]])))
        self.assertEqual(cm.exception.status_code, 507)
        self.assertEqual(calls["text"], [])
        self.assertTrue((uploads.STAGE_DIR / up1["id"]).exists())
        self.assertTrue((uploads.STAGE_DIR / up2["id"]).exists())
        d = uploads.SHARE_UPLOAD_DIR / f"{time.strftime('%Y%m%d')}-11111111"
        self.assertFalse(d.exists() and list(d.iterdir()))   # 目标目录不留半个文件
        # 再直接调 move_in_all：第二个的暂存数据没了——拷必失败，同样一个不挪
        recs = uploads.take(PANE1, [up1["id"], up2["id"]])
        (uploads.STAGE_DIR / up2["id"]).unlink()
        with self.assertRaises(uploads.MoveError):
            uploads.move_in_all(recs, S1)
        self.assertTrue((uploads.STAGE_DIR / up1["id"]).exists())   # 暂存原样留着
        self.assertTrue((uploads.STAGE_DIR / f"{up1['id']}.json").exists())

    def test_move_in_single_delegates(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        rec = json.loads((uploads.STAGE_DIR / f"{up['id']}.json").read_text(encoding="utf-8"))
        moved = uploads.move_in(rec, S1)
        self.assertEqual(Path(moved["path"]).name, "合同.docx")
        self.assertFalse((uploads.STAGE_DIR / up["id"]).exists())


# ================================================================ 16.3 规则 6 审计

class TestAuditTrail(_Base):
    def test_upload_upload_remove_prompt(self):
        up = self.stage_ok("合同.docx", _docx_bytes())
        rows = self.audit_rows("pane.upload")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pane_id"], PANE1)
        self.assertEqual(rows[0]["detail"],
                         {"id": up["id"], "name": "合同.docx",
                          "size": up["size"], "kind": "word"})
        uploads.remove(PANE1, up["id"])
        rows = self.audit_rows("pane.upload_remove")
        self.assertEqual(rows[0]["detail"], {"id": up["id"]})

    def test_prompt_audit_attachments_only_when_present(self):
        self._meta_patch()
        self._wire_hc()
        self._fake_awake()
        asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="没附件")))
        rows = self.audit_rows("pane.prompt")
        self.assertNotIn("attachments", rows[-1]["detail"])
        up = self.stage_ok("a.txt", "内容".encode("utf-8"))
        asyncio.run(studio_main.api_pane_prompt(
            PANE1, studio_main.PromptBody(text="带附件", attachments=[up["id"]])))
        rows = self.audit_rows("pane.prompt")
        self.assertEqual(rows[-1]["detail"]["attachments"], [up["id"]])
        self.assertNotIn("resubmit", rows[-1]["detail"])   # 没补按就不记


# ================================================================ 16.4 会话记录

class TestTranscriptAttachments(_Base):
    def test_parse_str_content_with_attachments(self):
        pre = str(uploads.SHARE_UPLOAD_DIR).rstrip("/")
        f = self.write_session(S1, "/share/cap1", [_user_rec(_attach_msg())])
        msgs, _tel, _pq = tr.parse_session(f)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["text"], "帮我看看这两份")
        self.assertEqual(msgs[0]["attachments"],
                         [{"name": "合同.docx", "path": f"{pre}/20261209-ab/合同.docx"},
                          {"name": "报 价 单.xlsx", "path": f"{pre}/20261209-ab/报 价 单.xlsx"}])
        f.unlink()

    def test_parse_blocks_content_with_attachments(self):
        f = self.write_session(S1, "/share/cap1",
                               [_user_blocks_rec(_attach_msg(text=uploads.SENTINEL))])
        msgs, _tel, _pq = tr.parse_session(f)
        self.assertEqual(msgs[0]["text"], uploads.SENTINEL)
        self.assertEqual(len(msgs[0]["attachments"]), 2)
        f.unlink()

    def test_plain_message_has_no_key(self):
        f = self.write_session(S1, "/share/cap1", [_user_rec("普通话")])
        msgs, _tel, _pq = tr.parse_session(f)
        self.assertNotIn("attachments", msgs[0])
        f.unlink()

    def test_titles_two_places(self):
        f = self.write_session(S1, "/share/cap1", [_user_rec(_attach_msg(text=""))])
        row = tr.list_sessions("/share/cap1")[0]
        self.assertEqual(row["first_user"], "📎 合同.docx、报 价 单.xlsx")
        self.assertEqual(cv.first_user_of(f), "📎 合同.docx、报 价 单.xlsx")
        f.unlink()

    def test_title_real_text(self):
        f = self.write_session(S1, "/share/cap1", [_user_rec(_attach_msg())])
        self.assertEqual(tr.list_sessions("/share/cap1")[0]["first_user"], "帮我看看这两份")
        self.assertEqual(cv.first_user_of(f), "帮我看看这两份")
        f.unlink()

    def test_title_plain_untouched(self):
        f = self.write_session(S1, "/share/cap1", [_user_rec("普通话")])
        self.assertEqual(cv.first_user_of(f), "普通话")
        f.unlink()


# ================================================================ 16.5 docs_read

class TestDocsRead(_Base):
    def _d(self):
        d = Path(self._tmp.name) / "docs"
        d.mkdir(exist_ok=True)
        return d

    def test_text(self):
        p = self._d() / "样例.txt"
        p.write_text("第一行\n第二行 studio-read 测试\n", encoding="utf-8")
        out = docs_read.read_stdout(str(p))
        self.assertTrue(out.startswith("[文本文件]\n"))
        self.assertIn("第二行 studio-read 测试", out)

    def test_text_gb18030(self):
        p = self._d() / "gb.txt"
        p.write_bytes("报价单：宣纸二十刀。".encode("gb18030"))
        out = docs_read.read_stdout(str(p))
        self.assertIn("报价单：宣纸二十刀。", out)

    def test_image(self):
        p = self._d() / "图.png"
        p.write_bytes(_png_bytes(64, 48))
        out = docs_read.read_stdout(str(p))
        self.assertEqual(out.splitlines()[0], "[图片 PNG，64×48 像素]")
        self.assertIn(docs_read.IMAGE_SENTENCE, out)

    def test_pdf(self):
        p = self._d() / "样.pdf"
        _make_pdf(p, "StudioReadSample")
        out = docs_read.read_stdout(str(p))
        self.assertEqual(out.splitlines()[0], "[PDF，共 1 页]")
        self.assertIn("StudioReadSample", out)

    def test_word(self):
        from docx import Document
        p = self._d() / "文档.docx"
        doc = Document()
        doc.add_paragraph("标题段")
        doc.add_paragraph("正文一段")
        t = doc.add_table(rows=2, cols=2)
        t.cell(0, 0).text = "品名"
        t.cell(0, 1).text = "数量"
        t.cell(1, 0).text = "宣纸"
        t.cell(1, 1).text = "20"
        doc.add_paragraph("表后一段")
        doc.save(str(p))
        out = docs_read.read_stdout(str(p))
        lines = out.splitlines()
        self.assertEqual(lines[0], "[Word 文档]")
        self.assertEqual(lines[1:5], ["标题段", "正文一段", "品名 ｜ 数量", "宣纸 ｜ 20"])
        self.assertEqual(lines[5], "表后一段")

    def test_excel(self):
        from openpyxl import Workbook
        p = self._d() / "表.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "一月"
        ws.cell(1, 1, "品名").value = "品名"
        ws.cell(1, 2).value = "数量"
        ws.cell(2, 1).value = "宣纸"
        ws.cell(2, 2).value = 20
        ws2 = wb.create_sheet("二月")
        ws2.cell(1, 1).value = "二月只有一格"
        wb.save(str(p))
        out = docs_read.read_stdout(str(p))
        lines = out.splitlines()
        self.assertEqual(lines[0], "[Excel 表格]")
        self.assertEqual(lines[1], "[表：一月]")
        self.assertEqual(lines[2], "品名\t数量")
        self.assertEqual(lines[3], "宣纸\t20")
        self.assertIn("[表：二月]", out)
        self.assertIn("二月只有一格", out)

    def test_excel_row_col_caps(self):
        from openpyxl import Workbook
        p = self._d() / "大表.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "大"
        for r in range(1, 251):
            ws.cell(r, 1).value = f"r{r}"          # 250 行
            ws.cell(r, 60).value = f"c60r{r}"      # 第 60 列有值、61+ 空
        wb.save(str(p))
        out = docs_read.read_stdout(str(p))
        lines = out.splitlines()
        data = lines[2:]   # [Excel 表格]、[表：大] 之后
        self.assertEqual(len(data), 200)   # 从头数 200 行
        self.assertEqual(len(data[0].split("\t")), 60)   # 第 1 行 60 格
        self.assertTrue(data[0].startswith("r1\t"))
        self.assertTrue(data[0].endswith("c60r1"))
        self.assertNotIn("c61", data[0])
        self.assertTrue(data[-1].startswith("r200\t"))   # 第 201 行不出现
        self.assertNotIn("r201", out)

    def test_ppt(self):
        from pptx import Presentation
        from pptx.util import Inches
        p = self._d() / "片.pptx"
        prs = Presentation()
        s1 = prs.slides.add_slide(prs.slide_layouts[6])
        box = s1.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
        box.text_frame.text = "第一页的字"
        prs.slides.add_slide(prs.slide_layouts[6])
        prs.save(str(p))
        out = docs_read.read_stdout(str(p))
        lines = out.splitlines()
        self.assertEqual(lines[0], "[PPT]")
        self.assertEqual(lines[1], "[第 1 页]")
        self.assertIn("第一页的字", out)
        self.assertIn("[第 2 页]", out)

    def test_truncation(self):
        p = self._d() / "长.txt"
        p.write_text("字" * 70000, encoding="utf-8")
        out = docs_read.read_stdout(str(p))
        self.assertTrue(out.endswith(docs_read.TRUNC_NOTICE + "\n"))
        self.assertLessEqual(len(out), docs_read.MAX_OUT + len(docs_read.TRUNC_NOTICE) + 2)
        self.assertEqual(len(out.splitlines()[0]), len("[文本文件]"))

    def test_read_errors(self):
        with self.assertRaises(docs_read.ReadError):
            docs_read.read_stdout(str(self._d() / "没有.txt"))
        z = self._d() / "包.zip"
        z.write_bytes(b"PK\x03\x04zip")
        with self.assertRaises(docs_read.ReadError):
            docs_read.read_stdout(str(z))
        self.assertEqual(docs_read.main([]), 2)

    def test_main_swallows_unexpected(self):
        # 补做 6：ReadError 之外的异常也收成一句「读不了：…」，不冒 Traceback
        p = self._d() / "炸.txt"
        p.write_text("内容", encoding="utf-8")

        def boom(_path):
            raise RuntimeError("炸了")

        orig = docs_read._READERS["text"]
        docs_read._READERS["text"] = boom
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                rc = docs_read.main([str(p)])
        finally:
            docs_read._READERS["text"] = orig
        self.assertEqual(rc, 2)
        self.assertIn("读不了：", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_cli_shell(self):
        p = self._d() / "样例.txt"
        p.write_text("壳测试一行", encoding="utf-8")
        exe = str(BACKEND / "bin" / "studio-read")
        r = subprocess.run([sys.executable, exe, str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("[文本文件]\n"))
        z = self._d() / "包.zip"
        z.write_bytes(b"PK\x03\x04zip")
        r2 = subprocess.run([sys.executable, exe, str(z)], capture_output=True, text=True)
        self.assertEqual(r2.returncode, 2)
        self.assertTrue(r2.stderr.strip())


# ================================================================ 16.8 反向：见抬头就切

def _naive_split(text):
    """弄坏的写法（16.8 反向一）：见抬头就切——抬头后面有「序号. 」的行全当附件。"""
    lines = str(text).split("\n")
    for i, ln in enumerate(lines):
        m = uploads.HEADER_RE.match(ln)
        if m:
            n = int(m.group(1))
            atts = []
            for ln2 in lines[i + 1: i + 1 + n]:
                if ". " in ln2:
                    p = ln2.split(". ", 1)[1]
                    atts.append({"name": p.rsplit("/", 1)[-1], "path": p})
            return ("\n".join(lines[:i]).strip(), atts)
    return (text, None)


class TestSplitByHeaderOnlyAnswersWrong(_Base):
    def test_naive_answers_wrong(self):
        text = ("看这个格式抄一遍：\n【附件】1 个文件（工作台自动附上）：\n"
                "1. 别照抄我这段话")
        human, atts = uploads.split_message(text)
        self.assertIsNone(atts)          # 正确实现：整段照原样、没有附件
        self.assertEqual(human, text)
        nh, natts = _naive_split(text)
        self.assertTrue(natts)           # 弄坏的写法：把它认成了附件——答错
        self.assertEqual(natts[0]["path"], "别照抄我这段话")


# ================================================================ 16.8 反向：上限只看 Content-Length

async def _cl_only_handle(pane_id, request, name):
    """弄坏的写法（16.8 反向二）：大小上限只看 Content-Length，不边收边数。"""
    cl = (request.headers.get("content-length") or "").strip()
    if cl.isdigit() and int(cl) > uploads.MAX_BYTES:
        raise studio_main.HTTPException(status_code=413, detail=uploads.size_detail(int(cl)))
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
    return uploads.stage(pane_id, bytes(data), name)


class TestSizeLimitByHeaderOnlyAnswersWrong(_Base):
    def test_cl_only_answers_wrong(self):
        self.patch(uploads, "MAX_BYTES", 100)
        chunks = [b"x" * 60, b"y" * 60]   # 120 字节、没有 Content-Length
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(uploads.handle_upload(PANE1, _req(chunks), "a.txt"))
        self.assertEqual(cm.exception.status_code, 413)   # 正确实现：边收边数拦下
        ok = asyncio.run(_cl_only_handle(PANE1, _req(chunks), "a.txt"))
        self.assertEqual(ok["upload"]["size"], 120)       # 弄坏的写法：照存了——答错


if __name__ == "__main__":
    unittest.main(verbosity=2)
