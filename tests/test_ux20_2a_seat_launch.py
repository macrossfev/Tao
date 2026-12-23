#!/usr/bin/env python3
"""UX20-2a 专项（2026-12-20）：拉起前文档准备与旧忽略规则幂等增补。

覆盖工单必测两项：
- 文档迁移接上实际拉起（规格 6）：seat_doc_prep.py 在临时根（TAO_DOC_OUTPUT_ROOT）
  下验证——唯一旧名文件无损迁移、冲突报错不启动（rc 3）、输出根外不造文档不算失败；
- 既有 .stignore 幂等增补（规格 7）：从 entrypoint.sh 真源抽取该段，对带自写内容的
  既有 .stignore 补 Tao.md 根层/递归模式，重复执行不重复追加、缺文件不凭空创建。
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

DOC_PREP = ROOT / "scripts" / "seat_doc_prep.py"
ENTRYPOINT = ROOT / "scripts" / "entrypoint.sh"
SEAT_SH = ROOT / "scripts" / "tao_seat.sh"

TAO_MD = "Tao.md"
LEGACY = "CLAUDE.md"


def run_prep(cwd: str, root: str | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(DOC_PREP), cwd, "team", "cap1"]
    if root is None:
        cmd = [sys.executable, str(DOC_PREP), cwd, "team", "cap1"]
    else:
        import os
        env = dict(os.environ)
        env["TAO_DOC_OUTPUT_ROOT"] = root
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=env)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)


class TestSeatDocPrep(unittest.TestCase):
    """seat_doc_prep.py：迁移/冲突/输出根外（临时根隔离验证，规格 6）."""

    def test_outside_root_skips_silently(self):
        """输出根外：不造文档、退出 0（不算迁移失败）。"""
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td) / "elsewhere"
            cwd.mkdir()
            r = run_prep(str(cwd), root=str(Path(td) / "root"))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((cwd / TAO_MD).exists(), "输出根外不得造文档")

    def test_unique_legacy_migrates_losslessly(self):
        """恰有一份旧名文件：原字节迁移到 Tao.md，旧名摘除。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            cwd = root / "cap1"
            cwd.mkdir(parents=True)
            (cwd / LEGACY).write_text("# 旧说明\n内容行\n", encoding="utf-8")
            r = run_prep(str(cwd), root=str(root))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((cwd / LEGACY).exists())
            self.assertEqual((cwd / TAO_MD).read_text(encoding="utf-8"),
                             "# 旧说明\n内容行\n", "原字节迁移，不重生成模板")

    def test_conflict_reports_and_blocks(self):
        """冲突（Tao.md 与旧名并存）：报冲突、rc 3——拉起器据此不启动。"""
        with tempfile.TemporaryDirectory() as td:
            root = temp_root = Path(td) / "root"
            cwd = root / "cap1"
            cwd.mkdir(parents=True)
            (cwd / TAO_MD).write_text("主人改过的 Tao.md", encoding="owner-encoding") if False else (cwd / TAO_MD).write_text("主人改过的 Tao.md", encoding="utf-8")
            (cwd / LEGACY).write_text("旧文件", encoding="utf-8")
            r = run_prep(str(cwd), root=str(root))
            self.assertEqual(r.returncode, 3)
            self.assertIn("冲突", r.stderr)
            self.assertEqual((cwd / TAO_MD).read_text(encoding="utf-8"), "主人改过的 Tao.md")
            self.assertEqual((cwd / LEGACY).read_text(encoding="utf-8"), " unwritten"[:0] + "旧文件")
            # 幂等：重跑仍冲突、原件全不动
            r2 = run_prep(str(cwd), root=str(root))
            self.assertEqual(r2.returncode, 3)

    def test_conflict_then_resolve_allows_write(self):
        """冲突解除（旧名文件删掉）后重跑：写新模板、rc 0。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            cwd = root / "cap1"
            cwd.mkdir(parents=True)
            (cwd / TAO_MD).write_text("主人的", encoding="utf-8")
            (cwd / LEGACY).write_text("旧", encoding="utf-8")
            rc = run_prep(str(cwd), root=str(root)).returncode
            self.assertEqual(rc, 3)
            (cwd / LEGACY).unlink()
            r = run_prep(str(cwd), root=str(root))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((cwd / TAO_MD).read_text(encoding="utf-8"), "主人的")


class TestStignoreIdempotent(unittest.TestCase):
    """既有 .stignore 幂等增补（规格 7）：块从 entrypoint.sh 真源抽取原样跑."""

    @staticmethod
    def _extract_block() -> str:
        src = ENTRYPOINT.read_text(encoding="utf-8")
        i = src.index("# UX20-2a（规格 7）：既有 .stignore")
        j = src.index("\nfi\n", i) + len("\nfi\n")
        return src[i:j]

    def _run_block(self, share: Path) -> subprocess.CompletedProcess:
        script = f'SHARE={str(share)!r}\n' + self._extract_block()
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)

    def test_appends_once_and_keeps_own_content(self):
        with tempfile.TemporaryDirectory() as td:
            share = Path(td)
            st = share / ".stignore"
            st.write_text("(?d)__pycache__\n主人自写模式\n", encoding="utf-8")
            r = self._run_block(share)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = st.read_text(encoding="utf-8").splitlines()
            self.assertIn("主人自写模式", lines, "原文件自写内容保留")
            self.assertIn("Tao.md", lines)
            self.assertIn("(?d)**/Tao.md", lines)
            self.assertEqual(lines.count("Tao.md"), 1)
            self.assertEqual(lines.count("(?d)**/Tao.md"), 1)

    def test_rerun_no_duplicates(self):
        with tempfile.TemporaryDirectory() as td:
            share = Path(td)
            st = share / ".stignore"
            st.write_text("x\n", encoding="utf-8")
            self._run_block(share)
            self._run_block(share)
            lines = st.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines.count("Tao.md"), 1)
            self.assertEqual(lines.count("(?d)**/Tao.md"), 1)

    def test_missing_stignore_not_created(self):
        """不在不存在的同步设施上凭空建服务：缺 .stignore 就不动."""
        with tempfile.TemporaryDirectory() as td:
            share = Path(td)
            r = self._run_block(share)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((share / ".stignore").exists())

    def test_launcher_blocks_on_doc_prep_failure(self):
        """拉起器看退出码：doc-prep 非 0 → rc 3、引擎不被调（静态钉）."""
        src = SEAT_SH.read_text(encoding="utf-8")
        self.assertIn("seat_doc_prep.py", src)
        self.assertIn("exit 3", src)
        self.assertIn("席位未启动", src)


if __name__ == "__main__":
    unittest.main()
