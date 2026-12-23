#!/usr/bin/env python3
"""test_ux20_1_tao_md.py — UX20-1 专项：write_tao_md 幂等迁移（临时根目录）。

不碰真实 /share（OUTPUT_ROOT 模块属性注入，照 test_v0220 姿势）；
不起模型/服务；只用标准库。
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import sandbox_docs as sd  # noqa: E402


class TestWriteTaoMdMigration(unittest.TestCase):
    """规格 R1 第 3 条：Tao.md 正式名＋无损迁移＋冲突保全＋输出根外不写。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ux20_1_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        saved = sd.OUTPUT_ROOT
        sd.OUTPUT_ROOT = str(self.tmp)
        self.addCleanup(setattr, sd, "OUTPUT_ROOT", saved)

    # —— 三者皆无：写新模板 ——

    def test_creates_template_when_nothing(self):
        cwd = self.tmp / "cap1"
        rv = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertTrue(rv.endswith("Tao.md"), rv)
        text = Path(rv).read_text(encoding="utf-8")
        self.assertEqual(text, sd.tao_md_text("team", "cap1", str(cwd)), "写的是模板")
        self.assertIn("archive.py grep", text)

    # —— 已有 Tao.md：原样保留，不覆盖 ——

    def test_existing_tao_md_untouched(self):
        cwd = self.tmp / "cap1"
        cwd.mkdir(parents=True)
        target = cwd / "Tao.md"
        target.write_text("# 用户自己改过的说明\n", encoding="utf-8")
        before = target.read_bytes()
        mtime = target.stat().st_mtime_ns
        rv = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertEqual(rv, str(target))
        self.assertEqual(target.read_bytes(), before, "已有 Tao.md 内容原样保留")
        self.assertEqual(target.stat().st_mtime_ns, mtime, "未被触碰（mtime 不变）")

    # —— 恰一份旧名：原字节＋权限迁移，不重生成模板 ——

    def _migrate_case(self, legacy_name: str):
        cwd = self.tmp / ("g_" + legacy_name)
        cwd.mkdir(parents=True)
        src = cwd / legacy_name
        payload = "# 我自己的老说明 bytes-A7F3\n".encode("utf-8")
        src.write_bytes(payload)
        os.chmod(src, 0o640)
        rv = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertEqual(rv, str(cwd / "Tao.md"), rv)
        target = cwd / "Tao.md"
        self.assertEqual(target.read_bytes(), payload, "原字节迁移")
        self.assertEqual(
            stat.S_IMODE(target.stat().st_mode), 0o640, "权限保持"
        )
        self.assertFalse(src.exists(), "旧名文件已改名不存在")

    def test_migrate_unique_upper_legacy(self):
        self._migrate_case("CLAUDE.md")

    def test_migrate_unique_lower_legacy(self):
        self._migrate_case("claude.md")

    def test_migration_is_idempotent(self):
        cwd = self.tmp / "cap1"
        cwd.mkdir(parents=True)
        (cwd / "CLAUDE.md").write_bytes("# 老说明 ID7Q\n".encode("utf-8"))
        first = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertTrue(first)
        before = Path(first).read_bytes()
        mtime = Path(first).stat().st_mtime_ns
        second = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertEqual(second, first)
        self.assertEqual(Path(first).read_bytes(), before, "二次调用内容不变")
        self.assertEqual(Path(first).stat().st_mtime_ns, mtime, "二次调用不触碰文件")

    # —— 冲突：保全原件、报路径、不打印正文、不算迁移成功 ——

    def _run_capture(self, cwd: Path):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rv = sd.write_tao_md(str(cwd), "team", "cap1")
        return rv, err.getvalue()

    def test_conflict_new_plus_old(self):
        cwd = self.tmp / "cap1"
        cwd.mkdir(parents=True)
        tao = cwd / "Tao.md"
        tao.write_bytes(" 新版 NEW1\n".encode("utf-8"))
        old = cwd / "CLAUDE.md"
        old.write_bytes(" 旧版 OLD1 带正文标记\n".encode("utf-8"))
        rv, err = self._run_capture(cwd)
        self.assertEqual(rv, "", "冲突返回空串（不算迁移成功）")
        self.assertEqual(tao.read_bytes(), " 新版 NEW1\n".encode("utf-8"), "Tao.md 未被覆盖")
        self.assertEqual(old.read_bytes(), " 旧版 OLD1 带正文标记\n".encode("utf-8"), "原件保留")
        self.assertIn(str(tao), err, "冲突报 Tao.md 路径")
        self.assertIn(str(old), err, "冲突报旧名路径")
        self.assertNotIn("OLD1 带正文标记", err, "不打印正文")

    def test_conflict_two_legacy_names(self):
        cwd = self.tmp / "cap1"
        cwd.mkdir(parents=True)
        upper = cwd / "CLAUDE.md"
        upper.write_bytes(" 大写旧名 U9K\n".encode("utf-8"))
        lower = cwd / "claude.md"
        lower.write_bytes(" 小写旧名 L2M\n".encode("utf-8"))
        rv, err = self._run_capture(cwd)
        self.assertEqual(rv, "")
        self.assertFalse((cwd / "Tao.md").exists(), "冲突时不新建 Tao.md")
        self.assertEqual(upper.read_bytes(), " 大写旧名 U9K\n".encode("utf-8"), "两份原件全保留")
        self.assertEqual(lower.read_bytes(), " 小写旧名 L2M\n".encode("utf-8"), "两份原件全保留")
        self.assertIn(str(upper), err)
        self.assertIn(str(lower), err)
        self.assertNotIn("U9K", err)
        self.assertNotIn("L2M", err)

    # —— 输出根外不写 ——

    def test_outside_output_root_not_written(self):
        outside = Path(tempfile.mkdtemp(prefix="ux20_1_out_"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        rv = sd.write_tao_md(str(outside), "team", "cap1")
        self.assertEqual(rv, "", "输出根外返回空串")
        self.assertFalse((outside / "Tao.md").exists(), "输出根外不写")

    # —— 竞态：目标恰在检查后出现，绝不覆盖（确定性模拟） ——

    def test_race_target_appears_before_link(self):
        """迁移路径：os.link 前目标刚出现 → FileExistsError 路径，原件全不动。"""
        import unittest.mock as mock
        cwd = self.tmp / "cap1"
        cwd.mkdir(parents=True)
        src = cwd / "CLAUDE.md"
        src.write_bytes("# 旧名原件 RACE-A\n".encode("utf-8"))
        real_link = os.link

        def racer_link(src_, dst_, *a, **kw):
            # 模拟另一个进程恰在此刻落下 Tao.md
            Path(dst_).write_bytes("# 别人刚写的 Tao.md RACE-B\n".encode("utf-8"))
            return real_link(src_, dst_, *a, **kw)

        with mock.patch("os.link", side_effect=racer_link):
            rv = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertEqual(rv, "", "目标刚出现＝冲突，返回空串不算迁移成功")
        self.assertEqual((cwd / "Tao.md").read_bytes(),
                         "# 别人刚写的 Tao.md RACE-B\n".encode("utf-8"),
                         "刚出现的 Tao.md 未被覆盖")
        self.assertEqual(src.read_bytes(), "# 旧名原件 RACE-A\n".encode("utf-8"),
                         "旧名原件未被移除/未被动")

    def test_race_target_appears_before_create(self):
        """新模板路径：排他创建前目标刚出现 → 按已有 Tao.md 保留，不重试覆盖。"""
        import unittest.mock as mock
        cwd = self.tmp / "cap1"
        cwd.mkdir(parents=True)
        target = cwd / "Tao.md"
        real_open = os.open

        def racer_open(path, flags, *a, **kw):
            if flags & os.O_CREAT and flags & os.O_EXCL and Path(path).name == "Tao.md":
                # 模拟另一个进程恰在此刻抢先排他创建
                real_open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                with os.fdopen(real_open(str(path), os.O_WRONLY), "w",
                               encoding="utf-8") as f:
                    f.write("# 抢先者内容 RACE-C\n")
            return real_open(path, flags, *a, **kw)

        with mock.patch("os.open", side_effect=racer_open):
            rv = sd.write_tao_md(str(cwd), "team", "cap1")
        self.assertEqual(rv, str(target), "恰在此刻出现＝按已有 Tao.md 保留")
        self.assertEqual(target.read_bytes(), "# 抢先者内容 RACE-C\n".encode("utf-8"),
                         "抢先内容未被模板覆盖（O_EXCL 不重试）")


class TestStignoreTemplateStatic(unittest.TestCase):
    """UX20-1 补做①：同步忽略模板静态断言（不运行 Syncthing/up.sh）。"""

    ROOT = Path(__file__).resolve().parent.parent

    def test_template_has_tao_md_and_legacy_compat(self):
        text = (self.ROOT / "syncthing" / "stignore.template").read_text(encoding="utf-8")
        lines = set(text.splitlines())
        for pat in ("(?d)**/Tao.md", "Tao.md",
                    "(?d)**/CLAUDE.md", "CLAUDE.md",
                    "(?d)**/claude.md", "claude.md"):
            self.assertIn(pat, lines, f"模板缺同步忽略条目 {pat}")
        # 现有无关规则原样保留
        for pat in ("(?d).__pycache__", "*.pyc", "(?d).claude", ".DS_Store", "~$*", "*.tmp"):
            self.assertIn(pat, lines, f"既有规则不得顺带改动：{pat}")

    def test_readme_line10_names_tao_md(self):
        line = (self.ROOT / "syncthing" / "README.md").read_text(encoding="utf-8").splitlines()[9]
        self.assertIn("Tao.md", line)
        self.assertIn("CLAUDE.md", line)
        self.assertIn("claude.md", line)


if __name__ == "__main__":
    unittest.main()
