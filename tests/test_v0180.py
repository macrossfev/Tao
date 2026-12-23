#!/usr/bin/env python3
"""v0.18 系列单测：四处版本真源动态比对＋studio-browser 参数规则＋xstartup／
启动器静态检查（README 三十节；工单顺序 7）.

纪律（同 test_v0152.py／test_v0170.py）：
- 只读仓库源码＋在临时环境调 studio-browser 的 main()（STUDIO_BROWSER_DRY_RUN=1，
  且打桩 cdp_ok 不碰真实 9333），不写任何真实路径、不碰 /share、不启动浏览器；
- **本文件不钉死版本号**：版本每班前进，钉死就每班必挂（沿用 test_v0170 的写法）。

跑法（容器内或宿主）：python3 tests/test_v0180.py   （标准库 unittest）
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STUDIO_BROWSER = ROOT / "bin" / "studio-browser"
STUDIO_CDP = ROOT / "bin" / "studio-cdp"
XSTARTUP = ROOT / "scripts" / "desktop.xstartup"


def _load_module(path: Path, name: str):
    # bin 下的启动器没有 .py 扩展名，spec_from_file_location 推不出 loader，
    # 要显式给 SourceFileLoader（实测不带时 spec.loader 为 None）。
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, str(path), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestV0180VersionSources(unittest.TestCase):
    """① VERSION＝app.version＝app_version＝徽章：四处相等，且不钉死具体数字."""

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


class TestStudioBrowserArgRules(unittest.TestCase):
    """② studio-browser 参数规则：0/1 个 URL 放行；多于 1 个或 `-` 开头拒绝（退出码 2）."""

    def setUp(self):
        self.mod = _load_module(STUDIO_BROWSER, "studio_browser_under_test")
        self._old_dry = os.environ.get("STUDIO_BROWSER_DRY_RUN")
        os.environ["STUDIO_BROWSER_DRY_RUN"] = "1"      # 只检查参数，不真启动
        # 打桩 CDP 探测：单测不依赖真实 9333 在不在线
        self._old_cdp_ok = self.mod.cdp_ok
        self.mod.cdp_ok = lambda port: False

    def tearDown(self):
        self.mod.cdp_ok = self._old_cdp_ok
        if self._old_dry is None:
            os.environ.pop("STUDIO_BROWSER_DRY_RUN", None)
        else:
            os.environ["STUDIO_BROWSER_DRY_RUN"] = self._old_dry

    def test_positive_urls_accepted(self):
        for argv in (
            ["https://example.com"],
            ["http://127.0.0.1:8410/"],
            ["about:blank"],
            ["data:text/html,<b>x</b>"],
            [],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.mod.main(argv), 0, f"应放行: {argv!r}")

    def test_negative_args_rejected_with_exit_2(self):
        for argv in (
            ["--no-sandbox"],
            ["-x"],
            ["https://a.example.com", "https://b.example.com"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.mod.main(argv), 2, f"应拒绝（退出码 2）: {argv!r}")


class TestV0180StaticChecks(unittest.TestCase):
    """③ 静态检查：xstartup 的输入法接线顺序＋启动器的端口／地址／旗标."""

    def setUp(self):
        self.xstartup = XSTARTUP.read_text(encoding="utf-8")
        self.browser = STUDIO_BROWSER.read_text(encoding="utf-8")
        self.cdp = STUDIO_CDP.read_text(encoding="utf-8")

    def test_xstartup_im_wiring(self):
        # 写 fcitx5 profile 的那段要在 fcitx5 -d 之前（先写 profile 再拉守护）
        self.assertIn("[Groups/0]", self.xstartup, "xstartup 里找不到 fcitx5 profile 内容")
        self.assertIn("DefaultIM=pinyin", self.xstartup, "profile 应设 DefaultIM=pinyin")
        self.assertLess(
            self.xstartup.index("[Groups/0]"),
            self.xstartup.index("fcitx5 -d"),
            "写 fcitx5 profile 应发生在 fcitx5 -d 之前")
        self.assertIn("GTK_IM_MODULE=fcitx", self.xstartup, "应导出 GTK_IM_MODULE=fcitx")
        self.assertIn("QT_IM_MODULE=fcitx", self.xstartup, "应导出 QT_IM_MODULE=fcitx")
        self.assertIn("XMODIFIERS=@im=fcitx", self.xstartup, "应导出 XMODIFIERS=@im=fcitx")
        self.assertIn("/tmp/studio-desktop.env", self.xstartup,
                      "应把环境写进 /tmp/studio-desktop.env（验收/自动化 source 用）")
        # 终端窗口段一字不动：herdr 终端逻辑仍在
        self.assertIn("/app/bin/studio-herdr", self.xstartup, "herdr 终端窗口段应保持不变")
        self.assertIn('wait "$FB_PID"', self.xstartup, "末尾仍应 wait FB_PID")

    def test_studio_browser_defaults_and_flags(self):
        self.assertIn('CDP_PORT_DEFAULT = "9333"', self.browser,
                      "studio-browser 默认 CDP 端口应是 9333")
        self.assertIn('"--remote-debugging-address=127.0.0.1"', self.browser,
                      "CDP 调试地址必须只听 127.0.0.1")
        self.assertIn('"--no-sandbox"', self.browser, "启动旗标必须含 --no-sandbox")
        self.assertIn('"--user-data-dir={profile}"', self.browser,
                      "启动旗标应含 --user-data-dir（profile 可配）")

    def test_studio_cdp_same_default_port(self):
        self.assertIn('CDP_PORT_DEFAULT = "9333"', self.cdp,
                      "studio-cdp 默认端口应与 studio-browser 同为 9333")


if __name__ == "__main__":
    unittest.main(verbosity=2)
