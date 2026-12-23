#!/usr/bin/env python3
"""v0.20 系列单测：四处版本真源动态比对＋studio-desk 参数规则／放行闸＋
席位说明死命令段／技能适配度 frontmatter 覆盖／Dockerfile.deps 截图包静态检查
（README 三十二节；工单第 28 班 2026-12-06）.

纪律（同 test_v0180/v0190）：
- 只读仓库源码＋临时目录假数据，不碰 /share、不发任何 X 事件、不截图；
- studio-desk 参数规则走 STUDIO_DESK_DRY_RUN=1；拟人链路与放行闸用 mock 替身
  （xd 记录器／桌面探活／截图），同样不发事件、不截图、不依赖现场放行标记；
- **本文件不钉死版本号**：版本每班前进，钉死就每班必挂（沿 test_v0170/v0190 写法）。

跑法（容器内或宿主）：python3 tests/test_v0200.py   （标准库 unittest）
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

STUDIO_DESK = ROOT / "bin" / "studio-desk"
SKILLS = ROOT / "backend" / "skills.py"
SANDBOX_DOCS = ROOT / "backend" / "sandbox_docs.py"
DOCKERFILE = ROOT / "Dockerfile.deps"


def _load_module(path: Path, name: str):
    # 无 .py 扩展名的启动器 spec_from_file_location 推不出 loader，显式给
    # SourceFileLoader（test_v0180 实测教训）。
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, str(path), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestV0200VersionSources(unittest.TestCase):
    """① VERSION＝FastAPI version＝app_version＝徽章：四处相等，不钉死数字."""

    def test_four_version_sources_equal(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(ver, r"^\d+\.\d+\.\d+$", "VERSION 应是 X.Y.Z")
        main_src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        # RENAME-2a：接口自述版本改读 APP_VERSION（＝VERSION 文件，README 四十二.5）
        m = re.search(r'FastAPI\([^)]*?version=APP_VERSION', main_src, re.S)
        self.assertIsNotNone(m, "main.py 里找不到 FastAPI(version=…)")
        self.assertIsNotNone(re.search(r'APP_VERSION\s*=\s*\(APP_DIR / "VERSION"\)\.read_text', main_src),
                             "main.py APP_VERSION 应读 VERSION 文件")
        m2 = re.search(r'"app_version":\s*"([^"]+)"', main_src)
        self.assertIsNotNone(m2, "main.py 里找不到 app_version 字段")
        self.assertEqual(m2.group(1), ver, "app_version 应与 VERSION 一致")
        badge = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        m3 = re.search(r"v(\d+\.\d+\.\d+)", badge)
        self.assertIsNotNone(m3, "index.html 徽章里找不到 vX.Y.Z")
        self.assertEqual(m3.group(1), ver, "徽章版本应与 VERSION 一致")

    def test_this_file_has_no_hardcoded_version(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        src = Path(__file__).read_text(encoding="utf-8")
        self.assertNotIn(ver, src, "本文件不得钉死版本号（版本每班前进，钉死就每班必挂）")
        self.assertNotRegex(src, r"v\d+\.\d+\.\d+", "本文件不得出现 vX.Y.Z 字面量")


class TestStudioDeskArgs(unittest.TestCase):
    """② studio-desk 参数规则（全部 dry-run：不发事件、不截图、不等待）."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(STUDIO_DESK, "studio_desk_under_test")

    def _run(self, argv):
        env = dict(os.environ)
        env["STUDIO_DESK_DRY_RUN"] = "1"
        with mock.patch.dict(os.environ, env, clear=True):
            return self.mod.main(argv)

    def test_valid_args_accepted(self):
        for argv in (
            ["click", "100", "200"],
            ["scroll", "down", "3"],
            ["key", "ctrl+a"],
            ["type", "你好"],
            ["wait", "5"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self._run(argv), 0, f"正样例应通过: {argv}")

    def test_invalid_args_rejected_with_usage_code(self):
        for argv in (
            ["click", "100"],
            ["click", "a", "b"],
            ["scroll", "sideways"],
            ["move", "-1", "5"],
            ["wait", "x"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self._run(argv), 2, f"反样例应用法错退出 2: {argv}")


class _XdRecorder:
    """替身 xd：记录每次调用的参数，按首参回预置 stdout（不发任何 X 事件）."""

    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def __call__(self, *args, check=True):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0,
                                          stdout=self.replies.get(args[0], ""),
                                          stderr="")


class TestStudioDeskHumanChain(unittest.TestCase):
    """拟人链路（mock xd 记录器，不发 X 事件）：move 只移动不点击、链首钉真实起点、
    click/doubleclick 按下抬起次数正确."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(STUDIO_DESK, "studio_desk_chain_under_test")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old_cwd = os.getcwd()
        os.chdir(tmp.name)          # 日志/截图落临时目录，gap_wait 读到空日志
        self.addCleanup(os.chdir, old_cwd)
        gate = Path(tmp.name) / "desk-enabled"
        gate.write_text("", encoding="utf-8")
        p = mock.patch.object(self.mod, "GATE_PATH", str(gate))
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(self.mod, "desktop_alive",
                               return_value=(True, "在（:99，1280x800）"))
        p2.start()
        self.addCleanup(p2.stop)
        p3 = mock.patch.object(self.mod, "take_shot",
                               return_value=(1, Path("s.png")))
        p3.start()
        self.addCleanup(p3.stop)

    def _run(self, rec, argv):
        with mock.patch.object(self.mod, "xd", rec):
            return self.mod.main(argv)

    @staticmethod
    def _chain_points(rec):
        pts = []
        for call in rec.calls:
            if call and call[0] == "mousemove":
                for i, token in enumerate(call):
                    if token == "mousemove":
                        pts.append((int(call[i + 1]), int(call[i + 2])))
        return pts

    def test_move_only_moves_no_button_events(self):
        rec = _XdRecorder({"getmouselocation": "x:400 y:250 screen:0 window:9"})
        rc = self._run(rec, ["move", "100", "100"])
        self.assertEqual(rc, 0)
        kinds = [c[0] for c in rec.calls]
        self.assertEqual(kinds.count("getmouselocation"), 1, "取位置应恰好一次")
        self.assertEqual(kinds.count("mousemove"), 1, "move 只发一条链式 mousemove 命令")
        for call in rec.calls:
            for bad in ("mousedown", "mouseup", "click"):
                self.assertNotIn(bad, call, f"move 不得发 {bad}")

    def test_click_presses_once(self):
        rec = _XdRecorder({"getmouselocation": "x:400 y:250 screen:0 window:9"})
        rc = self._run(rec, ["click", "100", "100"])
        self.assertEqual(rc, 0)
        kinds = [c[0] for c in rec.calls]
        self.assertEqual(kinds.count("mousedown"), 1, "click 应恰好一次按下")
        self.assertEqual(kinds.count("mouseup"), 1, "click 应恰好一次抬起")

    def test_doubleclick_presses_twice(self):
        rec = _XdRecorder({"getmouselocation": "x:400 y:250 screen:0 window:9"})
        rc = self._run(rec, ["doubleclick", "100", "100"])
        self.assertEqual(rc, 0)
        kinds = [c[0] for c in rec.calls]
        self.assertEqual(kinds.count("mousedown"), 2, "doubleclick 应两次按下")
        self.assertEqual(kinds.count("mouseup"), 2, "doubleclick 应两次抬起")

    def test_chain_starts_at_true_pointer(self):
        rec = _XdRecorder({"getmouselocation": "x:500 y:300 screen:0 window:123"})
        rc = self._run(rec, ["move", "100", "100"])
        self.assertEqual(rc, 0)
        pts = self._chain_points(rec)
        self.assertGreaterEqual(len(pts), 4, "链上点应≥4（首点＋末点＋中间≥2）")
        self.assertLessEqual(abs(pts[0][0] - 500), 2, "链首 x 应在真实起点 (500,300) ±2px")
        self.assertLessEqual(abs(pts[0][1] - 300), 2, "链首 y 应在真实起点 (500,300) ±2px")
        self.assertLessEqual(abs(pts[-1][0] - 100), 2, "链尾 x 应在目标 (100,100) ±2px")
        self.assertLessEqual(abs(pts[-1][1] - 100), 2, "链尾 y 应在目标 (100,100) ±2px")
        self.assertGreaterEqual(len(pts) - 2, 2, "中间 mousemove 不少于 2 个")


class TestStudioDeskGate(unittest.TestCase):
    """③ 放行闸（GATE_PATH 指到临时目录里不存在的文件，不依赖现场标记）：
    click 拒 4、status 可用 0、ocr 回 3（未安装判定在闸前）."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(STUDIO_DESK, "studio_desk_gate_under_test")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        missing = str(Path(tmp.name) / "desk-enabled")
        p = mock.patch.object(self.mod, "GATE_PATH", missing)
        p.start()
        self.addCleanup(p.stop)
        env_patch = mock.patch.dict(os.environ, {"STUDIO_DESK_DRY_RUN": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_click_denied_without_gate(self):
        rc = self.mod.main(["click", "640", "400"])
        self.assertEqual(rc, 4, "未放行时 click 应被拒（退出码 4）")

    def test_status_usable_without_gate(self):
        rc = self.mod.main(["status"])
        self.assertEqual(rc, 0, "status 是查询，未放行也应可用（退出码 0）")

    def test_ocr_reports_uninstalled_even_without_gate(self):
        rc = self.mod.main(["ocr"])
        self.assertEqual(rc, 3, "ocr 未安装，未放行时也回退出码 3（判定在闸前）")


class TestSeatDocDeadOrder(unittest.TestCase):
    """④ 席位说明：Resident 模板含死命令段与规程入口；另两组不含."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(SANDBOX_DOCS, "sandbox_docs_under_test")

    def test_resident_template_has_dead_order(self):
        t = self.mod.tao_md_text("", "Resident", "/share/resident")
        for key in ("死命令", "/vnc", "只读不发"):
            self.assertIn(key, t, f"Resident 模板应含「{key}」")
        # 死命令 12 条编号齐全
        for n in range(1, 13):
            self.assertRegex(t, rf"(?m)^{n}\. ", f"死命令缺第 {n} 条")

    def test_other_group_templates_have_no_dead_order(self):
        for kind, name, cwd in (("", "cap1", "/share/cap1"),
                                ("", "solo1", "/share/solo1")):
            with self.subTest(group=name):
                t = self.mod.tao_md_text(kind, name, cwd)
                self.assertNotIn("死命令", t, f"{name} 组模板不应含死命令段")


class TestSkillPortabilityOverride(unittest.TestCase):
    """④ 适配度：frontmatter portability: 显式覆盖优先于标记启发式."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(SKILLS, "skills_under_test")

    def _make_skill(self, frontmatter: str, body: str):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name) / "vnc"
        d.mkdir()
        (d / "SKILL.md").write_text(f"---\n{frontmatter}---\n{body}", encoding="utf-8")
        return d

    def test_frontmatter_portability_wins_over_markers(self):
        # 正文带宿主标记（herdr pane、vnc、5919），启发式会判 host_only；
        # frontmatter 写 portability: ready → 以它为准。
        d = self._make_skill(
            "name: vnc\ndescription: 沙箱桌面规程\nportability: ready\n",
            "正文含 herdr pane、vnc、5919 等宿主标记，仍应判 ready。\n")
        info = self.mod._parse_skill(d)
        self.assertIsNotNone(info)
        self.assertEqual(info["portability"], "ready")

    def test_no_frontmatter_portability_falls_back_to_markers(self):
        d = self._make_skill(
            "name: vnc\ndescription: x\n",
            "正文含 herdr pane 标记，无显式覆盖 → 启发式判 host_only。\n")
        info = self.mod._parse_skill(d)
        self.assertEqual(info["portability"], "host_only")

    def test_invalid_frontmatter_value_falls_back_to_markers(self):
        d = self._make_skill(
            "name: vnc\ndescription: x\nportability: whatever\n",
            "正文含 herdr pane 标记，非法值回退启发式 → host_only。\n")
        info = self.mod._parse_skill(d)
        self.assertEqual(info["portability"], "host_only")


class TestV0200StaticChecks(unittest.TestCase):
    """④ 静态检查：Dockerfile.deps apt 行含 scrot（截图用，不装文字识别）."""

    def test_dockerfile_installs_scrot(self):
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        apt_block = re.search(r"RUN apt-get update.*?rm -rf /var/lib/apt/lists/\*",
                              dockerfile, re.S)
        self.assertIsNotNone(apt_block, "Dockerfile.deps 应有 apt-get 安装块")
        self.assertIn("scrot", apt_block.group(0), "apt 安装行应含 scrot")
        # 只加截图：不得引入文字识别（tesseract 等）
        self.assertNotIn("tesseract", apt_block.group(0), "不应装文字识别")

    def test_studio_desk_exists_and_executable(self):
        import stat as stat_mod
        self.assertTrue(STUDIO_DESK.is_file(), "bin/studio-desk 应存在")
        mode = STUDIO_DESK.stat().st_mode
        self.assertTrue(mode & (stat_mod.S_IXUSR | stat_mod.S_IXGRP | stat_mod.S_IXOTH),
                        "bin/studio-desk 应带可执行位")


if __name__ == "__main__":
    unittest.main(verbosity=2)
