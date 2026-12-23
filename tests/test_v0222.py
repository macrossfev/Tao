#!/usr/bin/env python3
"""v0.22.2 单测：Docker／WSL 前置件打进 Windows 包（README 三十六；ZT 2026-12-06 人令）.

纪律（同 test_v0190／test_v0220／test_v0221）：
- 只读仓库源码做静态对账，不下载、不执行任何安装包，不依赖容器；
- 前置件三处真源对账：windows/prereq/manifest.json ↔ windows/studio.ps1 常量
  ↔ scripts/fetch_prereq.sh 钉死的字节数／sha256，两两不许漂移。

跑法（容器内或宿主）：python3 tests/test_v0222.py   （标准库 unittest）
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VERSION = ROOT / "VERSION"
MAIN_PY = ROOT / "backend" / "main.py"
INDEX_HTML = ROOT / "frontend" / "index.html"
MANIFEST = ROOT / "windows" / "prereq" / "manifest.json"
STUDIO_PS1 = ROOT / "windows" / "studio.ps1"
FETCH_PREREQ = ROOT / "scripts" / "fetch_prereq.sh"
EXPORT_SH = ROOT / "scripts" / "export_windows.sh"


def _load_manifest() -> list:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _manifest_by_id(items: list) -> dict:
    return {item["id"]: item for item in items}


def _ps1_constant(ps1_txt: str, name: str) -> str:
    m = re.search(r'\$%s\s*=\s*"([^"]+)"' % re.escape(name), ps1_txt)
    assert m, f"studio.ps1 里找不到常量 ${name}"
    return m.group(1)


def _sh_pin(sh_txt: str, var: str) -> str:
    m = re.search(r'^%s=(?:"([^"]+)"|(\d+))\s*$' % var, sh_txt, re.M)
    assert m, f"fetch_prereq.sh 里找不到钉死值 {var}"
    return m.group(1) if m.group(1) is not None else m.group(2)


# ================================================================ ① 版本号

class TestVersions(unittest.TestCase):
    """① 版本号四处相等且为 0.27.0（VERSION／main.py 两处／前端徽标）."""

    def test_four_places_are_0222(self):
        version = (VERSION).read_text(encoding="utf-8").strip()
        main_txt = MAIN_PY.read_text(encoding="utf-8")
        html = INDEX_HTML.read_text(encoding="utf-8")
        places = {
            "VERSION": version,
            # RENAME-2a：接口自述版本改读 APP_VERSION（＝VERSION 文件），值仍钉 0.27.0 口径
            "FastAPI(version=…)": (VERSION).read_text(encoding="utf-8").strip()
                if re.search(r'FastAPI\([^)]*version=APP_VERSION', main_txt) else None,
            "health app_version": re.search(r'"app_version":\s*"([^"]+)"', main_txt).group(1),
            "前端徽标": re.search(r"沙箱隔离 v([\d.]+)", html).group(1),
        }
        self.assertEqual(set(places.values()), {"0.29.3"}, places)


# ================================================================ ② 文件名对账

class TestPrereqFilenamesMatchStudio(unittest.TestCase):
    """② manifest.json 两项的 filename 与 studio.ps1 的 $WslMsiName／$DockerInstallerName 逐字一致."""

    def test_filenames_match_ps1_constants(self):
        ps1 = STUDIO_PS1.read_text(encoding="utf-8")
        items = _manifest_by_id(_load_manifest())
        self.assertEqual(
            items["wsl"]["filename"],
            _ps1_constant(ps1, "WslMsiName"),
            "WSL 文件名：manifest.json 与 studio.ps1 $WslMsiName 不一致",
        )
        self.assertEqual(
            items["docker"]["filename"],
            _ps1_constant(ps1, "DockerInstallerName"),
            "Docker 文件名：manifest.json 与 studio.ps1 $DockerInstallerName 不一致",
        )


# ================================================================ ③ 字节数／sha256 对账

class TestPrereqPinsMatchFetchScript(unittest.TestCase):
    """③ manifest.json 两项的 size／sha256 与 fetch_prereq.sh 钉死值逐字一致（两处各有一份真值）."""

    def test_sizes_and_sha_match_pins(self):
        sh = FETCH_PREREQ.read_text(encoding="utf-8")
        items = _manifest_by_id(_load_manifest())
        pairs = (
            ("wsl", "WSL_SIZE", "WSL_SHA"),
            ("docker", "DOCKER_SIZE", "DOCKER_SHA"),
        )
        for pid, size_var, sha_var in pairs:
            self.assertEqual(
                str(items[pid]["size"]),
                _sh_pin(sh, size_var),
                f"{pid} 字节数：manifest.json 与 fetch_prereq.sh 的 {size_var} 不一致",
            )
            self.assertEqual(
                items[pid]["sha256"],
                _sh_pin(sh, sha_var),
                f"{pid} sha256：manifest.json 与 fetch_prereq.sh 的 {sha_var} 不一致",
            )


# ================================================================ ④ 组包脚本的前置件步骤

class TestExportScriptPrereqStep(unittest.TestCase):
    """④ export_windows.sh 含「检查前置件安装包」步骤，且写 SHA256SUMS 的段里用 prereq/ 前缀."""

    def test_prereq_check_step_present(self):
        sh = EXPORT_SH.read_text(encoding="utf-8")
        self.assertIn("检查前置件安装包", sh,
                      "export_windows.sh 应有「检查前置件安装包」这一步")

    def test_sha256sums_block_uses_prereq_prefix(self):
        sh = EXPORT_SH.read_text(encoding="utf-8")
        m = re.search(r"#[^\n]*SHA256SUMS 三行.*?> SHA256SUMS\)", sh, re.S)
        self.assertIsNotNone(m, "export_windows.sh 应有「SHA256SUMS 三行」写入段（到 > SHA256SUMS) 止）")
        self.assertIn("prereq/", m.group(0),
                      "写 SHA256SUMS 的段里应出现 prereq/ 前缀（相对路径 prereq/<文件名>）")


# ================================================================ ⑤ 安装登记判定与修法（2026-12-09 排障；第 46 班 W1）

class TestDockerDesktopState(unittest.TestCase):
    """⑤ studio.ps1：判「Docker Desktop 装没装」的新函数 Get-DockerDesktopState（四现场、两处登记、
    登记修法、start 路提示、per-user 指路）在位；旧的只看 exe 的 Test-DockerDesktopInstalled 已不在；
    使用说明.txt 常见问题有第 12 条."""

    def test_state_function_and_evidence(self):
        src = STUDIO_PS1.read_text(encoding="utf-8")
        self.assertIn("function Get-DockerDesktopState", src)
        for needle in (
            "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Docker Desktop",
            "SOFTWARE\\Docker Inc.\\Docker Desktop",
            "InstallLocation",
            "AppPath",
            "resources\\com.docker.backend.exe",
            "Programs\\DockerDesktop",
        ):
            self.assertIn(needle, src, needle)

    def test_repair_uses_reg_add_then_query(self):
        src = STUDIO_PS1.read_text(encoding="utf-8")
        self.assertIn("function Repair-DockerDesktopRegistration", src)
        self.assertIn("reg add", src)
        self.assertIn("/v AppPath /t REG_SZ", src)
        self.assertIn("reg query", src)

    def test_start_path_hint_and_per_user_hint(self):
        src = STUDIO_PS1.read_text(encoding="utf-8")
        self.assertIn("请以管理员身份运行一次 install.bat", src)
        self.assertIn("设置 → 应用", src)

    def test_old_exe_only_check_gone(self):
        src = STUDIO_PS1.read_text(encoding="utf-8")
        self.assertNotIn("Test-DockerDesktopInstalled", src)

    def test_usage_txt_faq_12(self):
        txt = (ROOT / "windows" / "使用说明.txt").read_text(encoding="utf-8")
        self.assertIn("getting backend binary path", txt)
        self.assertIn("双击一次 install.bat（弹出权限确认就点「是」）", txt)
        self.assertNotIn("以管理员身份双击", txt)
        self.assertIn("%LOCALAPPDATA%\\Docker\\log\\host\\Docker Desktop.exe.log", txt)

    def test_elevated_opening_lines(self):
        src = STUDIO_PS1.read_text(encoding="utf-8")
        self.assertIn("param([string]$Opening)", src)
        self.assertIn(
            "这台电脑还没有安装 Docker。安装包里自带了所需的 Docker Desktop 和 WSL，接下来自动安装。", src)
        self.assertIn("Docker Desktop 的安装登记坏了，需要管理员权限修一下", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
