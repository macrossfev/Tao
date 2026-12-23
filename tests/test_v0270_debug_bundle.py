#!/usr/bin/env python3
"""v0.27.0 单测：诊断日志导出（T-RUST-6 班，2026-12-13）.

三件事：
① 脱敏强底线：sanitize_debug_text 对 API Key（sk-）/ Bearer / 键值形状
  （api_key/token/secret/password/口令/密码/密钥/authorization）/ 环境变量形状
  （ANTHROPIC_*_TOKEN=）一律替换占位；正常文本与已脱敏文本不误伤；
② 路由钉：GET /api/debug/bundle 存在、纯文本附件（Content-Disposition attachment、
  text/plain）、全文必过 sanitize_debug_text（源码级断言：Response(content=body) 的
  body 来自 sanitize_debug_text）；
③ 前端钉：设置 → 关于页有「导出诊断日志」按钮，点击走 /api/debug/bundle 下载。

跑法（容器内或宿主）：python3 -I -B tests/test_v0270_debug_bundle.py   （标准库 unittest）
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import main as studio_main  # noqa: E402

MAIN_PY = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
INDEX_HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
APP_JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
EXPORT_TAO_SH = (ROOT / "scripts" / "export_windows_wsl_tao.sh").read_text(encoding="utf-8")

sanitize = studio_main.sanitize_debug_text


class SanitizeStrong(unittest.TestCase):
    """① 脱敏强底线：宁可多脱不漏脱。"""

    def test_sk_key(self):
        self.assertNotIn("sk-abc123XYZ_def456", sanitize("key=sk-abc123XYZ_def456"))
        self.assertIn("<sk-key 已脱敏>", sanitize("key=sk-abc123XYZ_def456"))

    def test_bearer(self):
        out = sanitize("Authorization: Bearer abc123.def-456_ghi")
        self.assertNotIn("abc123.def-456_ghi", out)
        self.assertIn("<已脱敏>", out)
        # 裸 Bearer（无前缀键名）也要脱
        out2 = sanitize("Bearer zzz-token-value-9")
        self.assertNotIn("zzz-token-value-9", out2)

    def test_kv_shapes(self):
        cases = [
            '{"api_key": "verysecret123"}',
            "token=verysecret123",
            "SECRET: verysecret123",
            "password=verysecret123",
            "口令=verysecret123",
            "密码: verysecret123",
            "密钥=verysecret123",
            'authorization": "Bearer xyz"',
        ]
        for c in cases:
            out = sanitize(c)
            self.assertNotIn("verysecret123", out, f"泄漏: {c} -> {out}")
            self.assertIn("<已脱敏>", out)

    def test_env_shapes(self):
        out = sanitize("export ANTHROPIC_AUTH_TOKEN=super-secret-token-value")
        self.assertNotIn("super-secret-token-value", out)
        out = sanitize("ANTHROPIC_API_KEY=sk-ant-987654321abcdef")
        self.assertNotIn("987654321abcdef", out)

    def test_normal_text_untouched(self):
        normal = "2026-12-13 16:40 唤醒超时（45s，agent_status=unknown）；请稍后重试\npane w1:p2 正常输出"
        self.assertEqual(sanitize(normal), normal)
        # 占位符本身不被二次改写
        once = sanitize("token=<已脱敏>")
        self.assertIn("<已脱敏>", once)

    def test_multiline_and_empty(self):
        self.assertEqual(sanitize(""), "")
        blob = "log line 1\napi_key=leak-value-123\nlog line 3"
        out = sanitize(blob)
        self.assertNotIn("leak-value-123", out)
        self.assertIn("log line 1", out)
        self.assertIn("log line 3", out)


class RoutePins(unittest.TestCase):
    """② 路由与实现钉。"""

    def test_route_exists(self):
        self.assertIn('@app.get("/api/debug/bundle")', MAIN_PY)

    def test_plain_text_attachment(self):
        self.assertIn('media_type="text/plain; charset=utf-8"', MAIN_PY)
        self.assertIn('Content-Disposition', MAIN_PY)
        self.assertIn('attachment', MAIN_PY)

    def test_body_goes_through_sanitize(self):
        # 出口唯一：Response 的 body 必须来自 sanitize_debug_text 的返回
        self.assertIn("body = sanitize_debug_text(", MAIN_PY)
        self.assertLess(
            MAIN_PY.index("body = sanitize_debug_text("),
            MAIN_PY.index("content=body"),
            "sanitize 必须发生在 Response(content=body) 之前",
        )

    def test_summary_sections_present(self):
        for needle in ("studio-wsl.log", "席位快照", "各 pane 画面", "STUDIO_ENGINE", "app_version"):
            self.assertIn(needle, MAIN_PY, f"诊断包应含 {needle} 段")
        self.assertIn("lines[-500:]", MAIN_PY, "日志取最近 500 行")
        self.assertIn("lines=20", MAIN_PY, "pane 画面取末 20 行")


class FrontendPins(unittest.TestCase):
    """③ 前端钉：设置 → 关于 → 一键下载。"""

    def test_about_page_button(self):
        self.assertIn('id="ui-debug-bundle"', INDEX_HTML)
        self.assertIn("导出诊断日志", INDEX_HTML)
        # 按钮在「关于」分页 DOM 内（about pane 在 wizard-again 之后出现）
        self.assertLess(INDEX_HTML.index('id="ui-wizard-again"'),
                        INDEX_HTML.index('id="ui-debug-bundle"'),
                        "诊断按钮应挂在关于页内")

    def test_js_binding_downloads_bundle(self):
        self.assertIn("ui-debug-bundle", APP_JS)
        self.assertIn("/api/debug/bundle", APP_JS)
        # 真下载语义：a.href 指向接口并触发 click
        self.assertLess(APP_JS.index("a.href = '/api/debug/bundle'"),
                        APP_JS.index("a.click()"))


class BundleScriptPins(unittest.TestCase):
    """打包钉：tao 包附带桌面映射 bat 并纳入 SHA256SUMS。"""

    def test_tao_export_ships_bat(self):
        self.assertIn("映射工作文件夹到桌面.bat", EXPORT_TAO_SH)
        # bat 进包内 SHA256SUMS 校验清单（sha256sum 行里点名）
        self.assertIn('sha256sum "${ROOTFS_REL}" "prereq/${MSI_NAME}" "映射工作文件夹到桌面.bat"',
                      EXPORT_TAO_SH)
        self.assertTrue((ROOT / "windows-wsl" / "映射工作文件夹到桌面.bat").is_file())

    def test_mklink_first_fallback_lnk(self):
        main_go = (ROOT / "windows-wsl" / "main_windows.go").read_text(encoding="utf-8")
        self.assertIn("mklink /D", main_go)
        self.assertIn("FolderLinkName", main_go)
        # 卸载清理两种形态（RENAME-3c 同步钉值：卸载改为扫新旧两个桌面入口名字清单
        # 一并删——.lnk 与真目录链接两种形态都清；名字清单本体钉在 core.go）
        self.assertIn("OwnDesktopEntryNames", main_go)
        self.assertIn("LegacyDesktopEntryNames", main_go)
        core_go = (ROOT / "windows-wsl" / "core.go").read_text(encoding="utf-8")
        self.assertIn("FolderShortcutName", core_go)
        self.assertIn("FolderLinkName", core_go)


if __name__ == "__main__":
    unittest.main(verbosity=2)
