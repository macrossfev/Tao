#!/usr/bin/env python3
"""v0.26.0 单测·补缺口班 G1：会话成果预览与原文接口（README 四十.18.2 的八条规则）.

纪律（同 test_v0250_conversations）：不发 HTTP、不碰真实数据目录——APP_DIR 指临时目录、
会话根目录（transcript.PROJECTS）指临时目录、快照用假数据替身、成果清单替 cf.changed_files、
预览的根目录替 conversation_preview._root（指临时目录里的 share/）；直接调函数与路由函数，
不碰真的 /share。

跑法（容器内）：python3 tests/test_v0260_conversation_preview.py   （要 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversation_preview as cpv  # noqa: E402
from backend import conversation_files as cf  # noqa: E402
from backend import conversations as cv  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402

S1 = "11111111-1111-1111-1111-111111111111"
S_NO = "99999999-9999-9999-9999-999999999999"
TS = "2026-12-09T12:00:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
}


def _pane(pid, key, label, sid="", status="idle", role_type=""):
    return {"pane_id": pid, "seat_key": key, "label": label,
            "ws_label": key.split("/")[0] if "/" in key else "",
            "agent_session_value": sid, "agent_status": status, "role_type": role_type, "cwd": ""}


def _rec(rtype, text, ts=TS):
    content = text if rtype == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": rtype, "timestamp": ts,
                       "message": {"content": content}}, ensure_ascii=False)


def _rec_tool(ts=TS):
    return json.dumps({"type": "assistant", "timestamp": ts,
                       "message": {"content": [{"type": "tool_use", "id": "toolu_1",
                                                "name": "Write",
                                                "input": {"file_path": "/share/cap1/x.docx"}}]}},
                      ensure_ascii=False)


FILES = [
    {"path": "cap1/报告.md", "change": "A"},
    {"path": "cap1/图.png", "change": "M"},
    {"path": "cap1/文.pdf", "change": "A"},
    {"path": "cap1/删了.txt", "change": "D"},
    {"path": "cap1/表外.xyz", "change": "A"},
    {"path": "cap1/gb18030.md", "change": "A"},
    {"path": "cap1/带零.md", "change": "A"},
    {"path": "cap1/长文.md", "change": "A"},
    {"path": "cap1/切半字.md", "change": "A"},
    {"path": "cap1/没了吧.md", "change": "A"},
    {"path": "cap1/子目录", "change": "A"},
    {"path": "cap1/leak.md", "change": "A"},
    {"path": "cap1/大图.png", "change": "A"},
    {"path": "cap1/大pdf.pdf", "change": "A"},
]

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 24
PDF = b"%PDF-1.4\n" + b"1" * 24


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
        studio_main.save_seats(json.loads(json.dumps(SEATS)))
        uic.save({"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
                  "partners": [{"role": "cap1"}], "features": []}, [])
        self._old_view = cv._snapshot_view
        cv._snapshot_view = lambda: {"panes": [_pane("w1:p2", "cap1/cap1", "cap1", sid=S1)]}
        self._old_cf = cf.changed_files
        cf.changed_files = lambda *a, **k: (json.loads(json.dumps(FILES)), "git")
        self.share = Path(self._tmp.name) / "share"
        (self.share / "cap1").mkdir(parents=True)
        self._old_root = cpv._root
        cpv._root = lambda: str(self.share)
        d = self.share / "cap1"
        (d / "报告.md").write_text("第一行正文\n第二行\n", encoding="utf-8")
        (d / "图.png").write_bytes(PNG)
        (d / "文.pdf").write_bytes(PDF)
        (d / "表外.xyz").write_bytes(b"abc")
        (d / "gb18030.md").write_bytes("中文按区位存".encode("gb18030"))
        (d / "带零.md").write_bytes(b"abc\x00def")
        (d / "长文.md").write_bytes(b"abcdefghij")
        (d / "子目录").mkdir()
        (d / "大图.png").write_bytes(PNG + b"9" * 8)
        (d / "大pdf.pdf").write_bytes(PDF + b"9" * 8)
        os.symlink(str(Path(self._tmp.name) / "outside.txt"), str(d / "leak.md"))
        (Path(self._tmp.name) / "outside.txt").write_text("机密", encoding="utf-8")
        self.sess_file = tr.PROJECTS / "share-cap1"
        self.sess_file.mkdir(parents=True, exist_ok=True)
        (self.sess_file / f"{S1}.jsonl").write_text(
            "\n".join([_rec("user", "干活"), _rec_tool()]) + "\n", encoding="utf-8")

    def tearDown(self):
        cpv._root = self._old_root
        cf.changed_files = self._old_cf
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def pv(self, path):
        return cpv.preview(S1, path)

    def raw(self, path):
        return cpv.raw(S1, path)


class TestPreviewText(_Base):
    """文本：内容、文件名、大小、改动标记、url 空串；解码降级；\\0；截断。"""

    def test_text_basic(self):
        d = self.pv("cap1/报告.md")
        self.assertEqual(d["kind"], "text")
        self.assertEqual(d["name"], "报告.md")
        self.assertEqual(d["change"], "A")
        self.assertEqual(d["text"], "第一行正文\n第二行\n")
        self.assertFalse(d["truncated"])
        self.assertEqual(d["url"], "")
        self.assertEqual(d["size"], len("第一行正文\n第二行\n".encode("utf-8")))
        self.assertEqual(d["reason"], "")
        self.assertEqual(d["session_id"], S1)
        self.assertEqual(d["path"], "cap1/报告.md")

    def test_gb18030_fallback(self):
        d = self.pv("cap1/gb18030.md")
        self.assertEqual(d["kind"], "text")
        self.assertEqual(d["text"], "中文按区位存")

    def test_nul_bytes_none(self):
        d = self.pv("cap1/带零.md")
        self.assertEqual(d["kind"], "none")
        self.assertEqual(d["reason"], cpv.NONE_BIN_REASON)

    def test_truncated_mid_char_utf8(self):
        # G1 首验补：截断切在多字节字中间，不能整篇误判成 GB18030（正文前 50 字须与原文相同）
        src = "甲乙丙丁戊己庚辛壬癸" * 20
        (self.share / "cap1" / "切半字.md").write_bytes(src.encode("utf-8"))
        old = cpv.TEXT_LIMIT
        cpv.TEXT_LIMIT = 200
        try:
            d = self.pv("cap1/切半字.md")
        finally:
            cpv.TEXT_LIMIT = old
        self.assertEqual(d["kind"], "text")
        self.assertTrue(d["truncated"])
        self.assertEqual(d["text"][:50], src[:50])

    def test_truncated(self):
        old = cpv.TEXT_LIMIT
        cpv.TEXT_LIMIT = 5
        try:
            d = self.pv("cap1/长文.md")
        finally:
            cpv.TEXT_LIMIT = old
        self.assertEqual(d["kind"], "text")
        self.assertEqual(d["text"], "abcde")
        self.assertTrue(d["truncated"])


class TestPreviewMediaAndTable(_Base):
    """图片与 PDF：kind、url；表外 → none；大小上限；D → gone。"""

    def test_image_kind_and_url(self):
        d = self.pv("cap1/图.png")
        self.assertEqual(d["kind"], "image")
        self.assertEqual(d["change"], "M")
        self.assertTrue(d["url"].startswith(f"/api/conversations/{S1}/raw?path="))
        self.assertIn("%E5%9B%BE.png", d["url"])   # 路径做过 URL 编码
        self.assertEqual(d["size"], len(PNG))

    def test_pdf_kind_and_url(self):
        d = self.pv("cap1/文.pdf")
        self.assertEqual(d["kind"], "pdf")
        self.assertTrue(d["url"].startswith(f"/api/conversations/{S1}/raw?path="))

    def test_unknown_ext_none(self):
        d = self.pv("cap1/表外.xyz")
        self.assertEqual(d["kind"], "none")
        self.assertEqual(d["reason"], cpv.NONE_EXT_REASON)

    def test_image_size_limit(self):
        old = cpv.IMAGE_LIMIT
        cpv.IMAGE_LIMIT = 8
        try:
            d = self.pv("cap1/大图.png")
        finally:
            cpv.IMAGE_LIMIT = old
        self.assertEqual(d["kind"], "none")
        self.assertEqual(d["reason"], cpv.NONE_BIG_REASON)
        self.assertEqual(d["url"], "")

    def test_pdf_size_limit(self):
        old = cpv.PDF_LIMIT
        cpv.PDF_LIMIT = 8
        try:
            d = self.pv("cap1/大pdf.pdf")
        finally:
            cpv.PDF_LIMIT = old
        self.assertEqual(d["kind"], "none")
        self.assertEqual(d["reason"], cpv.NONE_BIG_REASON)

    def test_deleted_gone(self):
        d = self.pv("cap1/删了.txt")
        self.assertEqual(d["kind"], "gone")
        self.assertEqual(d["reason"], cpv.GONE_REASON)
        self.assertEqual(d["url"], "")


class TestPreviewGuards(_Base):
    """②不在清单／绝对路径／../；④符号链接、文件不在、目录；①会话不存在。"""

    def test_not_in_list(self):
        with self.assertRaises(Exception) as cm:
            self.pv("cap1/别的.md")
        self.assertEqual(getattr(cm.exception, "status_code", None), 400)
        self.assertIn(cpv.NOT_IN_LIST, cm.exception.detail)

    def test_dotdot_path(self):
        with self.assertRaises(Exception) as cm:
            self.pv("../outside.txt")
        self.assertEqual(getattr(cm.exception, "status_code", None), 400)

    def test_absolute_path(self):
        with self.assertRaises(Exception) as cm:
            self.pv("/etc/passwd")
        self.assertEqual(getattr(cm.exception, "status_code", None), 400)

    def test_symlink_outside_root(self):
        with self.assertRaises(Exception) as cm:
            self.pv("cap1/leak.md")
        self.assertEqual(getattr(cm.exception, "status_code", None), 404)
        self.assertEqual(cm.exception.detail, cpv.MISSING)

    def test_file_missing(self):
        with self.assertRaises(Exception) as cm:
            self.pv("cap1/没了吧.md")
        self.assertEqual(getattr(cm.exception, "status_code", None), 404)

    def test_path_is_dir(self):
        with self.assertRaises(Exception) as cm:
            self.pv("cap1/子目录")
        self.assertEqual(getattr(cm.exception, "status_code", None), 404)

    def test_session_missing(self):
        with self.assertRaises(Exception) as cm:
            cpv.preview(S_NO, "cap1/报告.md")
        self.assertEqual(getattr(cm.exception, "status_code", None), 404)


class TestRaw(_Base):
    """raw：字节与真文件相同、Content-Type 对、四个头都在；文本 → 400。"""

    def test_raw_png(self):
        r = self.raw("cap1/图.png")
        self.assertEqual(r.body, PNG)
        self.assertEqual(r.media_type, "image/png")
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertTrue(r.headers["content-disposition"].startswith("inline; filename*=UTF-8''"))
        self.assertIn("%E5%9B%BE.png", r.headers["content-disposition"])

    def test_raw_pdf(self):
        r = self.raw("cap1/文.pdf")
        self.assertEqual(r.body, PDF)
        self.assertEqual(r.media_type, "application/pdf")

    def test_raw_text_rejected(self):
        with self.assertRaises(Exception) as cm:
            self.raw("cap1/报告.md")
        self.assertEqual(getattr(cm.exception, "status_code", None), 400)

    def test_raw_not_in_list(self):
        with self.assertRaises(Exception) as cm:
            self.raw("cap1/别的.png")
        self.assertEqual(getattr(cm.exception, "status_code", None), 400)


class TestReadItemKeys(_Base):
    """read_item 返回的键一个不多不少（四十.18.2 第一条）。"""

    def test_key_set_unchanged(self):
        out = cv.read_item(S1)
        self.assertEqual(set(out.keys()), {
            "session_id", "session_short_id", "title", "seat", "legacy", "state",
            "started", "ended", "truncated", "messages", "files", "files_source", "resume",
        })

    def test_route_functions_callable(self):
        d = studio_main.api_conversation_preview(S1, path="cap1/报告.md")
        self.assertEqual(d["kind"], "text")
        r = studio_main.api_conversation_raw(S1, path="cap1/图.png")
        self.assertEqual(r.body, PNG)
        lst = studio_main.api_conversation_read(S1)
        self.assertEqual(lst["session_id"], S1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
