//go:build windows

// main_windows.go — Windows 原生无黑框一体化程序（README 四十.34.2.2）。
// 纯标准库＋Win32 syscall（user32/shell32/kernel32），零 CGO、零第三方依赖；交叉编译：
//   GOOS=windows GOARCH=amd64 go build -trimpath -ldflags "-s -w -H windowsgui -X main.buildMode=<mode>"
// 同一码基产出四个 exe（改名＋注入模式换行为；W-WSL-3 按 J 令拆分职责）：
//   Tao工作台-安装.exe＝部署与环境检查（探针 WSL2/发行版、import＋复验、建快捷方式）；
//   Tao工作台.exe＝纯启动（health→探针→wsl_start.sh→浏览器 --app；绝不做 msi/dism/import）；
//   Tao工作台-停止.exe、Tao工作台-卸载.exe＝保持既有功能。
// 旗标 --install / --stop / --uninstall 同样可用。
// W-WSL-2 排障快修（J 真机「双击无反应」案）四大兜底：
//   ① main 第一行开全程日志（launcher.log），每步命令/退出码/输出/耗时全落盘；
//   ② 双击后立刻弹原生状态窗（status_windows.go），逐步刷新，消灭「点了像没反应」；
//   ③ 任何失败必弹中文报错框（带日志路径），子进程全部带超时，绝不永久静默挂死；
//   ④ panic 用 recover 捕获写日志弹框；启动器单实例互斥体防重复双击。

package main

import (
	"context"
	"encoding/base64"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

// 构建期注入的默认模式（-X main.buildMode=stop|uninstall；空＝main）。
var buildMode string

// ---------------- Win32（user32 / shell32 / kernel32，纯 syscall） ----------------

var (
	modUser32       = syscall.NewLazyDLL("user32.dll")
	procMsgBox      = modUser32.NewProc("MessageBoxW")
	modShell32      = syscall.NewLazyDLL("shell32.dll")
	procShellEx     = modShell32.NewProc("ShellExecuteW")
	procIsAdmin     = modShell32.NewProc("IsUserAnAdmin")
	modKernel32     = syscall.NewLazyDLL("kernel32.dll")
	procGetMod      = modKernel32.NewProc("GetModuleHandleW")
	procCreateMutex = modKernel32.NewProc("CreateMutexW")
	procCloseHandle = modKernel32.NewProc("CloseHandle")
)

const (
	mbOK       = 0x00000000
	mbYesNo    = 0x00000004
	mbIconErr  = 0x00000010
	mbIconInfo = 0x00000040
	mbIconWarn = 0x00000030
	idYes      = 6
	// CREATE_NO_WINDOW：子进程（wsl.exe／msiexec／dism 等）不弹黑框
	createNoWindow   = 0x08000000
	errAlreadyExists = 183

	// 子进程超时口径（防 wsl/dism 服务挂起导致永久静默——「无反应」根因之一）：
	timeoutProbe     = 20 * time.Second // wsl --version / -l / dism 查询 / powershell 取桌面
	timeoutConfigure = 60 * time.Second // wsl 写 wsl.conf / terminate
	timeoutInstall   = 15 * time.Minute // msiexec 静默装 / dism 启用功能
	timeoutImport    = 20 * time.Minute // wsl --import（843MB，慢盘留足）
	timeoutStart     = 60 * time.Second // wsl_start.sh（秒级返回；后台服务不在此等）
)

func utf16Ptr(s string) uintptr {
	p, _ := syscall.UTF16PtrFromString(s)
	return uintptr(unsafe.Pointer(p))
}

func MessageBox(title, text string, flags uintptr) int {
	r, _, _ := procMsgBox.Call(0, utf16Ptr(text), utf16Ptr(title), flags)
	return int(r)
}

func isAdmin() bool {
	r, _, _ := procIsAdmin.Call()
	return r != 0
}

// relaunchElevated：以管理员身份重唤自己（UAC 弹窗），extraArgs 追加到命令行。
func relaunchElevated(extraArgs string) bool {
	exe, err := os.Executable()
	if err != nil {
		logf("WARN: 取 exe 路径失败，提权重唤失败：%v", err)
		return false
	}
	r, _, _ := procShellEx.Call(0, utf16Ptr("runas"), utf16Ptr(exe), utf16Ptr(extraArgs), utf16Ptr(""), 1)
	return r > 32
}

// openURL：交给系统默认打开方式（ShellExecute「open」，默认浏览器回退用）。
func openURL(url string) bool {
	r, _, _ := procShellEx.Call(0, utf16Ptr("open"), utf16Ptr(url), utf16Ptr(""), utf16Ptr(""), 1)
	return r > 32
}

// ---------------- 无黑框子进程（全部带超时＋全程日志） ----------------

func hiddenProcAttr() *syscall.SysProcAttr {
	return &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}
}

// runStep：跑完等退出，回退出码；命令行/退出码/耗时进日志。超时＝杀进程＋报错。
func runStep(timeout time.Duration, exe string, args ...string) (int, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, exe, args...)
	cmd.SysProcAttr = hiddenProcAttr()
	logf("RUN: %s %s", exe, strings.Join(args, " "))
	start := time.Now()
	err := cmd.Run()
	dur := time.Since(start).Round(time.Millisecond)
	if err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			logf("  完成 rc=%d 耗时=%s", ee.ExitCode(), dur)
			return ee.ExitCode(), nil
		}
		logf("  失败 耗时=%s：%v（超时上限 %s）", dur, err, timeout)
		return -1, err
	}
	logf("  完成 rc=0 耗时=%s", dur)
	return 0, nil
}

// runStepCapture：跑完回合并输出与退出码（输出自动去 NUL 进日志）。
func runStepCapture(timeout time.Duration, exe string, args ...string) (string, int, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, exe, args...)
	cmd.SysProcAttr = hiddenProcAttr()
	logf("RUN: %s %s", exe, strings.Join(args, " "))
	start := time.Now()
	out, err := cmd.CombinedOutput()
	dur := time.Since(start).Round(time.Millisecond)
	logOutput(string(out))
	if err == nil {
		logf("  完成 rc=0 耗时=%s", dur)
		return string(out), 0, nil
	}
	if ee, ok := err.(*exec.ExitError); ok {
		logf("  完成 rc=%d 耗时=%s", ee.ExitCode(), dur)
		return string(out), ee.ExitCode(), nil
	}
	logf("  失败 耗时=%s：%v（超时上限 %s）", dur, err, timeout)
	return string(out), -1, err
}

// ---------------- WSL 探测与前置件 ----------------

// wslVersion：wsl --version 输出抓版本号（未装/命令不在/超时回空串）。
func wslVersion() string {
	out, rc, err := runStepCapture(timeoutProbe, "wsl.exe", "--version")
	if err != nil || rc != 0 {
		return ""
	}
	return ParseWSLVersionText(out)
}

// vmpEnabled：Windows「虚拟机平台」是否已启用（dism 查询；中英文输出都认；
// 非管理员可能查不了——查不了按「未知」处理，不当成未启用去反复提权）。
func vmpEnabled() bool {
	out, rc, err := runStepCapture(timeoutProbe, "dism.exe", "/online", "/get-featureinfo", "/featurename:VirtualMachinePlatform")
	if err != nil || rc != 0 {
		return false
	}
	return strings.Contains(out, "Enabled") || strings.Contains(out, "已启用")
}

// installPrereq：静默装随包 WSL msi＋启用虚拟机平台（只在管理员窗口跑）。
// 返回 0＝就绪、3010＝要重启、1＝失败（失败已弹过中文报错框）。
func installPrereq(pkgDir string) int {
	if !VersionAtLeast(wslVersion(), MinWSLVersion) {
		msi := filepath.Join(pkgDir, filepath.FromSlash(MsiRelPath))
		logFile := filepath.Join(os.TempDir(), Slug+"-wsl-install.log")
		rc, err := runStep(timeoutInstall, "msiexec.exe", "/i", msi, "/qn", "/norestart", "/l*v", logFile)
		if err != nil || (rc != 0 && rc != 3010) {
			errorBox("安装失败",
				"安装随包的 WSL 组件失败（返回码 "+strconv.Itoa(rc)+"）。\n安装日志："+logFile)
			return 1
		}
		if rc == 3010 {
			logf("WSL msi 装完要求重启（3010）")
			return 3010
		}
	}
	if !vmpEnabled() {
		rc, err := runStep(timeoutInstall, "dism.exe", "/online", "/enable-feature",
			"/featurename:VirtualMachinePlatform", "/all", "/norestart")
		if err != nil || (rc != 0 && rc != 3010) {
			errorBox("安装失败",
				"启用 Windows「虚拟机平台」失败（返回码 "+strconv.Itoa(rc)+"）。")
			return 1
		}
		if rc == 3010 {
			logf("虚拟机平台启用后要求重启（3010）")
			return 3010
		}
	}
	return 0
}

// ensureWSL：保证 WSL2 可用；不在线权时就提权重唤自己（--install-prereq）。
func ensureWSL(pkgDir string) bool {
	if VersionAtLeast(wslVersion(), MinWSLVersion) {
		return true
	}
	if !isAdmin() {
		logf("WSL 未就绪且非管理员：提权重唤 --install-prereq")
		if relaunchElevated("--install-prereq") {
			infoBox(DisplayName,
				"即将安装底层运行环境（WSL）：请在弹出的授权窗口点「是」，安装在新开的窗口里进行，完成后按那个窗口的提示操作。")
			return false
		}
		errorBox("安装失败",
			"需要管理员权限安装底层运行环境，但授权窗口没有弹出来。请右键本程序选「以管理员身份运行」。")
		return false
	}
	rc := installPrereq(pkgDir)
	if rc == 3010 {
		infoBox("需要重启", "底层运行环境已配置，请重启电脑后再次双击 "+ExePrefix+".exe 继续。")
		return false
	}
	return rc == 0
}

// ---------------- 发行版安装 ----------------

// detectVersion 在 core.go（纯逻辑层，Linux 上也能对着真包跑；INSTALL-1）。

// distroProbe：发行版部署探针（W-WSL-3）——`wsl -d <发行版> -- test -f /app/scripts/wsl_start.sh`
// 以退出码为准，彻底绕开 wsl -l 系输出的 UTF-16/BOM/本地化解析坑（J 真机「反复提示部署」死循环根因：
// wsl.exe 管道输出带 BOM，去 NUL 后 U+FEFF 仍粘在首个 token 上，名称永不相等 → 已部署仍判未部署）。
// 回（是否已部署，探针失败时的原因摘录）。
func distroProbe() (bool, string) {
	out, rc, err := runStepCapture(timeoutProbe, "wsl.exe", BuildWslProbeArgs()...)
	if err == nil && rc == 0 {
		return true, ""
	}
	clean := strings.TrimSpace(strings.ReplaceAll(out, "\x00", ""))
	if len(clean) > 300 {
		clean = clean[:300] + "…"
	}
	if err != nil {
		return false, "探针命令执行失败（" + err.Error() + "）"
	}
	return false, "退出码 " + strconv.Itoa(rc) + (func() string {
		if clean != "" {
			return "，WSL 输出：" + clean
		}
		return ""
	})()
}

// distroInstalled：布尔包装（探针通过＝已部署）。
func distroInstalled() bool {
	ok, _ := distroProbe()
	return ok
}

// legacyDistroPresent：旧发行版探针（RENAME-3c）——退出码口径同 distroProbe。
func legacyDistroPresent() bool {
	_, rc, err := runStepCapture(timeoutProbe, "wsl.exe", BuildWslLegacyProbeArgs()...)
	return err == nil && rc == 0
}

// pathExists：路径在不在（文件／目录／快捷方式／符号链接都算）。
// os.Stat 跟进链接，悬空链接算不在；桌面入口请用 DesktopEntryPresent。
func pathExists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

// detectLegacyEnv：检出旧环境（RENAME-3c：安装器部署前拦下用）——探旧发行版、
// 旧安装目录、桌面三个旧入口，命中项人可读清单经 legacyHitLabels 拼装（可测纯函数）。
func detectLegacyEnv() []string {
	distroFound := legacyDistroPresent()
	legacyDir := ""
	if d := LegacyLocalDir(os.Getenv("LOCALAPPDATA")); d != LegacyLocalDirName && pathExists(d) {
		legacyDir = d
	}
	var desktopHits []string
	if d := desktopDir(); d != "" {
		for _, name := range LegacyDesktopEntryNames() {
			if p := filepath.Join(d, name); pathExists(p) {
				desktopHits = append(desktopHits, p)
			}
		}
	}
	return legacyHitLabels(distroFound, legacyDir, desktopHits)
}

// importDistro：校验通过后 wsl --import 私有发行版（输出进日志，失败弹输出摘录），写
// /etc/wsl.conf 并 terminate 生效，**最后探针复验**——导入完探针不过＝没部署成功，绝不谎报。
func importDistro(pkgDir, version string) bool {
	rootfs := filepath.Join(pkgDir, filepath.FromSlash(RootfsRelPath(version)))
	installDir := LocalInstallDir(os.Getenv("LOCALAPPDATA"))
	if installDir == LocalDirName { // LOCALAPPDATA 为空时 Join 出来只有目录名
		errorBox("部署失败", "找不到用户本地目录（LOCALAPPDATA），无法安装。")
		return false
	}
	if err := os.MkdirAll(installDir, 0755); err != nil {
		errorBox("部署失败", "创建安装目录失败："+err.Error())
		return false
	}
	logf("步骤：wsl --import（rootfs=%s 安装目录=%s）", rootfs, installDir)
	out, rc, err := runStepCapture(timeoutImport, "wsl.exe", BuildWslImportArgs(installDir, rootfs)...)
	if err != nil || rc != 0 {
		clean := strings.TrimSpace(strings.ReplaceAll(out, "\x00", ""))
		if len(clean) > 600 {
			clean = clean[:600] + "…"
		}
		msg := "导入私有沙箱失败（wsl --import 返回码 " + strconv.Itoa(rc) + "）。\n"
		if clean != "" {
			msg += "WSL 输出：" + clean + "\n"
		}
		msg += "请确认安装包完整后重试；若提示发行版已存在，可先运行「" + ExePrefix + "-卸载.exe」。"
		errorBox("部署失败", msg)
		return false
	}
	// 写 /etc/wsl.conf（关 automount，保沙箱隔离）＋ terminate 一次使配置生效
	logf("步骤：写 /etc/wsl.conf 并 terminate 生效")
	if rc, err := runStep(timeoutConfigure, "wsl.exe", BuildWslWriteConfArgs()...); err != nil || rc != 0 {
		logf("WARN: 写 wsl.conf 未成功（rc=%d err=%v）——wsl_start.sh 兜底会再补写", rc, err)
	}
	_, _ = runStep(timeoutConfigure, "wsl.exe", BuildWslTerminateArgs()...)
	// 探针复验：导入完必须真探到 wsl_start.sh 才算部署成功
	ok, reason := distroProbe()
	if !ok {
		logf("导入后探针未通过：%s", reason)
		errorBox("部署失败", "导入命令已完成，但部署探针未通过（"+reason+"）。\n请把日志发给维护者，或先运行「"+ExePrefix+"-卸载.exe」清理后重试。")
		return false
	}
	logf("导入后探针通过：部署确认成功")
	return true
}

// desktopDir：真实桌面目录（PowerShell GetFolderPath 能跟上 OneDrive 重定向；失败回退 %USERPROFILE%\Desktop）。
func desktopDir() string {
	out, rc, err := runStepCapture(timeoutProbe, "powershell.exe", "-NoProfile", "-Command",
		"[Environment]::GetFolderPath('Desktop')")
	if err != nil || rc != 0 {
		logf("WARN: PowerShell 取桌面失败（rc=%d err=%v），回退 USERPROFILE\\Desktop", rc, err)
		if up := os.Getenv("USERPROFILE"); up != "" {
			return filepath.Join(up, "Desktop")
		}
		return ""
	}
	return strings.TrimSpace(out)
}

// ensureShortcut：桌面建「Tao 工作台」快捷方式，指向启动器 Tao工作台.exe（W-WSL-3：安装器建的
// 快捷方式不再指向自己；PowerShell WScript.Shell；失败只记日志不拦截）。
func ensureShortcut(pkgDir string) {
	target := filepath.Join(pkgDir, LauncherExeName)
	if _, err := os.Stat(target); err != nil {
		// 包里没有启动器（异常现场）：回退指到自己，保底可点
		if self, e := os.Executable(); e == nil {
			target = self
		}
	}
	d := desktopDir()
	if d == "" {
		logf("WARN: 取不到桌面目录，跳过快捷方式")
		return
	}
	lnk := filepath.Join(d, ShortcutName)
	ps := fmt.Sprintf(
		`$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');$s.TargetPath='%s';$s.WorkingDirectory='%s';$s.Save()`,
		lnk, target, pkgDir)
	if rc, err := runStep(timeoutProbe, "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps); err != nil || rc != 0 {
		logf("WARN: 建快捷方式未成功（rc=%d err=%v lnk=%s）——不影响使用，可手动建", rc, err, lnk)
	} else {
		logf("桌面快捷方式已就位：%s（指向 %s）", lnk, target)
	}

	// W-WSL-4：桌面直连工作区文件夹（\\wsl.localhost\<发行版>\share）。
	// T-RUST-6（2026-12-13）：优先 mklink /D 真目录链接，无权限回退 .lnk。
	// UX20-4a（2026-12-20）：改走 folder_entry.go 的无损幂等维护——不再先 os.Remove 摘旧
	// 链接（同名用户文件/目录/异目标链接一律保留，同名 .lnk 不认领不覆盖），安装路径与
	// 日常启动共用同一 helper；失败只记日志，不影响安装收尾。
	ensureFolderEntry(d)
	// UX20-4b2：share 打开协议登记（tao-share，HKCU 用户级）——安装成功的两个收尾路径都经
	// ensureShortcut 走到这里，共用同一 helper；启动器不存在则跳过（不回退把安装器当启动器）；
	// 失败只记日志，不影响安装收尾，也不声称网页连接已可用。
	ensureShareProtocolFor(pkgDir)
}

// ensureFolderEntry：桌面「工作文件夹」入口维护（UX20-4a）——安装（ensureShortcut）与日常
// 启动（runLaunch 两成功路径）共用；desktopDir 为空直接返回；任何失败只记日志，不拦启动、
// 不假报成功。目标固定取当前发行版 WorkspaceUNC()，不硬写另一发行版名。
func ensureFolderEntry(d string) {
	if d == "" {
		return
	}
	maintainFolderEntry(d, WorkspaceUNC(), realFolderOps())
}

// realFolderOps：Windows 真平台操作——cmd.exe mklink /D、PowerShell 建/读 .lnk；全部带
// timeoutProbe 超时，单次尝试不重试。路径经 psQuote 集中转义（空格/中文/单引号不破坏参数）。
func realFolderOps() folderOps {
	return folderOps{
		lstat:    os.Lstat,
		readlink: os.Readlink,
		mkLinkDir: func(link, target string) error {
			mk := fmt.Sprintf(`mklink /D "%s" "%s"`, link, target)
			if rc, err := runStep(timeoutProbe, "cmd.exe", "/c", mk); err != nil || rc != 0 {
				return fmt.Errorf("mklink /D rc=%d err=%v", rc, err)
			}
			return nil
		},
		createLnk: func(lnkPath, target string) error {
			ps := fmt.Sprintf(`$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);$s.TargetPath=%s;$s.Save()`,
				psQuote(lnkPath), psQuote(target))
			if rc, err := runStep(timeoutProbe, "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps); err != nil || rc != 0 {
				return fmt.Errorf("powershell rc=%d err=%v", rc, err)
			}
			return nil
		},
		readLnk: func(lnkPath string) (string, bool) {
			// 只读 TargetPath 不调 Save()：对已存在的 .lnk 是读取，不落盘不改文件
			ps := fmt.Sprintf(`(New-Object -ComObject WScript.Shell).CreateShortcut(%s).TargetPath`, psQuote(lnkPath))
			out, rc, err := runStepCapture(timeoutProbe, "powershell.exe", "-NoProfile", "-Command", ps)
			if err != nil || rc != 0 {
				return "", false
			}
			t := strings.TrimSpace(strings.ReplaceAll(out, "\x00", ""))
			if t == "" {
				return "", false
			}
			return t, true
		},
		logf: logf,
	}
}

// ---------------- share 打开协议登记（UX20-4b2，HKCU 用户级） ----------------

// ensureShareProtocolFor：当前包对应的 tao-share 协议登记维护（share_protocol.go 决策逻辑
// 的接线）。启动器路径＝当前包目录＋LauncherExeName，只有该文件确实存在才登记——不回退
// 把安装器当启动器、不登记不存在路径。任何失败只记日志，不拦安装收尾/日常启动。
func ensureShareProtocolFor(pkgDir string) {
	launcher := filepath.Join(pkgDir, LauncherExeName)
	if st, err := os.Stat(launcher); err != nil || st.IsDir() {
		logf("share协议登记跳过：启动器不存在（%s）", launcher)
		return
	}
	ensureShareProtocol(launcher, realShareRegOps())
}

// realShareRegOps：Windows 真注册表操作——PowerShell＋Microsoft.Win32.Registry，只用当前
// 用户配置单元（HKCU\Software\Classes\tao-share），不提权、不做其它树遍历。值文本一律
// base64 进出（不依赖 reg.exe 本地化文本、不把路径裸拼进脚本）；退出码区分成败；
// 「读不到」与「读出错」分开回（读取失败≠不存在，UX20-4a 已验原则）。
func realShareRegOps() shareRegOps {
	return shareRegOps{
		readKey:   shareRegReadKey,
		writeKey:  shareRegWriteKey,
		deleteKey: shareRegDeleteKey,
		logf:      logf,
	}
}

// psRegScript：把 base64 值表嵌进 PowerShell 脚本的公共小拼装（只服务本登记，不造框架）。
// base64 字母表不含引号，单引号字面量安全；解码函数 D 统一集中（不裸拼路径成脚本）。
func psRegScript(body string) string {
	return "$ErrorActionPreference='Stop'\ntry {\n" + body + "\n  exit 0\n} catch { 'TAO=ERROR'; exit 1 }\n"
}

// shareRegReadKey：读登记键三态。PS 输出首行 TAO=ABSENT/OK/ERROR，OK 后每行
// 「名=base64(UTF8)」（协议与解析见 share_protocol.go parseShareRegRead，Linux 可测）。
func shareRegReadKey() (shareRegState, bool, error) {
	ps := psRegScript(`  $k=[Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('` + shareProtocolPath + `')
  if ($null -eq $k) { 'TAO=ABSENT'; exit 0 }
  function D($x){ [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($x)) }
  function E($s){ [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([String]$s)) }
  $d=$k.GetValue([String]::Empty,[String]::Empty)
  $u=$k.GetValue('URL Protocol',[String]::Empty)
  $o=$k.GetValue('Owner',[String]::Empty)
  $l=$k.GetValue('LauncherPath',[String]::Empty)
  $c=[String]::Empty
  $ck=$k.OpenSubKey('` + shareCommandSubKey + `')
  if ($null -ne $ck) { $c=$ck.GetValue([String]::Empty,[String]::Empty); $ck.Close() }
  $p=$(if ($k.GetValueNames() -contains 'URL Protocol') { '1' } else { '0' })
  $k.Close()
  'TAO=OK'
  'default='+(E $d)
  'url='+(E $u)
  'urlpresent='+(E $p)
  'owner='+(E $o)
  'launcher='+(E $l)
  'command='+(E $c)`)
	out, rc, err := runStepCapture(timeoutProbe, "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps)
	return parseShareRegRead(out, rc, err)
}

// b64Reg：值文本 → base64（写侧嵌入用；与读侧 parseShareRegRead 同一编码口径）。
func b64Reg(v string) string {
	return base64.StdEncoding.EncodeToString([]byte(v))
}

// shareRegWriteKey：创建/更新登记键（键与 shell\open\command 子键、五个值一次写全）。
// 写失败回错误（调用方如实返回，不重试）；残留半截登记因 command 对不上不会被下一轮认领。
func shareRegWriteKey(state shareRegState) error {
	ps := psRegScript(`  function D($x){ [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($x)) }
  $k=[Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('` + shareProtocolPath + `', $true)
  $k.SetValue([String]::Empty, (D '` + b64Reg(state.defaultValue) + `'), [Microsoft.Win32.RegistryValueKind]::String)
  $k.SetValue('URL Protocol', (D '` + b64Reg(state.urlProtocol) + `'), [Microsoft.Win32.RegistryValueKind]::String)
  $k.SetValue('Owner', (D '` + b64Reg(state.owner) + `'), [Microsoft.Win32.RegistryValueKind]::String)
  $k.SetValue('LauncherPath', (D '` + b64Reg(state.launcherPath) + `'), [Microsoft.Win32.RegistryValueKind]::String)
  $c=$k.CreateSubKey('` + shareCommandSubKey + `', $true)
  $c.SetValue([String]::Empty, (D '` + b64Reg(state.command) + `'), [Microsoft.Win32.RegistryValueKind]::String)
  $c.Close(); $k.Close()
  'TAO=WROTE'`)
	if _, rc, err := runStepCapture(timeoutProbe, "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps); err != nil || rc != 0 {
		return fmt.Errorf("注册表写入未成功（rc=%d err=%v）", rc, err)
	}
	return nil
}

// shareRegDeleteKey：移除登记键整棵（HKCU\Software\Classes\tao-share；只在归属确认后由
// removeShareProtocolIfOwned 调用）。键已不在不算错（幂等收尾）。
func shareRegDeleteKey() error {
	ps := psRegScript(`  [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree('` + shareProtocolPath + `', $false)
  'TAO=DELETED'`)
	if _, rc, err := runStepCapture(timeoutProbe, "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps); err != nil || rc != 0 {
		return fmt.Errorf("注册表删除未成功（rc=%d err=%v）", rc, err)
	}
	return nil
}

// ---------------- 日常运行 ----------------

// findBrowser：Edge 优先、Chrome 次之；都没有回空串（走默认浏览器）。
func findBrowser() string {
	var cands []string
	if pf := os.Getenv("ProgramFiles"); pf != "" {
		cands = append(cands,
			filepath.Join(pf, `Microsoft\Edge\Application\msedge.exe`),
			filepath.Join(pf, `Google\Chrome\Application\chrome.exe`))
	}
	if pf86 := os.Getenv("ProgramFiles(x86)"); pf86 != "" {
		cands = append(cands,
			filepath.Join(pf86, `Microsoft\Edge\Application\msedge.exe`),
			filepath.Join(pf86, `Google\Chrome\Application\chrome.exe`))
	}
	if lap := os.Getenv("LOCALAPPDATA"); lap != "" {
		cands = append(cands, filepath.Join(lap, `Google\Chrome\Application\chrome.exe`))
	}
	for _, c := range cands {
		if st, err := os.Stat(c); err == nil && !st.IsDir() {
			return c
		}
	}
	return ""
}

// openAppWindow：优先 Edge/Chrome 应用模式（无地址栏），找不到回退默认浏览器。
func openAppWindow() {
	if exe := findBrowser(); exe != "" {
		logf("打开工作台：%s %v", exe, BuildAppModeArgs())
		cmd := exec.Command(exe, BuildAppModeArgs()...)
		if cmd.Start() == nil {
			return
		}
		logf("WARN: 浏览器 --app 启动失败，回退默认浏览器")
	}
	logf("打开工作台：默认浏览器 %s", AppURL)
	openURL(AppURL)
}

// probeHealthState：GET /api/health 并按三态分类（RENAME-3c：认出答话的是不是自己人）。
func probeHealthState(client *http.Client, url string) ServiceState {
	if client == nil {
		client = &http.Client{Timeout: 5 * time.Second}
	}
	req, err := http.NewRequest("GET", url, nil)
	if err != nil {
		return ServiceStateDown
	}
	resp, err := client.Do(req)
	if err != nil {
		return ServiceStateDown
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	return ClassifyHealthResponse(resp.StatusCode, body)
}

// waitReady：轮询 /api/health 三态判（RENAME-3c）直到超时——自己人／401＝就绪；
// 撞上别的服务＝立刻放弃（不干等 3 分钟）；没就绪继续等。
// 回（是否就绪，是否撞上别的服务）。
func waitReady(client *http.Client, timeout time.Duration) (bool, bool) {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		switch probeHealthState(client, HealthURL) {
		case ServiceStateSelf, ServiceStateReadyNoID:
			return true, false
		case ServiceStateForeign:
			return false, true
		}
		time.Sleep(3 * time.Second)
	}
	return false, false
}

// runLaunch：Tao工作台.exe 主模式——纯启动，绝不做任何 msi/dism/import 部署（W-WSL-3 拆分）。
// pkgDir＝exe 所在包目录（UX20-4b2：开窗成功路径顺带维护 share 协议登记用）。
func runLaunch(pkgDir string) {
	statusWindowStart(DisplayName) // 双击后毫秒级可见
	client := &http.Client{Timeout: 4 * time.Second}
	switch probeHealthState(client, HealthURL) {
	case ServiceStateSelf, ServiceStateReadyNoID:
		logf("服务已在跑（探针认出自己人／401 门禁开着）：直接开工作台窗口")
		statusUpdate(StepOpening)
		ensureFolderEntry(desktopDir()) // UX20-4a：开窗前顺手维护工作文件夹桌面入口（失败只记日志，不拦启动）
		ensureShareProtocolFor(pkgDir)  // UX20-4b2：开窗前顺手维护 tao-share 协议登记（失败只记日志，不拦启动）
		openAppWindow()
		time.Sleep(500 * time.Millisecond)
		statusWindowClose()
		return
	case ServiceStateForeign:
		// RENAME-3c：8410 上不是本产品（多半旧版还在跑）——绝不开窗（会开成旧版界面）
		logf("8410 上应答的不是本产品：弹「端口被占用」后收工")
		statusWindowClose()
		MessageBox(PortBusyTitle, BuildPortBusyBody(), mbIconWarn)
		return
	}
	// ServiceStateDown：未就绪，先探针查部署（探针失败＝没部署好，指向安装 exe；绝不在这里做部署）
	statusUpdate(StepProbeDistro)
	logf("服务未就绪：探针查部署状态")
	ok, reason := distroProbe()
	if !ok {
		logf("探针未通过：%s", reason)
		errorBox("尚未完成部署",
			"还没检测到可用的私有沙箱（探针未通过："+reason+"）。\n\n请先双击运行「"+ExePrefix+"-安装.exe」完成部署与检查，再回来双击 "+ExePrefix+".exe 启动。")
		return
	}
	// 探针通过：拉起沙箱服务并等就绪
	statusUpdate(StepStartSrv)
	logf("探针通过：拉起 %s", WSLStartSh)
	if rc, err := runStep(timeoutStart, "wsl.exe", BuildWslStartArgs()...); err != nil || rc != 0 {
		if rc == WslStartRcBusy {
			// RENAME-3c：wsl_start.sh 探针认出 8410 上不是本产品（沙箱内可能还跑着旧版）
			logf("wsl_start.sh rc=%d：沙箱内报告 8410 被别的服务占用", rc)
			statusWindowClose()
			MessageBox(PortBusyTitle, BuildPortBusyBody(), mbIconWarn)
			return
		}
		errorBox("启动失败",
			fmt.Sprintf("拉起沙箱服务失败（返回码 %d）。\n请把日志文件发给维护者；沙箱内服务日志在 \\\\wsl.localhost\\%s\\tmp\\studio-wsl.log", rc, DistroName))
		return
	}
	ready, foreign := waitReady(client, 180*time.Second)
	if foreign {
		// RENAME-3c：等就绪期间 8410 被别的服务应答——立刻收工，不干等 3 分钟
		logf("等待期检出 8410 被别的服务应答：弹「端口被占用」后收工")
		statusWindowClose()
		MessageBox(PortBusyTitle, BuildPortBusyBody(), mbIconWarn)
		return
	}
	if !ready {
		tail := ""
		if out, rc, err := runStepCapture(timeoutProbe, "wsl.exe", BuildWslTailLogArgs()...); err == nil && rc == 0 {
			clean := strings.TrimSpace(strings.ReplaceAll(out, "\x00", ""))
			if len(clean) > 600 {
				clean = clean[:600] + "…"
			}
			if clean != "" {
				tail = "\n\n服务日志末几行：\n" + clean
			}
		}
		errorBox("启动超时",
			fmt.Sprintf("工作台服务未在 3 分钟内就绪。\n服务日志：\\\\wsl.localhost\\%s\\tmp\\studio-wsl.log", DistroName)+tail+"\n\n请把上面的日志与 launcher.log 一起发给维护者。")
		return
	}
	statusUpdate(StepOpening)
	ensureFolderEntry(desktopDir()) // UX20-4a：开窗前顺手维护工作文件夹桌面入口（失败只记日志，不拦启动）
	ensureShareProtocolFor(pkgDir)  // UX20-4b2：开窗前顺手维护 tao-share 协议登记（失败只记日志，不拦启动）
	openAppWindow()
	time.Sleep(500 * time.Millisecond) // 让「正在打开」闪一下，给用户收尾反馈
	statusWindowClose()
}

// ---------------- 停止 / 卸载 / 提权前置件 ----------------

func doStop() {
	logf("步骤：stop（wsl --terminate）")
	rc, err := runStep(timeoutConfigure, "wsl.exe", BuildWslTerminateArgs()...)
	if err != nil || rc != 0 {
		errorBox("停止失败",
			"wsl --terminate 返回码 "+strconv.Itoa(rc)+"。可能还没部署：请先双击 "+ExePrefix+"-安装.exe。")
		return
	}
	infoBox(DisplayName, "已停止。数据都保留着，双击 "+ExePrefix+".exe 即可继续。")
}

// scanUninstallTargets：卸载前探清（RENAME-3c「先探清、再确认、后执行」）——
// 自己的发行版／旧发行版／两个安装目录／桌面新旧六个入口／本包自有的 share 协议登记。
// pkgDir＝当前包目录（UX20-4b2 补做：share 登记扫描要按当前包启动器路径限定归属，
// 不把别的包登记列进本包清单）。
func scanUninstallTargets(pkgDir string) UninstallScan {
	s := UninstallScan{OwnDistroFound: distroInstalled(), LegacyDistroFound: legacyDistroPresent()}
	localAppData := os.Getenv("LOCALAPPDATA")
	if d := LocalInstallDir(localAppData); d != LocalDirName && pathExists(d) {
		s.OwnDir = d
	}
	if d := LegacyLocalDir(localAppData); d != LegacyLocalDirName && pathExists(d) {
		s.LegacyDir = d
	}
	if d := desktopDir(); d != "" {
		for _, name := range OwnDesktopEntryNames() {
			if p := filepath.Join(d, name); DesktopEntryPresent(p) {
				s.OwnDesktop = append(s.OwnDesktop, p)
			}
		}
		for _, name := range LegacyDesktopEntryNames() {
			if p := filepath.Join(d, name); DesktopEntryPresent(p) {
				s.LegacyDesktop = append(s.LegacyDesktop, p)
			}
		}
	}
	// UX20-4b2：本包自有的 share 打开协议登记也进扫描——仅此登记存在时同样能被发现为
	// 卸载确认项；按当前包启动器路径限定（同归属异包路径不列）；外来/无标记/读取失败
	// 不命中（执行段还会重新读取确认，读失败零删除）。扫描只判断，不更新登记。
	s.ShareProtocolFound = scanShareProtocolOwned(filepath.Join(pkgDir, LauncherExeName), realShareRegOps())
	return s
}

// removeDesktopEntries：删桌面入口（存在即删；每步写日志；没成记下不中断）。
func removeDesktopEntries(paths []string, label string, deleted, failed *[]string) {
	for _, p := range paths {
		logf("%s：%s（存在即删）", label, p)
		if err := os.Remove(p); err != nil {
			*failed = append(*failed, label+" "+p)
		} else {
			*deleted = append(*deleted, label+" "+p)
		}
	}
}

func doUninstall(pkgDir string) {
	logf("步骤：uninstall")
	// ① 先探清（RENAME-3c）：自己的发行版／旧发行版／两个安装目录／桌面新旧六个入口
	scan := scanUninstallTargets(pkgDir)
	if !scan.AnyFound() {
		logf("新旧环境都不在：提示后正常退出")
		infoBox(DisplayName, BuildNothingFoundBody())
		return
	}
	// ② 再确认：逐条列将删除项，保留不可找回警示
	items := scan.BuildUninstallItems()
	r := MessageBox("卸载确认", BuildUninstallConfirmBody(items), mbYesNo|mbIconWarn)
	logf("卸载确认框结果：%d", r)
	if r != idYes {
		return
	}
	// ③ 后执行：先自己后旧版；每步写日志；某一步没成不中断，记下来
	logf("步骤：uninstall（terminate＋unregister＋清目录＋删桌面入口；含旧版一并清理）")
	var deleted, failed []string
	// —— 自己那部分（照原顺序；自己的发行版不在时跳过、不报错）——
	if scan.OwnDistroFound {
		_, _ = runStep(timeoutConfigure, "wsl.exe", BuildWslTerminateArgs()...)
		if rc, err := runStep(timeoutConfigure, "wsl.exe", BuildWslUnregisterArgs()...); err != nil || rc != 0 {
			logf("WARN: 自己的发行版 unregister 未成（rc=%d err=%v）", rc, err)
			failed = append(failed, "私有沙箱（WSL 发行版 "+DistroName+"，其中全部数据）——unregister 返回码 "+strconv.Itoa(rc))
		} else {
			logf("自己的发行版已注销：%s", DistroName)
			deleted = append(deleted, "私有沙箱（WSL 发行版 "+DistroName+"，其中全部数据）")
		}
	} else {
		logf("自己的发行版不在：跳过 terminate／unregister（不报错）")
	}
	if scan.OwnDir != "" {
		logf("清理安装目录：%s（launcher.log 本身也在里面，随目录一起删）", scan.OwnDir)
		if err := os.RemoveAll(scan.OwnDir); err != nil {
			failed = append(failed, "安装目录 "+scan.OwnDir)
		} else {
			deleted = append(deleted, "安装目录 "+scan.OwnDir)
		}
	}
	removeDesktopEntries(scan.OwnDesktop, "桌面入口", &deleted, &failed)
	// UX20-4b2：本包自有的 share 打开协议登记——确认框已列项；执行段重新读取确认归属
	//（Owner/command/LauncherPath 匹配且 LauncherPath 对应当前包）才移除这一个键；
	// 异包/用户改过/无标记/读取失败一律保留零删除；取消确认在上面已 return，走不到这里。
	if scan.ShareProtocolFound {
		if removeShareProtocolIfOwned(filepath.Join(pkgDir, LauncherExeName), realShareRegOps()) {
			deleted = append(deleted, shareProtocolUninstallLabel())
		} else {
			failed = append(failed, shareProtocolUninstallLabel()+"——归属或状态核对未过，保留未删")
		}
	}
	// —— 旧版那部分（RENAME-3c：新卸载器顺带清旧名环境；拼装用 Legacy* 函数）——
	if scan.LegacyDistroFound {
		if _, err := runStep(timeoutConfigure, "wsl.exe", BuildWslLegacyTerminateArgs()...); err != nil {
			logf("WARN: 旧发行版 terminate 未成（err=%v），继续 unregister", err)
		}
		if rc, err := runStep(timeoutConfigure, "wsl.exe", BuildWslLegacyUnregisterArgs()...); err != nil || rc != 0 {
			logf("WARN: 旧发行版 unregister 未成（rc=%d err=%v）", rc, err)
			failed = append(failed, "旧版私有沙箱（WSL 发行版 "+LegacyDistroName+"，其中全部数据）——unregister 返回码 "+strconv.Itoa(rc))
		} else {
			logf("旧发行版已注销：%s", LegacyDistroName)
			deleted = append(deleted, "旧版私有沙箱（WSL 发行版 "+LegacyDistroName+"，其中全部数据）")
		}
	} else {
		logf("旧发行版不在：跳过 terminate／unregister")
	}
	if scan.LegacyDir != "" {
		logf("清理旧版安装目录：%s", scan.LegacyDir)
		if err := os.RemoveAll(scan.LegacyDir); err != nil {
			failed = append(failed, "旧版安装目录 "+scan.LegacyDir)
		} else {
			deleted = append(deleted, "旧版安装目录 "+scan.LegacyDir)
		}
	}
	removeDesktopEntries(scan.LegacyDesktop, "旧版桌面入口", &deleted, &failed)
	logf("卸载执行完毕：删掉 %d 项，未成 %d 项", len(deleted), len(failed))
	infoBox(DisplayName, BuildUninstallDoneBody(deleted, failed))
}

// doInstallPrereq：提权实例的静默安装模式（--install-prereq）。
func doInstallPrereq(pkgDir string) {
	logf("模式：install-prereq（管理员实例）")
	rc := installPrereq(pkgDir)
	if rc == 3010 {
		infoBox("需要重启", "底层运行环境已配置，请重启电脑后再次双击 "+ExePrefix+".exe 继续。")
	} else if rc == 0 {
		infoBox(DisplayName, "底层运行环境已就绪，请再次双击 "+ExePrefix+".exe 继续。")
	}
	os.Exit(rc)
}

// acquireSingleInstance：启动器单实例互斥体（CreateMutexW；已有实例＝弹框退出，防重复双击并发 import）。
func acquireSingleInstance() bool {
	h, _, e := procCreateMutex.Call(0, 0, utf16Ptr(MutexName))
	if h == 0 {
		logf("WARN: 互斥体创建失败（不拦截，宁重入不误伤）")
		return true
	}
	if e == syscall.Errno(errAlreadyExists) {
		procCloseHandle.Call(h)
		return false
	}
	return true
}

// ---------------- 主流程（W-WSL-3 拆分：安装 exe 专管部署检查，启动 exe 专管启动） ----------------

// runInstall：Tao工作台-安装.exe 主模式——专管部署与环境检查，绝不启动服务。
func runInstall(pkgDir string) {
	if !acquireSingleInstance() {
		logf("已有实例在跑，退出")
		infoBox(DisplayName,
			DisplayName+" 已经有一个实例在跑（可能正在部署或启动中）。\n请看它已弹出的窗口；若卡住超过 3 分钟，请把日志发给维护者。")
		return
	}
	statusWindowStart(DisplayName + " - 部署与检查")
	// ① 探针查 WSL2：已装直接过（绝不重复装 msi、绝不反复提示部署）；只有明确没装/太旧才装
	statusUpdate(StepCheckEnv)
	logf("步骤：WSL2 探针")
	if !VersionAtLeast(wslVersion(), MinWSLVersion) {
		statusUpdate(StepFixPrereq)
		if !ensureWSL(pkgDir) {
			statusWindowClose()
			return
		}
	} else {
		logf("WSL2 已就绪（版本探针通过），跳过全部前置件安装")
	}
	// ①-b RENAME-3c：部署前先查旧环境——新旧不并存（都用 8410），检出即拦下指路
	// （只拦不删：清旧版归卸载程序）
	statusUpdate(StepProbeDistro)
	logf("步骤：旧环境检测（旧发行版／旧安装目录／桌面旧入口）")
	hits := detectLegacyEnv()
	if len(hits) > 0 {
		for _, h := range hits {
			logf("检出旧环境：%s", h)
		}
		statusWindowClose()
		MessageBox(LegacyBlockTitle, BuildLegacyBlockBody(hits), mbIconWarn)
		return
	}
	// RENAME-5a：旧版还在时上面已经拦下、走不到这里；这里只摘链接本身在、目标已不在的旧版入口
	if d := desktopDir(); d != "" {
		for _, p := range SweepDanglingDesktopEntries(d, LegacyDesktopEntryNames()) {
			logf("摘掉失效的旧版桌面入口：%s", p)
		}
	}
	// ② 探针查发行版在不在（文件级探针，不解析 wsl -l 文本）
	statusUpdate(StepProbeDistro)
	logf("步骤：发行版部署探针")
	if distroInstalled() {
		logf("探针通过：环境已就绪，补建快捷方式后收工")
		statusUpdate(StepReady)
		ensureShortcut(pkgDir)
		statusWindowClose()
		infoBox(DisplayName,
			"环境已就绪（私有沙箱已部署且探针通过）！\n以后直接双击桌面上的「"+DisplayName+"」或 "+ExePrefix+".exe 启动即可，无需再运行本安装程序。")
		return
	}
	// ③ 部署：校验 rootfs → import（查退出码，非 0 弹输出摘录）→ wsl.conf → terminate → 探针复验
	version := detectVersion(pkgDir)
	logf("rootfs 版本：%q", version)
	if version == "" {
		errorBox("部署失败",
			"找不到 "+RootfsGlob+"：请确认整个文件夹（含 rootfs 子文件夹）完整拷贝后再运行。")
		return
	}
	statusUpdate(StepVerify)
	logf("步骤：校验运行包（SHA256）")
	if err := VerifyPackage(pkgDir, version); err != nil {
		errorBox("文件校验失败", err.Error()+"\n请重新拷贝整个文件夹后再试。")
		return
	}
	statusUpdate(StepImport)
	logf("步骤：导入私有运行环境")
	if !importDistro(pkgDir, version) {
		return // 失败框已弹（含输出摘录与日志路径）；importDistro 内部已做探针复验，绝不谎报成功
	}
	// ④ 快捷方式指启动器 exe ＋ 完成框（exe 名由 product.json 生成）
	statusUpdate(StepConfigure)
	logf("步骤：建桌面快捷方式")
	ensureShortcut(pkgDir)
	statusUpdate(StepReady)
	statusWindowClose()
	infoBox(DisplayName, "部署与检查完成！请双击 "+ExePrefix+".exe 启动。")
}

func main() {
	exe, err := os.Executable()
	if err != nil {
		exe = os.Args[0]
	}
	exeDir := filepath.Dir(exe)
	openLog(exeDir)      // 第一行：全程日志（launcher.log）
	defer panicRecover() // panic 兜底：写日志＋中文报错框，绝不静默死
	logf("=== "+DisplayName+" 启动 === exe=%s args=%v pkgDir=%s", exe, os.Args[1:], exeDir)

	// UX20-4b1：--open-share 固定打开当前 share 的原生入口（只能单独出现）——在旧 flagMode
	// 扫描/ResolveMode 之前判定。平台回调复用现有 openURL（ShellExecuteW「open」），不经
	// cmd/PowerShell/explorer 拼接；合法请求发出后立即返回，不调 runLaunch/安装/停止/卸载/
	// 提权，也不维护桌面入口、不等资源管理器窗口关闭。认领后无论成败都就此收尾，不进旧模式。
	if handled, err := handleOpenShare(os.Args[1:], openURL); handled {
		if err != nil {
			logf("open-share 分支失败：%v", err)
			errorBox("打开工作文件夹失败", err.Error())
			return
		}
		logf("open-share：已向系统发出打开请求（目标 %s）——仅表示系统接受了请求，不保证资源管理器窗口已呈现", WorkspaceUNC())
		return
	}

	flagMode := ""
	for _, a := range os.Args[1:] {
		switch a {
		case "--stop":
			flagMode = ModeStop
		case "--uninstall":
			flagMode = ModeUninstall
		case "--install":
			flagMode = ModeInstall
		case "--install-prereq":
			flagMode = ModePrereq
		}
	}
	mode := ResolveMode(flagMode, buildMode, filepath.Base(exe))
	logf("模式：%s（flag=%q build=%q）", mode, flagMode, buildMode)
	switch mode {
	case ModeInstall:
		runInstall(exeDir)
	case ModeStop:
		doStop()
	case ModeUninstall:
		doUninstall(exeDir)
	case ModePrereq:
		doInstallPrereq(exeDir)
	default:
		runLaunch(exeDir)
	}
	logf("=== 正常退出 ===")
}
