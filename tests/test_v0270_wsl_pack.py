#!/usr/bin/env python3
"""v0.27.0 Windows 纯 WSL2 一体化版单测（W-WSL-1 班；README 四十.34.2/34.4）。

P1  entrypoint.sh env 兜底块：PATH 补 /app/bin（已含不重复）、LANG/TZ 仅未设置时给默认、
    位置在 set -euo pipefail 之后；不碰 STUDIO_AUTH_REQUIRED（WSL 包装层显式传 0）；
P2  scripts/wsl_start.sh：显式四项 env（STUDIO_AUTH_REQUIRED=0／TZ／LANG／PATH=/app/bin）、
    /etc/wsl.conf automount=false 幂等补写、单实例防重入（8410 就绪短路＋锁目录＋锁主死亡接管）、
    setsid+nohup 后台拉起 entrypoint.sh、日志 /tmp/studio-wsl.log；
P3  scripts/export_windows_wsl.sh：docker create+export｜gzip -1、GOOS=windows 交叉编译三 exe、
    只拷 wsl msi 不拷 Docker Desktop、组包路径 dist/Tao-windows-wsl-legacy-<VERSION>、
    SHA256SUMS、探针容器清理；
P4  windows-wsl/ 结构：go.mod、core.go（发行版名/健康端点/wsl_start.sh 常量与 VerifyPackage）、
    core_test.go、main_windows.go（无黑框子进程与 MessageBox）、使用说明源带 __VERSION__。

纪律：纯文本断言（shell 脚本当文本读、不执行；不跑 docker、不跑 go），沿 test_v0152 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_wsl_pack.py   （标准库 unittest）
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class TestEntrypointEnvFallback(unittest.TestCase):
    def setUp(self):
        self.text = _read("scripts/entrypoint.sh")

    def test_path_fallback_adds_app_bin_only_when_missing(self):
        self.assertIn('case ":${PATH:-}:"', self.text)
        self.assertIn('*) export PATH="/app/bin:${PATH:-', self.text)
        self.assertNotIn('export PATH="/app/bin:${PATH', self.text.replace(
            '*) export PATH="/app/bin:${PATH:-', ""))

    def test_lang_tz_defaults_do_not_override(self):
        self.assertIn('export LANG="${LANG:-C.UTF-8}"', self.text)
        self.assertIn('export TZ="${TZ:-Asia/Shanghai}"', self.text)

    def test_fallback_after_set_euo_pipefail_before_home(self):
        i_set = self.text.index("set -euo pipefail")
        i_case = self.text.index('case ":${PATH:-}:"')
        i_home = self.text.index("export HOME=/tmp/herdr-sandbox-home")
        self.assertLess(i_set, i_case)
        self.assertLess(i_case, i_home)

    def test_no_studio_auth_required_write(self):
        # README 四十.34.2.1：entrypoint 兜底不碰 STUDIO_AUTH_REQUIRED（包装层显式传 0）
        # ——钉「不赋值」：兜底块与正文都不得出现 STUDIO_AUTH_REQUIRED= 赋值形式
        self.assertNotIn("STUDIO_AUTH_REQUIRED=", self.text)


class TestWslStart(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "scripts" / "wsl_start.sh"
        self.text = self.path.read_text(encoding="utf-8")

    def test_file_executable_with_shebang(self):
        self.assertTrue(self.path.exists())
        self.assertTrue(self.text.startswith("#!"))
        self.assertTrue(os.access(self.path, os.X_OK), "wsl_start.sh 应有可执行位")

    def test_explicit_env(self):
        self.assertIn("export STUDIO_AUTH_REQUIRED=0", self.text)
        self.assertIn("export TZ=Asia/Shanghai", self.text)
        self.assertIn("export LANG=C.UTF-8", self.text)
        self.assertIn('export PATH="/app/bin:$PATH"', self.text)

    def test_wsl_conf_automount_off_idempotent(self):
        self.assertIn('WSL_CONF=/etc/wsl.conf', self.text)
        self.assertIn("[automount]", self.text)
        self.assertIn("enabled = false", self.text)
        # 幂等：内容一致就重写前有判等（cat 比对 WANT_CONF）
        self.assertIn('!= "$WANT_CONF"', self.text)

    def test_single_instance_guard(self):
        self.assertIn("127.0.0.1:8410/api/health", self.text)
        self.assertIn("/tmp/studio-wsl.lock", self.text)
        self.assertIn('mkdir "$LOCK"', self.text)
        # 锁主死亡接管
        self.assertIn("kill -0", self.text)

    def test_background_launch_with_log(self):
        self.assertIn("setsid nohup bash /app/scripts/entrypoint.sh", self.text)
        self.assertIn("/tmp/studio-wsl.log", self.text)


class TestExportScript(unittest.TestCase):
    def setUp(self):
        self.text = _read("scripts/export_windows_wsl.sh")

    def test_cross_compile_four_exes(self):
        self.assertIn("GOOS=windows GOARCH=amd64", self.text)
        self.assertIn("-H windowsgui", self.text)
        self.assertIn('"${PRODUCT_EXE_PREFIX}-安装.exe"', self.text)
        self.assertIn('"${PRODUCT_EXE_PREFIX}.exe"', self.text)
        self.assertIn('"${PRODUCT_EXE_PREFIX}-停止.exe"', self.text)
        self.assertIn('"${PRODUCT_EXE_PREFIX}-卸载.exe"', self.text)

    def test_rootfs_export_and_cleanup(self):
        self.assertIn("docker create --name", self.text)
        self.assertIn("docker export", self.text)
        self.assertIn("gzip -1", self.text)
        self.assertIn("docker rm -f", self.text)

    def test_only_wsl_msi_no_docker_desktop(self):
        self.assertIn("prereq/wsl.3.0.5.0.x64.msi", self.text)
        # Docker Desktop 安装包文件名只允许出现在「守卫」行里（if 注释/die），不得被拷贝进包
        bad = [ln for ln in self.text.splitlines()
               if "Docker Desktop Installer.exe" in ln
               and not ln.strip().startswith(("if ", "#", "die"))]
        self.assertEqual(bad, [], f"这些行动了 Docker Desktop 安装包：{bad}")

    def test_package_layout(self):
        self.assertIn("dist/${PKG_NAME}", self.text)
        # RENAME-2a：包名改从真源取（README 四十二.5）；值钉在 product.json
        self.assertIn('PKG_NAME="${PRODUCT_DIST_DIR_LEGACY_WSL}-${VERSION}"', self.text)
        import json as _json
        self.assertEqual(_json.loads((ROOT / "product.json").read_text(encoding="utf-8"))["dist_dir_legacy_wsl"],
                         "Tao-windows-wsl-legacy", "product.json.dist_dir_legacy_wsl 应为新值（RENAME-2b 已改）")
        self.assertIn("SHA256SUMS", self.text)

    def test_version_shape_guard(self):
        self.assertIn("^[0-9]+\\.[0-9]+\\.[0-9]+$", self.text)


class TestWindowsWslProject(unittest.TestCase):
    def test_project_files_exist(self):
        for rel in ["windows-wsl/go.mod", "windows-wsl/core.go",
                    "windows-wsl/core_test.go", "windows-wsl/main_windows.go",
                    "windows-wsl/使用说明.txt"]:
            self.assertTrue((ROOT / rel).exists(), f"缺 {rel}")

    def test_core_constants(self):
        text = _read("windows-wsl/core.go")
        # RENAME-2a：名字常量改由 product.json 生成（core_names.go，勿手改）；core.go 引用常量
        # （RENAME-3c：GO_MAP 加 6 个 Legacy* 常量后生成宽度变大，钉值改按新生成宽度的原文）
        self.assertIn('DistroName               = "tao"',
                      _read("windows-wsl/core_names.go"), "core_names.go 应有 DistroName 新值")
        self.assertNotIn('DistroName   = "tao"', text, "core.go 不得再写死 DistroName 字面量")
        # RENAME-3c 第 0 步把 core.go 按 gofmt 对齐（原钉值是旧手工对齐，第 0 步纯格式提交已改）
        self.assertIn("HealthURL  = AppURL + \"/api/health\"", text)
        self.assertIn('WSLStartSh = "/app/scripts/wsl_start.sh"', text)
        self.assertIn("func VerifyPackage", text)
        # T-UX-4：出厂 wsl.conf 带 interop=false／appendWindowsPath=false（多行写法）
        self.assertIn('func WSLConfText() string {', text)
        self.assertIn('"[automount]\\nenabled = false\\n\\n[interop]\\nenabled = false\\nappendWindowsPath = false\\n"', text)

    def test_core_mode_dispatch_by_exe_name(self):
        text = _read("windows-wsl/core.go")
        self.assertIn("停止", text)
        self.assertIn("卸载", text)

    def test_main_windows_hidden_process_and_boxes(self):
        text = _read("windows-wsl/main_windows.go")
        self.assertIn("//go:build windows", text)
        self.assertIn("HideWindow", text)
        self.assertIn("MessageBoxW", text)
        self.assertIn("BuildWslImportArgs(", text)
        self.assertIn("--install-prereq", text)

    def test_usage_doc_source_has_version_placeholder(self):
        text = _read("windows-wsl/使用说明.txt")
        self.assertIn("__VERSION__", text)


class TestWSL2GuardRails(unittest.TestCase):
    """W-WSL-2 排障快修兜底钉死（J 真机「双击无反应」案；README 四十.34）。"""

    def setUp(self):
        self.main = _read("windows-wsl/main_windows.go")
        self.log = _read("windows-wsl/log_windows.go")
        self.status = _read("windows-wsl/status_windows.go")

    def test_log_files_exist(self):
        self.assertTrue((ROOT / "windows-wsl" / "log_windows.go").exists())
        self.assertTrue((ROOT / "windows-wsl" / "status_windows.go").exists())

    def test_log_opens_first_and_panic_guard(self):
        i_open = self.main.index("openLog(exeDir)")
        i_logf = self.main.index("logf(\"=== \"+DisplayName+\" 启动 ===")
        self.assertLess(i_open, i_logf, "main 必须先开日志再打启动行")
        self.assertIn("defer panicRecover()", self.main)

    def test_log_fallback_candidates(self):
        self.assertIn('LogPath(os.Getenv("LOCALAPPDATA"))', self.log)
        self.assertIn("filepath.Join(exeDir, LogFileName)", self.log)
        # RENAME-2a：回退日志名改从真源常量拼（Slug），值仍钉旧值
        self.assertIn('filepath.Join(t, Slug+"-launcher.log")', self.log)

    def test_error_box_carries_log_path(self):
        self.assertIn('日志文件：" + logPath', self.log)
        self.assertIn("errorBox(", self.main)

    def test_status_window_immediate(self):
        self.assertIn("RegisterClassExW", self.status)
        self.assertIn("CreateWindowExW", self.status)
        self.assertIn("SetWindowTextW", self.status)
        self.assertIn("<-ready", self.status)  # 窗建好才回主流程（毫秒级可见）

    def test_all_child_procs_have_timeout(self):
        self.assertIn("exec.CommandContext", self.main)
        self.assertIn("context.WithTimeout", self.main)
        self.assertIn("timeoutImport", self.main)
        self.assertIn("timeoutInstall", self.main)
        self.assertIn("timeoutProbe", self.main)

    def test_single_instance_mutex(self):
        self.assertIn("CreateMutexW", self.main)
        self.assertIn("acquireSingleInstance", self.main)

    def test_status_steps_used_in_run_main(self):
        self.assertIn("StepCheckEnv", self.main)
        self.assertIn("StepVerify", self.main)
        self.assertIn("StepImport", self.main)
        self.assertIn("StepStartSrv", self.main)


class TestWSL3Split(unittest.TestCase):
    """W-WSL-3 拆分钉死（J 真机「反复提示部署」死循环案；README 四十.34）。"""

    def setUp(self):
        self.core = _read("windows-wsl/core.go")
        self.main = _read("windows-wsl/main_windows.go")
        self.export = _read("scripts/export_windows_wsl.sh")
        self.usage = _read("windows-wsl/使用说明.txt")

    def test_probe_args_bypass_wsl_l_parsing(self):
        self.assertIn("func BuildWslProbeArgs", self.core)
        self.assertIn('"test", "-f", WSLStartSh', self.core)
        self.assertIn("func distroProbe", self.main)
        self.assertIn("BuildWslProbeArgs()", self.main)
        # 死循环根因修复：不再用 wsl -l 系文本解析判部署
        self.assertNotIn('"--list"', self.main)

    def test_import_reverify_no_false_success(self):
        self.assertIn("导入后探针未通过", self.main)
        self.assertIn("部署确认成功", self.main)

    def test_four_exes_roles(self):
        self.assertIn("${PRODUCT_EXE_PREFIX}-安装.exe", self.export)
        self.assertIn("ModeInstall", self.core)
        for w in ["runInstall", "runLaunch"]:
            self.assertIn(w, self.main)
        self.assertIn("尚未完成部署", self.main)
        self.assertIn('部署与检查完成！请双击 "+ExePrefix+".exe 启动', self.main)
        # 快捷方式指向启动器（安装 exe 不再指向自己）
        self.assertIn("LauncherExeName", self.core)
        self.assertIn("LauncherExeName", self.main)

    def test_usage_two_steps(self):
        self.assertIn("Tao工作台-安装.exe", self.usage)
        self.assertIn("两步走", self.usage)
        self.assertIn("__VERSION__", self.usage)


if __name__ == "__main__":
    unittest.main()
