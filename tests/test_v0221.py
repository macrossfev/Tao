#!/usr/bin/env python3
"""v0.22.1 单测：去掉内置 QQ／微信（README 三十五；ZT 2026-12-06 人令）.

第 54 班改口径（J 令 2026-12-13：客户端彻底出镜像）：v0.22.1 留作「手动装」入口的
两个启动器 bin/studio-qq、bin/studio-wechat 也整件删——本文件改钉「启动器不存在＋
bin/ 无 qq／wechat 残留引用＋studio-desk 状态不再出微信／QQ 两行」；Dockerfile.deps
无安装段与版本号的钉保持不变。

跑法（容器内或宿主）：python3 tests/test_v0221.py   （标准库 unittest）
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STUDIO_WECHAT = ROOT / "bin" / "studio-wechat"
STUDIO_QQ = ROOT / "bin" / "studio-qq"
STUDIO_DESK = ROOT / "bin" / "studio-desk"
DOCKERFILE = ROOT / "Dockerfile.deps"

# v0.19 曾只为两个客户端补的 5 个运行库（工单点名，apt 列表里不应再有）
REMOVED_APT_PKGS = (
    "libegl1", "libopengl0", "libgcrypt20", "libjack0", "libpulse-mainloop-glib0",
)

# 第 54 班：bin/ 里不许再有的启动器残留引用（/opt 目标、数据目录、共享日志、互相调用）
IM_TOKENS = ("studio-qq", "studio-wechat", "/opt/qq", "/opt/wechat",
             "/app/data/im", "/tmp/studio-im.log")


# ================================================================ ① 版本号

class TestVersions(unittest.TestCase):
    """① 版本号四处相等且为 0.27.0（VERSION／main.py 两处／前端徽标）."""

    def test_four_places_are_0221(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        main_txt = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        places = {
            "VERSION": version,
            # RENAME-2a：接口自述版本走 APP_VERSION＝VERSION
            "FastAPI(version=…)": version if re.search(r'FastAPI\([^)]*version=APP_VERSION', main_txt) else None,
            "health app_version": re.search(r'"app_version":\s*"([^"]+)"', main_txt).group(1),
            "前端徽标": re.search(r"沙箱隔离 v([\d.]+)", html).group(1),
        }
        self.assertEqual(set(places.values()), {"0.29.3"}, places)


# ================================================================ ② Dockerfile.deps

class TestDockerfileNoImSection(unittest.TestCase):
    """② Dockerfile.deps 无 QQ／微信安装段；apt 列表无只为它们补的 5 个运行库."""

    @classmethod
    def setUpClass(cls):
        cls.dockerfile = DOCKERFILE.read_text(encoding="utf-8")

    def test_no_install_block(self):
        for absent in ("/opt/qq", "/opt/wechat", "WeChatLinux_x86_64.deb",
                       "QQ_3.2.36", "dpkg -x",
                       "RUN --mount=type=bind,source=static/installers/linux"):
            self.assertNotIn(absent, self.dockerfile,
                             f"Dockerfile.deps 不应再出现 {absent}")

    def test_no_extra_runtime_packages(self):
        for pkg in REMOVED_APT_PKGS:
            self.assertNotIn(pkg, self.dockerfile,
                             f"apt 列表不应再有 {pkg}（只为 QQ／微信补的库）")

    def test_removal_note_present(self):
        self.assertIn("不再内置", self.dockerfile, "应有一句 v0.22.1 去内置说明")
        self.assertIn("scripts/fetch_linux_clients.py", self.dockerfile,
                      "说明应指到取包脚本")


# ================================================================ ③④ 启动器（第 54 班起＝整件不存在）

class TestLaunchersGone(unittest.TestCase):
    """③④（第 54 班改口径，J 令 2026-12-13）：两个启动器整件删——文件不存在、
    bin/ 全目录无 qq／wechat 残留引用（/opt 目标、数据目录、共享日志、互相调用都算）."""

    def test_launcher_files_gone(self):
        for p in (STUDIO_QQ, STUDIO_WECHAT):
            self.assertFalse(p.exists(), f"{p.name} 应已整件删（第 54 班）")

    def test_bin_tree_has_no_im_references(self):
        hits = []
        for p in sorted((ROOT / "bin").iterdir()):
            if not p.is_file():
                continue
            src = p.read_text(encoding="utf-8", errors="replace").lower()
            for token in IM_TOKENS:
                if token in src:
                    hits.append(f"{p.name}: {token}")
        self.assertEqual(hits, [],
                         f"bin/ 不应再有 QQ／微信启动器残留引用：{hits}")


# ================================================================ ⑤ studio-desk

def _load_desk_module():
    loader = SourceFileLoader("studio_desk_under_test", str(STUDIO_DESK))
    spec = importlib.util.spec_from_file_location(
        "studio_desk_under_test", str(STUDIO_DESK), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestDeskStatusNoImLines(unittest.TestCase):
    """⑤（第 54 班改口径）：studio-desk status 不再出微信／QQ 两行，整跑回 0."""

    def test_status_lines_have_no_im(self):
        mod = _load_desk_module()
        cwd = tempfile.mkdtemp(prefix="v0221-desk-")
        self.addCleanup(lambda: shutil.rmtree(cwd, ignore_errors=True))
        old_cwd = os.getcwd()
        os.chdir(cwd)
        try:
            lines = mod.status_lines()
        finally:
            os.chdir(old_cwd)
        for ln in lines:
            self.assertNotIn("微信", ln, f"status 不应再出微信行：{lines}")
            self.assertNotIn("QQ", ln, f"status 不应再出 QQ 行：{lines}")
        # 命令行整跑一遍也应回 0 且不带这两行
        r = subprocess.run([sys.executable, str(STUDIO_DESK), "status"],
                           capture_output=True, text=True, timeout=60, cwd=cwd)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("微信", r.stdout)
        self.assertNotIn("QQ", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
