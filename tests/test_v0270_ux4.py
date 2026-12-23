#!/usr/bin/env python3
"""v0.27.0 T-UX-4 班单测（J 真机反馈第 4 件）：关 WSL2 interop／Windows PATH 透传＋席位 DISPLAY=:99 兜底。

背景：J 让系统在屏幕上仿人工打开百度，结果网页开在了外部 Windows——interop 开着＋Windows PATH
挂进 Linux，席位里 browser／xdg-open 穿透到宿主；且席位环境可能没设 DISPLAY=:99。

V1  scripts/wsl_start.sh：WANT_CONF 加 [interop] enabled=false / appendWindowsPath=false（幂等补写不变）。
V2  windows-wsl/core.go：WSLConfText() 与 BuildWslWriteConfArgs() 同语义（安装器写 /etc/wsl.conf 的两处）。
V3  scripts/claude_seat.sh：席位兜底 export DISPLAY="${DISPLAY:-:99}"（entrypoint 已有 :99 export，钉住不丢）。
V4  frontend/index.html：缓存参数递推 ?v=0.27.0-ux4 ×3；app.js pack.extra_css 同版。

纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0270_ux53 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_ux4.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestUX4WslConfInteropOff(unittest.TestCase):
    """V1/V2：/etc/wsl.conf 出厂内容（启动器补写＋安装器写入）都带 interop 关闭段。"""

    def setUp(self):
        self.start_sh = _read("scripts/wsl_start.sh")
        self.core = _read("windows-wsl/core.go")

    def test_wsl_start_want_conf_has_interop_off(self):
        self.assertIn("[automount]", self.start_sh)
        self.assertIn("[interop]", self.start_sh)
        self.assertIn("appendWindowsPath = false", self.start_sh)
        # 幂等判等还在（内容一致就不动）
        self.assertIn('!= "$WANT_CONF"', self.start_sh)

    def test_go_wslconf_text_has_interop_off(self):
        self.assertIn('"[automount]\\nenabled = false\\n\\n[interop]\\nenabled = false\\nappendWindowsPath = false\\n"', self.core)

    def test_go_write_conf_args_has_interop_off(self):
        # BuildWslWriteConfArgs 的 printf：Go 源码里是 \\n（两字符），单引号是裸的
        self.assertIn('printf \'[automount]\\\\nenabled = false\\\\n\\\\n[interop]\\\\nenabled = false\\\\nappendWindowsPath = false\\\\n\' > /etc/wsl.conf', self.core)


class TestUX4SeatDisplay(unittest.TestCase):
    """V3：席位 DISPLAY=:99（tao_seat 兜底＋entrypoint 既有 export 钉住）。"""

    def test_claude_seat_display_fallback(self):
        text = _read("scripts/tao_seat.sh")
        self.assertIn('export DISPLAY="${DISPLAY:-:99}"', text)

    def test_entrypoint_display_export(self):
        text = _read("scripts/entrypoint.sh")
        self.assertIn('export DISPLAY=":${STUDIO_DESKTOP_DISPLAY:-99}"', text)


class TestUX4CacheVersion(unittest.TestCase):
    def test_index_cache_params_ux4(self):
        html = _read("frontend/index.html")
        self.assertEqual(html.count("?v=0.29.3-ux20-r7-hit"), 1)   # styles.css 在 uibase1（UI-BASE-2 旧→新：app.js 升 devtao7）
        self.assertEqual(html.count("?v=0.29.3-rename3"), 1)   # RENAME-3a：app.js＋ansi.js 都带 rename3   # app.js 在 rename3（UI-BASE-2 打回补做再升；旧 devtao7）
        self.assertEqual(html.count("?v=0.29.3-ux20-r5-seat"), 1)   # ENG-3：app.js 升 eng3（旧 anchor1；ansi.js 仍在 rename3）
        self.assertEqual(html.count("?v=0.29.3-ux4"), 1)   # screen.js 本班未动，仍在 ux4
        app = _read("frontend/app.js")
        self.assertIn("pack.extra_css + '?v=0.29.3-uibase1'", app)   # UI-BASE-1：extra.css 链接参数随版（旧 '0.28.0-ux4'）


if __name__ == "__main__":
    unittest.main()
