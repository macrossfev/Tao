#!/usr/bin/env python3
"""v0.23.0 单测：接入 API 在前、飞书与保险箱在后（README 三十七；ZT 2026-12-07 人令）.

纪律（同 test_v0190／test_v0220／test_v0221／test_v0222）：
- 只读仓库源码做静态断言，不下载、不执行任何安装包，不依赖容器；
- 前端不再自动弹飞书／保险箱向导（maybeAutoVaultWizard 删除）；
- 向导与文案改为「飞书与保险箱、可以以后再配」；后端 409 拦截改为放行落临时文件。

跑法（容器内或宿主）：python3 tests/test_v0230.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

APP_JS = ROOT / "frontend" / "app.js"
INDEX_HTML = ROOT / "frontend" / "index.html"
MANUAL_TXT = ROOT / "windows" / "使用说明.txt"
MAIN_PY = ROOT / "backend" / "main.py"


class TestFrontendNoAutoWizard(unittest.TestCase):
    """① app.js 不再自动弹飞书／保险箱向导."""

    def test_no_auto_vault_wizard(self):
        txt = APP_JS.read_text(encoding="utf-8")
        self.assertNotIn("maybeAutoVaultWizard", txt)


class TestWizardTextOptionalFeishu(unittest.TestCase):
    """② app.js：飞书可选文案与 vaultSetupDoneText."""

    def test_optional_feishu_and_done_text(self):
        txt = APP_JS.read_text(encoding="utf-8")
        self.assertIn("要填就都填", txt)
        self.assertIn("vaultSetupDoneText", txt)


class TestIndexHtmlWizardRenamed(unittest.TestCase):
    """③ index.html：按钮与标题改「飞书与保险箱」，不再有「🔑 首次设置」."""

    def test_button_and_title_renamed(self):
        txt = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn("🔑 飞书与保险箱", txt)
        self.assertNotIn("🔑 首次设置", txt)


class TestManualTxtLauncherFirst(unittest.TestCase):
    """④ 使用说明.txt：三节讲「可以以后再配」，不再有「🔑 首次设置」."""

    def test_manual_launcher_first(self):
        txt = MANUAL_TXT.read_text(encoding="utf-8")
        self.assertIn("可以以后再配", txt)
        self.assertNotIn("🔑 首次设置", txt)


class TestMainPyAllowsUnconfiguredSave(unittest.TestCase):
    """⑤ main.py：409 拦截句删除，改为上锁才拦（audit llm.save_fail）."""

    def test_unconfigured_save_allowed(self):
        txt = MAIN_PY.read_text(encoding="utf-8")
        self.assertNotIn("保险箱未配置（先完成首次设置）", txt)
        self.assertIn("llm.save_fail", txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
