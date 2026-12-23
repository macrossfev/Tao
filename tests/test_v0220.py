#!/usr/bin/env python3
"""v0.22.0 单测：档案库（独立知识库两层化 llmwiki＋档案库，README 三十三）.

纪律（同 test_v0152.py）：
- 全部文件操作在临时目录（ARCHIVE_WIKI_ROOT 指向临时库），绝不写真实
  /share/llmwiki、仓库内 share/、真实保险箱（哨兵守护仓库内 share/llmwiki）；
- 出厂逻辑从 scripts/entrypoint.sh 真源抽取原样跑（含 v0.22 档案库升级段与
  /share git 段）——容器重建时跑的就是这份代码，测试不另写一份逻辑；
- archive.py 直接调仓库真源 sandbox/archive.py（出厂 --whole 落盘的同源文件）。

跑法（容器内或宿主）：python3 tests/test_v0220.py   （标准库 unittest）
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_DIR", str(ROOT))

ENTRYPOINT = ROOT / "scripts" / "entrypoint.sh"
ARCHIVE_SRC = ROOT / "sandbox" / "archive.py"

# ---------------------------------------------------------------- 真实库哨兵
# 仓库内 share/（容器里就是 /share）与宿主 /share/llmwiki 都不许被测试写入。
_REAL_WIKI = ROOT / "share" / "llmwiki"


def _share_snapshot() -> "dict[str, str] | None":
    if not _REAL_WIKI.is_dir():
        return None
    snap: dict[str, str] = {}
    for p in sorted(_REAL_WIKI.rglob("*")):
        try:
            rel = str(p.relative_to(_REAL_WIKI))
        except ValueError:
            continue
        try:
            st = p.stat()
            snap[rel] = f"file:{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            snap[rel] = "unreadable"
    return snap


_SHARE_SNAPSHOT: "dict[str, str] | None" = None


def setUpModule() -> None:
    global _SHARE_SNAPSHOT
    _SHARE_SNAPSHOT = _share_snapshot()


def tearDownModule() -> None:
    if _SHARE_SNAPSHOT is None:
        return
    after = _share_snapshot()
    if after != _SHARE_SNAPSHOT:
        changed = sorted(set(after.items()) ^ set((_SHARE_SNAPSHOT or {}).items()))
        raise AssertionError(f"测试运行改变了真实 { _REAL_WIKI }/（红线）：{changed[:6]}")


def _extract_heredoc(begin: str, end: str) -> str:
    """从 entrypoint.sh 抽出一段 heredoc 正文（含结尾换行，与 cat 写盘内容逐字一致）."""
    text = ENTRYPOINT.read_text(encoding="utf-8")
    m = re.search(re.escape(begin) + r"\n(.*?)\n" + re.escape(end) + r"(?:\n|$)", text, re.S)
    if not m:
        raise AssertionError(f"entrypoint.sh 里找不到 heredoc：{begin}")
    return m.group(1) + "\n"


# ---------------------------------------------------------------- 出厂段真源

def _extract_factory_segment() -> str:
    """抽出厂段真源：v0.10 llmwiki 段 → v0.15.2 出厂块段 → v0.22 档案库段 → /share git 段末.

    /app/sandbox/archive.py（镜像内路径）替换为仓库 sandbox/archive.py，宿主可跑。
    """
    text = ENTRYPOINT.read_text(encoding="utf-8")
    m = re.search(
        r"(# ---------- v0\.10 /share/llmwiki.*?"
        r'echo "\[entrypoint\] /share 内置 git 就绪[^\n]*\n)', text, re.S)
    if not m:
        raise AssertionError("entrypoint.sh 里找不到出厂段（v0.10 → git 就绪）")
    seg = m.group(1)
    seg = seg.replace("/app/sandbox/archive.py", str(ARCHIVE_SRC))
    return seg


_FACTORY_SEGMENT: str | None = None


def _factory_segment() -> str:
    global _FACTORY_SEGMENT
    if _FACTORY_SEGMENT is None:
        _FACTORY_SEGMENT = _extract_factory_segment()
    return _FACTORY_SEGMENT


def _run_factory(share: Path) -> str:
    """在临时 share 上按真实调用姿势跑出厂段（首装与升级同一份代码）。"""
    env = os.environ.copy()
    env["ARCHIVE_WIKI_ROOT"] = str(share / "llmwiki")
    script = f"set -euo pipefail\nSHARE={str(share)}\n" + _factory_segment()
    r = subprocess.run(["bash", "-c", script], env=env,
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise AssertionError(f"出厂段跑挂（rc={r.returncode}）：\n{r.stdout}\n{r.stderr}")
    return r.stdout


def _tree_snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if ".git/" in rel + "/":
            continue
        try:
            if p.is_file():
                out[rel] = p.read_bytes()
            else:
                out[rel + "/"] = b"dir"
        except OSError as e:
            out[rel] = f"unreadable:{e}".encode()
    return out


# ---------------------------------------------------------------- 测试 PDF 生成

def _build_pdf(lines: list[str]) -> bytes:
    """文字型测试 PDF（Type1 Helvetica，pdftotext 提得出字；空行表→提取为空）。"""
    if lines:
        content = "BT /F1 12 Tf 72 720 Td\n"
        for i, ln in enumerate(lines):
            if i:
                content += "0 -20 Td\n"
            esc = ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
            content += f"({esc}) Tj\n"
        content += "ET"
    else:  # 无文本操作符：pdftotext 提取为空（扫描件形态）
        content = "BT /F1 12 Tf ET"
    stream = content.encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
         b"/Resources << /Font << /F1 5 0 R >> >> >>"),
        (f"<< /Length {len(stream)} >>".encode("latin-1")
         + b"\nstream\n" + stream + b"\nendstream"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode("latin-1") + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode("latin-1")
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode("latin-1")
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_at}\n%%EOF\n").encode("latin-1")
    return bytes(out)


_HAS_PDFTOTEXT = shutil.which("pdftotext") is not None
_NO_PDFTOTEXT_MSG = "环境里没有 pdftotext（poppler-utils），本用例只在装有它的环境跑"


def _archive(share: Path, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["ARCHIVE_WIKI_ROOT"] = str(share / "llmwiki")
    return subprocess.run([sys.executable, str(ARCHIVE_SRC), *args],
                          env=env, capture_output=True, text=True, timeout=120)


# ================================================================ ① 版本号

class TestVersions(unittest.TestCase):
    """① 版本号四处相等（VERSION／main.py 两处／前端徽标）——钉死值随版本前进更新
    （随版本前进更新属合法改动，第 40 班最小修改）."""

    def test_four_places_are_0220(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        main_txt = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        places = {
            "VERSION": version,
            # RENAME-2a：接口自述版本走 APP_VERSION＝VERSION（值仍随 version 键对账）
            "FastAPI(version=…)": version if re.search(r'FastAPI\([^)]*version=APP_VERSION', main_txt) else None,
            "health app_version": re.search(r'"app_version":\s*"([^"]+)"', main_txt).group(1),
            "前端徽标": re.search(r"沙箱隔离 v([\d.]+)", html).group(1),
        }
        self.assertEqual(set(places.values()), {"0.29.3"}, places)


# ================================================================ ②③ 出厂段

class TestFactoryFresh(unittest.TestCase):
    """② 空数据目录跑出厂段：骨架齐全；再跑一遍结果不变（幂等）。"""

    def test_fresh_then_idempotent(self):
        share = Path(tempfile.mkdtemp(prefix="factory_fresh_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        out = _run_factory(share)
        wiki = share / "llmwiki"
        for d in ("sources/文献", "sources/书籍", "sources/_inbox/主人",
                  "sources/_inbox/cap1", "sources/_inbox/solo1", "sources/_inbox/resident"):
            self.assertTrue((wiki / d).is_dir(), d)
        reg = (wiki / "sources/_档案登记表.md").read_text(encoding="utf-8")
        self.assertIn("| 编号 | 大类 | 题名 | 一句简介 | 来源 | 入档日 |", reg)
        self.assertIn("怎么交档案", (wiki / "sources/_inbox/README.md").read_text(encoding="utf-8"))
        self.assertTrue((wiki / "_meta/archive/archive.py").is_file())
        self.assertIn("studio-factory: archive v=2",
                      (wiki / "_meta/archive/archive.py").read_text(encoding="utf-8"))
        self.assertIn("studio-factory: query v=2",
                      (wiki / "_meta/query.sh").read_text(encoding="utf-8"))
        self.assertIn("studio-factory: 使用指南 v=2",
                      (wiki / "notes/00-使用指南.md").read_text(encoding="utf-8"))
        self.assertIn("交档案", (wiki / "_meta/sop-收录.md").read_text(encoding="utf-8"))
        self.assertIn("登记入档", (wiki / "_meta/sop-分拣.md").read_text(encoding="utf-8"))
        self.assertIn("两层", (wiki / "notes/00-使用指南.md").read_text(encoding="utf-8"))
        # 幂等：同一数据卷重复启动结果相同（llmwiki 树逐字节一致）
        before = _tree_snapshot(wiki)
        out2 = _run_factory(share)
        self.assertEqual(_tree_snapshot(wiki), before)
        self.assertNotIn("已替换", out2)
        self.assertNotIn("已追加", out2)


class TestFactoryUpgrade(unittest.TestCase):
    """③ 夹具造旧安装跑出厂段：四处旧文件升新版、PDF 不入 git、主人段落保留、幂等。"""

    def _make_old_install(self, share: Path) -> None:
        """旧安装现场：升级前的出厂成品（从 entrypoint 真源抽取剥新块）＋主人段落."""
        wiki = share / "llmwiki"
        (wiki / "_meta").mkdir(parents=True)
        (wiki / "notes").mkdir(parents=True)
        (wiki / "raw/done").mkdir(parents=True)
        # 旧版 query.sh／使用指南＝legacy 锚 heredoc（出厂原文）
        (wiki / "_meta/query.sh").write_text(
            _extract_heredoc("cat > /tmp/factory-query-legacy.md <<'EOF_FACTORY_QUERY_LEGACY'",
                             "EOF_FACTORY_QUERY_LEGACY"), encoding="utf-8")
        (wiki / "notes/00-使用指南.md").write_text(
            _extract_heredoc("cat > /tmp/factory-guide-legacy.md <<'EOF_FACTORY_GUIDE_LEGACY'",
                             "EOF_FACTORY_GUIDE_LEGACY"), encoding="utf-8")
        # 旧版 sop-收录.md＝v2 底稿剥掉交档案块；sop-分拣.md＝底稿剥掉登记入档块
        in_base = _extract_heredoc(
            "cat > \"$LLWIKI/_meta/sop-收录.md\" <<'EOF_LLWIKI_IN'", "EOF_LLWIKI_IN")
        in_old = re.sub(r"<!-- studio-factory: sop-收录-交档案 v=1 -->.*?"
                        "<!-- studio-factory-end -->\n?", "", in_base, flags=re.S)
        self.assertNotIn("交档案", in_old)
        (wiki / "_meta/sop-收录.md").write_text(
            in_old + "\n主人自己加的收录备注段。\n", encoding="utf-8")
        sort_base = _extract_heredoc(
            "cat > \"$LLWIKI/_meta/sop-分拣.md\" <<'EOF_LLWIKI_SORT'", "EOF_LLWIKI_SORT")
        sort_old = re.sub(r"<!-- studio-factory: sop-分拣-登记入档 v=1 -->.*?"
                          "<!-- studio-factory-end -->\n?", "", sort_base, flags=re.S)
        self.assertNotIn("登记入档", sort_old)
        (wiki / "_meta/sop-分拣.md").write_text(
            sort_old + "\n主人自己加的分拣备注段。\n", encoding="utf-8")
        # 旧 .gitignore（无 PDF 规则）
        gitignore = re.search(
            r'cat > "\$SHARE_GITIGNORE" <<\'EOF_SHARE_GITIGNORE\'\n(.*?)\nEOF_SHARE_GITIGNORE',
            ENTRYPOINT.read_text(encoding="utf-8"), re.S).group(1) + "\n"
        (share / ".gitignore").write_text(gitignore, encoding="utf-8")

    def test_upgrade_then_idempotent(self):
        share = Path(tempfile.mkdtemp(prefix="factory_old_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        self._make_old_install(share)
        out = _run_factory(share)
        wiki = share / "llmwiki"
        self.assertIn("studio-factory: query v=2",
                      (wiki / "_meta/query.sh").read_text(encoding="utf-8"))
        guide = (wiki / "notes/00-使用指南.md").read_text(encoding="utf-8")
        self.assertIn("studio-factory: 使用指南 v=2", guide)
        self.assertIn("档案库", guide)      # 两层说明
        self.assertIn("主人自己加的收录备注段。",
                      (wiki / "_meta/sop-收录.md").read_text(encoding="utf-8"))
        self.assertIn("交档案", (wiki / "_meta/sop-收录.md").read_text(encoding="utf-8"))
        sort_txt = (wiki / "_meta/sop-分拣.md").read_text(encoding="utf-8")
        self.assertIn("登记入档", sort_txt)
        self.assertIn("主人自己加的分拣备注段。", sort_txt)
        self.assertIn("llmwiki/sources/**/*.pdf",
                      (share / ".gitignore").read_text(encoding="utf-8"))
        self.assertTrue((wiki / "_meta/archive/archive.py").is_file())
        self.assertTrue((wiki / "sources/文献").is_dir())
        self.assertIn("query v2", out)      # 整文件替换有日志
        # 幂等：再跑一遍不变
        before = _tree_snapshot(wiki)
        _run_factory(share)
        self.assertEqual(_tree_snapshot(wiki), before)

    def test_master_modified_query_untouched(self):
        """主人改过的 query.sh（无标记、≠出厂原文）→ 不被 v2 整文件替换（v0.13 注释段照既有出厂行为会追加）."""
        share = Path(tempfile.mkdtemp(prefix="factory_master_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        wiki = share / "llmwiki"
        (wiki / "_meta").mkdir(parents=True)
        (wiki / "notes").mkdir(parents=True)
        (wiki / "raw/done").mkdir(parents=True)
        master = "#!/usr/bin/env bash\necho 主人自己改写的检索\n"
        (wiki / "_meta/query.sh").write_text(master, encoding="utf-8")
        out = _run_factory(share)
        cur = (wiki / "_meta/query.sh").read_text(encoding="utf-8")
        self.assertIn("主人自己改写的检索", cur, "主人核心内容不被覆盖")
        self.assertNotIn("studio-factory: query v=2", cur, "不带 v2 版本标记（未被整文件替换）")
        self.assertIn("原样不动", out)   # --whole 的主人内容日志


# ================================================================ ④ archive.py

class TestArchiveTool(unittest.TestCase):
    """④ archive.py init/ingest/find/grep 全判定（临时库；pdftotext 缺时跳过提取相关）."""

    def setUp(self):
        self.share = Path(tempfile.mkdtemp(prefix="archive_tool_"))
        self.addCleanup(lambda: shutil.rmtree(self.share, ignore_errors=True))
        r = _archive(self.share, "init")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.inbox = self.share / "llmwiki/sources/_inbox/主人"
        self.wen = self.share / "llmwiki/sources/文献"
        self.shu = self.share / "llmwiki/sources/书籍"
        self.reg = self.share / "llmwiki/sources/_档案登记表.md"

    def _order(self, lines: list[str]) -> None:
        (self.inbox / "入档单.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_init_idempotent(self):
        r = _archive(self.share, "init")
        self.assertEqual(r.returncode, 0)
        self.assertIn("已在", r.stdout)

    @unittest.skipUnless(_HAS_PDFTOTEXT, _NO_PDFTOTEXT_MSG)
    def test_ingest_normal_dup_and_numbering(self):
        (self.inbox / "测试文献A.pdf").write_bytes(_build_pdf(
            ["Line one: archive smoke test A.", "Unique keyword zebra123 for grep."]))
        self._order(["测试文献A.pdf｜文献｜测试用文献 A 件｜查 zebra 关键词时｜工单自造"])
        r = _archive(self.share, "ingest")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("入档 1 件／跳过 0 件", r.stdout)
        pdf = self.wen / "WX-0001_文献_测试文献A.pdf"
        cover = self.wen / "WX-0001_文献_测试文献A.md"
        txt = self.wen / "WX-0001_文献_测试文献A.txt"
        self.assertTrue(pdf.is_file())
        self.assertTrue(txt.is_file())
        self.assertIn("zebra123", txt.read_text(encoding="utf-8"))
        cover_txt = cover.read_text(encoding="utf-8")
        for key in ("编号: WX-0001", "大类: 文献", "题名: 测试文献A", "一句简介: 测试用文献 A 件",
                    "来源: 工单自造", "原文件名: 测试文献A.pdf", "sha256: ", "字节数: ",
                    "全文提取: 有", "入档单原行"):
            self.assertIn(key, cover_txt, key)
        reg = self.reg.read_text(encoding="utf-8")
        self.assertIn("| WX-0001 | 文献 | 测试文献A | 测试用文献 A 件 | 工单自造 |", reg)
        self.assertFalse((self.inbox / "测试文献A.pdf").exists(), "入档后原件搬走")
        # 同内容第二次：不入档、入档口文件不删
        import hashlib
        (self.inbox / "同内容副本.pdf").write_bytes(pdf.read_bytes())
        self._order(["测试文献A.pdf｜文献｜测试用文献 A 件｜查 zebra 关键词时｜工单自造",
                     "同内容副本.pdf｜文献｜同内容副本｜查重时｜工单自造"])
        r = _archive(self.share, "ingest")
        self.assertIn("已有同内容档案 WX-0001", r.stdout)
        self.assertIn("入档 0 件／跳过 1 件", r.stdout)
        self.assertTrue((self.inbox / "同内容副本.pdf").exists(), "重复件原样留在入档口")
        # 两类编号互不影响：书籍从 SJ-0001 起（同内容副本仍在入档口，保留其单行）
        (self.inbox / "某书籍.pdf").write_bytes(_build_pdf(["A book page one."]))
        self._order(["同内容副本.pdf｜文献｜同内容副本｜查重时｜工单自造",
                     "某书籍.pdf｜书籍｜测试书籍件｜查书时｜工单自造"])
        r = _archive(self.share, "ingest")
        self.assertTrue((self.shu / "SJ-0001_书籍_某书籍.pdf").is_file())
        self.assertIn("已有同内容档案 WX-0001", r.stdout)
        self.assertIn("入档 1 件／跳过 1 件", r.stdout)

    @unittest.skipUnless(_HAS_PDFTOTEXT, _NO_PDFTOTEXT_MSG)
    def test_ingest_skips(self):
        # 缺入档单
        (self.inbox / "缺单件.pdf").write_bytes(_build_pdf(["no order line."]))
        # 大类不在表（有单）
        (self.inbox / "大类怪件.pdf").write_bytes(_build_pdf(["wrong category."]))
        # 非 PDF（有单）
        (self.inbox / "文档件.docx").write_bytes(b"PK fake docx")
        # 假 PDF：头不是 %PDF
        (self.inbox / "假件.pdf").write_bytes(b"<!doctype html>not a pdf")
        self._order(["大类怪件.pdf｜研报｜大类不在表｜试判定｜工单自造",
                     "文档件.docx｜文献｜Word 文档｜不该入档｜工单自造",
                     "假件.pdf｜文献｜网页错误页｜查假件时｜工单自造"])
        r = _archive(self.share, "ingest")
        self.assertIn("缺入档单：主人/缺单件.pdf", r.stdout)
        self.assertIn("大类不在表（研报）：主人/大类怪件.pdf", r.stdout)
        self.assertIn("不是 PDF：主人/文档件.docx", r.stdout)
        self.assertIn("不是 PDF：主人/假件.pdf", r.stdout)
        self.assertIn("入档 0 件／跳过 4 件", r.stdout)
        for f in ("缺单件.pdf", "大类怪件.pdf", "文档件.docx", "假件.pdf"):
            self.assertTrue((self.inbox / f).exists(), f"{f} 不碰")
        self.assertEqual(list(self.wen.glob("*")), [])

    @unittest.skipUnless(_HAS_PDFTOTEXT, _NO_PDFTOTEXT_MSG)
    def test_find_both_columns_and_grep_lineno(self):
        (self.inbox / "河流手册.pdf").write_bytes(_build_pdf(
            ["River handbook body text.", "Special token falcon77 inside."]))
        self._order(["河流手册.pdf｜文献｜供水管网手册｜查管径计算时｜工单自造"])
        r = _archive(self.share, "ingest")
        self.assertEqual(r.returncode, 0, r.stderr)
        # find 命中「题名」列
        r = _archive(self.share, "find", "河流手册")
        self.assertEqual(r.returncode, 0)
        self.assertIn("| WX-0001 |", r.stdout)
        self.assertIn("命中 1 行", r.stdout)
        # find 命中「一句简介」列
        r = _archive(self.share, "find", "管网手册")
        self.assertEqual(r.returncode, 0)
        self.assertIn("命中 1 行", r.stdout)
        # find 大小写不敏感（英文题名场景）
        (self.inbox / "Handbook.pdf").write_bytes(_build_pdf(["English title page."]))
        self._order(["河流手册.pdf｜文献｜供水管网手册｜查管径计算时｜工单自造",
                     "Handbook.pdf｜书籍｜Design Handbook｜when sizing pipes｜selfmade"])
        r = _archive(self.share, "ingest")
        self.assertIn("SJ-0001", r.stdout)
        r = _archive(self.share, "find", "design")
        self.assertEqual(r.returncode, 0, "题名列大小写不敏感")
        # grep 带行号
        r = _archive(self.share, "grep", "falcon77")
        self.assertEqual(r.returncode, 0)
        self.assertRegex(r.stdout, r"WX-0001\t文献/WX-0001_文献_河流手册\.txt:2: .+falcon77")
        self.assertIn("命中 1 行", r.stdout)
        # grep 无命中退 1；用法错退 2
        r = _archive(self.share, "grep", "absolutely_nowhere_word")
        self.assertEqual(r.returncode, 1)
        r = _archive(self.share, "grep")
        self.assertEqual(r.returncode, 2)
        r = _archive(self.share, "find")
        self.assertEqual(r.returncode, 2)

    @unittest.skipUnless(_HAS_PDFTOTEXT, _NO_PDFTOTEXT_MSG)
    def test_empty_extraction_annotated(self):
        (self.inbox / "扫描件.pdf").write_bytes(_build_pdf([]))  # 无文本操作符
        self._order(["扫描件.pdf｜文献｜无文字层扫描件｜查扫描件时｜工单自造"])
        r = _archive(self.share, "ingest")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("全文提取：空", r.stdout)
        cover = (self.wen / "WX-0001_文献_扫描件.md").read_text(encoding="utf-8")
        self.assertIn("全文提取: 空", cover)
        self.assertIn("可能是扫描件", cover)
        self.assertTrue((self.wen / "WX-0001_文献_扫描件.pdf").is_file(), "PDF 原件照样入档")

    def test_usage_error_exit_2(self):
        r = _archive(self.share, "nonsense")
        self.assertEqual(r.returncode, 2)


# ================================================================ ⑤ query.sh 三处检索

class TestQueryCoversSources(unittest.TestCase):
    """⑤ query.sh 能搜到 sources/ 下的封面（且 _inbox 不入索引）。"""

    @unittest.skipUnless(_HAS_PDFTOTEXT, _NO_PDFTOTEXT_MSG)
    def test_query_hits_cover_md(self):
        share = Path(tempfile.mkdtemp(prefix="query_src_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        _run_factory(share)   # 先出厂段建骨架与 query.sh
        r = _archive(share, "init")
        self.assertEqual(r.returncode, 0)
        inbox = share / "llmwiki/sources/_inbox/主人"
        (inbox / "独家档案.pdf").write_bytes(_build_pdf(
            ["Body text with unicorne99 token."]))
        (inbox / "入档单.md").write_text(
            "独家档案.pdf｜文献｜稀有查询探针件｜查 unicorne 时｜工单自造\n", encoding="utf-8")
        r = _archive(share, "ingest")
        self.assertIn("入档 1 件", r.stdout)
        q = subprocess.run(["bash", str(share / "llmwiki/_meta/query.sh"), "unicorne"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertIn("sources/文献/WX-0001_文献_独家档案.md", q.stdout)
        # _inbox 里的入档单不被索引成知识页（只有封面命中一次）
        self.assertEqual(q.stdout.count("unicorne".lower()), 1, q.stdout)


# ================================================================ ⑥ 席位说明模板

class TestSeatTemplates(unittest.TestCase):
    """⑥ 四个模板的知识库闭环都含档案库两句；Resident 的 wiki 职责含登记入档。"""

    def test_all_four_templates_carry_archive_lines(self):
        from backend import sandbox_docs as sd
        samples = {
            "cap1": sd.tao_md_text(cwd="/share/cap1"),
            "solo1": sd.tao_md_text(cwd="/share/solo1"),
            "resident": sd.tao_md_text(cwd="/share/resident"),
            "generic": sd.tao_md_text(cwd="/share/新组", name="新组"),
        }
        for seat, text in samples.items():
            self.assertIn("sources/_inbox/", text, seat)
            self.assertIn("入档单.md", text, seat)
            self.assertIn("登记入档归 wiki 席", text, seat)
            self.assertIn("sources/_档案登记表.md", text, seat)
            self.assertIn("archive.py grep", text, seat)
        self.assertIn("_inbox/cap1/", samples["cap1"])
        self.assertIn("_inbox/solo1/", samples["solo1"])
        self.assertIn("_inbox/resident/", samples["resident"])
        self.assertIn("登记入档", samples["resident"])
        # Resident 的登记入档落在 Wiki 职责行（同一行块内）
        wiki_line = [ln for ln in samples["resident"].splitlines()
                     if ln.startswith("- wiki：")]
        self.assertTrue(any("登记入档" in ln or "ingest" in ln for ln in wiki_line)
                        or "ingest" in samples["resident"])

    def test_write_tao_md_renders_archive_lines(self):
        from backend import sandbox_docs as sd
        tmp = Path(tempfile.mkdtemp(prefix="tmpl_write_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        saved_root = sd.OUTPUT_ROOT
        sd.OUTPUT_ROOT = str(tmp)   # 模块属性注入（照 test_v0152 姿势），不碰真实 /share
        try:
            cwd = tmp / "cap1"
            path = sd.write_tao_md(str(cwd), "team", "cap1")
            self.assertTrue(path)
            self.assertIn("archive.py grep", Path(path).read_text(encoding="utf-8"))
        finally:
            sd.OUTPUT_ROOT = saved_root


# ================================================================ ⑦ health archive_count

class TestHealthArchiveCount(unittest.TestCase):
    """⑦ /api/health 知识库段有 archive_count（登记表数据行数）."""

    def test_llmwiki_status_has_archive_count(self):
        try:
            from backend import main as studio_main
        except ImportError as e:
            self.skipTest(f"backend.main 依赖不可用（宿主无 fastapi）：{e}")
        r = studio_main._llmwiki_status()
        self.assertIn("archive_count", r)
        self.assertIsInstance(r["archive_count"], int)
        # 与独立重算对账（读同一份登记表）
        reg = Path(r["llmwiki_path"]) / "sources" / "_档案登记表.md"
        expect = 0
        try:
            lines = reg.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for ln in lines:
            s = ln.strip()
            if not s.startswith("|") or set(s) <= set("|-: "):
                continue
            parts = s.split("|")
            if len(parts) > 1 and "编号" in parts[1]:
                continue
            expect += 1
        self.assertEqual(r["archive_count"], expect)


# ================================================================ 补做：宿主直跑保护与健壮性

def _load_archive_module():
    """importlib 载入仓库里的 archive.py（模块属性可注入，供打桩）."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("archive_mod_v0220", ARCHIVE_SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestHostGuardAndRobustness(unittest.TestCase):
    """首验打回补做（验收节补做范围 1/3）：宿主直跑保护、目标判存、单件失败不中断."""

    def test_guard_blocks_without_explicit_root(self):
        """① ARCHIVE_WIKI_ROOT 空＋临时 cwd：init/ingest 都退 2、一个文件不碰."""
        cwd = Path(tempfile.mkdtemp(prefix="guard_cwd_"))
        self.addCleanup(lambda: shutil.rmtree(cwd, ignore_errors=True))
        env = os.environ.copy()
        env["ARCHIVE_WIKI_ROOT"] = ""   # 空值视同未设
        for cmd in ("init", "ingest"):
            r = subprocess.run([sys.executable, str(ARCHIVE_SRC), cmd],
                               env=env, cwd=str(cwd), capture_output=True,
                               text=True, timeout=60)
            self.assertEqual(r.returncode, 2, f"{cmd}: {r.stdout}{r.stderr}")
            self.assertIn("宿主直跑保护", r.stderr)
            self.assertIn("ARCHIVE_WIKI_ROOT", r.stderr)
        self.assertEqual(os.listdir(cwd), [], "临时 cwd 不出现任何文件")

    def test_guard_allows_explicit_root_or_factory_location(self):
        """② 显式设根放行；从出厂位置（<根>/_meta/archive/）运行也放行."""
        share = Path(tempfile.mkdtemp(prefix="guard_ok_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        env = os.environ.copy()
        env["ARCHIVE_WIKI_ROOT"] = str(share / "llmwiki")
        r = subprocess.run([sys.executable, str(ARCHIVE_SRC), "init"], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith(f"档案库根：{share / 'llmwiki'}"),
                        r.stdout)
        # 出厂位置放行：不设环境变量
        root2 = Path(tempfile.mkdtemp(prefix="guard_factory_"))
        self.addCleanup(lambda: shutil.rmtree(root2, ignore_errors=True))
        (root2 / "_meta" / "archive").mkdir(parents=True)
        shutil.copy(ARCHIVE_SRC, root2 / "_meta" / "archive" / "archive.py")
        env2 = os.environ.copy()
        env2.pop("ARCHIVE_WIKI_ROOT", None)
        r = subprocess.run([sys.executable, str(root2 / "_meta" / "archive" / "archive.py"), "init"],
                           env=env2, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith(f"档案库根：{root2}"), r.stdout)
        self.assertTrue((root2 / "sources" / "文献").is_dir())

    def test_existing_target_not_overwritten(self):
        """③ 搬件前判目标已存在：不搬不覆盖、源件留在入档口、计入跳过."""
        mod = _load_archive_module()
        share = Path(tempfile.mkdtemp(prefix="guard_target_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        wiki = share / "llmwiki"
        for d in ("sources/文献", "sources/书籍", "sources/_inbox/主人"):
            (wiki / d).mkdir(parents=True)
        (wiki / "sources/_档案登记表.md").write_text(
            "| 编号 | 大类 | 题名 | 一句简介 | 来源 | 入档日 |\n|---|---|---|---|---|---|\n",
            encoding="utf-8")
        target = wiki / "sources/文献/WX-0001_文献_目标件.pdf"
        target.write_bytes(b"%PDF-1.4 already archived placeholder\n")
        inbox = wiki / "sources/_inbox/主人"
        (inbox / "目标件.pdf").write_bytes(b"%PDF-1.4 brand new content\n")
        (inbox / "入档单.md").write_text("目标件.pdf｜文献｜新内容同名件｜查目标时｜工单自造\n",
                                         encoding="utf-8")
        mod.WIKI = str(wiki)
        mod.SOURCES = str(wiki / "sources")
        mod.INBOX = str(wiki / "sources/_inbox")
        mod.REGISTRY = str(wiki / "sources/_档案登记表.md")
        mod.LOCK_FILE = str(wiki / "_meta/archive/.archive.lock")
        saved_seq = mod._next_seq
        mod._next_seq = lambda cat, code: 1   # 打桩：模拟并发窗口（编号撞已有目标）
        import contextlib
        import io
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = mod.cmd_ingest()
        finally:
            mod._next_seq = saved_seq
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        self.assertIn("[跳过] 目标已存在（不覆盖）", out)
        self.assertIn("入档 0 件／跳过 1 件", out)
        self.assertEqual(target.read_bytes(), b"%PDF-1.4 already archived placeholder\n",
                         "已存目标不被覆盖")
        self.assertEqual((inbox / "目标件.pdf").read_bytes(),
                         b"%PDF-1.4 brand new content\n", "源件原样留在入档口")

    def test_single_item_oserror_does_not_abort_round(self):
        """④ 单件 OSError 不中断：其余件照常入档、末尾报失败数、退出 1."""
        mod = _load_archive_module()
        share = Path(tempfile.mkdtemp(prefix="guard_fail_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        env = os.environ.copy()
        env["ARCHIVE_WIKI_ROOT"] = str(share / "llmwiki")
        r = subprocess.run([sys.executable, str(ARCHIVE_SRC), "init"], env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        wiki = share / "llmwiki"
        inbox = wiki / "sources/_inbox/主人"
        (inbox / "A件.pdf").write_bytes(_build_pdf(["First item will fail on rename."]))
        (inbox / "B件.pdf").write_bytes(_build_pdf(["Second item succeeds."]))
        (inbox / "入档单.md").write_text(
            "A件.pdf｜文献｜失败样例件｜查失败时｜工单自造\n"
            "B件.pdf｜文献｜成功样例件｜查成功时｜工单自造\n", encoding="utf-8")
        mod.WIKI = str(wiki)
        mod.SOURCES = str(wiki / "sources")
        mod.INBOX = str(wiki / "sources/_inbox")
        mod.REGISTRY = str(wiki / "sources/_档案登记表.md")
        mod.LOCK_FILE = str(wiki / "_meta/archive/.archive.lock")
        from unittest import mock
        import contextlib
        import io
        real_rename = os.rename

        def flaky_rename(src, dst):
            if not flaky_rename.called:          # 第一件（甲）搬件失败
                flaky_rename.called = True
                raise OSError("disk full")
            return real_rename(src, dst)          # 其余件照真搬
        flaky_rename.called = False
        buf = io.StringIO()
        with mock.patch("os.rename", side_effect=flaky_rename):
            with contextlib.redirect_stdout(buf):
                rc = mod.cmd_ingest()
        out = buf.getvalue()
        self.assertEqual(rc, 1, out)
        self.assertIn("[失败] 主人/A件.pdf：disk full", out)
        self.assertIn("[入档] 主人/B件.pdf", out)
        self.assertIn("入档 1 件／跳过 0 件", out)
        self.assertIn("失败 1 件", out)
        self.assertTrue((inbox / "A件.pdf").exists(), "失败的源件不被搬走")
        self.assertTrue((wiki / "sources/文献/WX-0001_文献_B件.pdf").is_file(),
                        "成功件照常入档（A 未占号，B 按现况取 0001）")

    def test_entrypoint_whole_version_matches_source_marker(self):
        """⑤ entrypoint 传给 --whole … archive 的版本号与源文件标记一致（都为 2）."""
        text = ENTRYPOINT.read_text(encoding="utf-8")
        m = re.search(r'studio_factory_ensure\.py --whole "\$LLWIKI/_meta/archive/archive\.py" '
                      r'"archive" (\d+)', text)
        self.assertIsNotNone(m, "entrypoint 里找不到 archive 的 --whole 调用")
        src_first = ARCHIVE_SRC.read_text(encoding="utf-8").splitlines()[1]
        ms = re.match(r"#\s*studio-factory:\s*archive\s+v=(\d+)", src_first)
        self.assertIsNotNone(ms, "archive.py 头部没有版本标记")
        self.assertEqual(m.group(1), ms.group(1))
        self.assertEqual(m.group(1), "2")

    def test_factory_upgrades_v1_archive_file(self):
        """⑥ 预置 archive v=1 旧文件 → 跑出厂段被整文件替换为当前版（v=2）."""
        share = Path(tempfile.mkdtemp(prefix="factory_arch1_"))
        self.addCleanup(lambda: shutil.rmtree(share, ignore_errors=True))
        _run_factory(share)   # 先出厂段建骨架（含当前版 archive.py）
        target = share / "llmwiki/_meta/archive/archive.py"
        target.write_text("# studio-factory: archive v=1\nprint('旧版工具')\n",
                          encoding="utf-8")
        out = _run_factory(share)
        cur = target.read_text(encoding="utf-8")
        self.assertIn("studio-factory: archive v=2", cur)
        self.assertIn("宿主直跑保护", cur)
        self.assertNotIn("print('旧版工具')", cur)
        self.assertIn("archive v1 -> v2", out, "升级有日志")


if __name__ == "__main__":
    unittest.main(verbosity=2)
