package main

// core.go — 纯逻辑层：常量、命令拼装、SHA256SUMS 解析与校验、版本解析、模式分发、就绪探测。
// 本文件不含任何 Windows 专属调用，在 Linux 上也要能编译、能跑 go test（README 四十.34.4）。

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	// 发行版名与安装目录名（README 四十.34.2：wsl --import tao <本地目录>\Tao <rootfs>）
	// DistroName／LocalDirName 由 product.json 生成（windows-wsl/core_names.go，勿手改）
	AppURL     = "http://127.0.0.1:8410"
	HealthURL  = AppURL + "/api/health"
	WSLStartSh = "/app/scripts/wsl_start.sh"

	MinWSLVersion = "2.1.5" // 与 Docker 版 studio.ps1 的口径一致

	ModeMain      = "main"    // 纯启动（Tao工作台.exe 绝不做 msi/dism/import 部署）
	ModeInstall   = "install" // 部署与环境检查（Tao工作台-安装.exe 专管）
	ModeStop      = "stop"
	ModeUninstall = "uninstall"
	ModePrereq    = "install-prereq" // 提权后自唤的静默安装模式

	// WslStartRcBusy：wsl_start.sh 的「8410 上应答的不是本产品」返回码（RENAME-3c；
	// 与 scripts/wsl_start.sh 的 exit 3 对上，启动器按它弹「端口被占用」）。
	WslStartRcBusy = 3
)

const (
	MsiRelPath = "prereq/wsl.3.0.5.0.x64.msi"
	SumsName   = "SHA256SUMS"
	// ShortcutName／FolderShortcutName／FolderLinkName／LauncherExeName 由 product.json 生成
	// （windows-wsl/core_names.go，勿手改；LauncherExeName＝ExePrefix+".exe"）。
	// W-WSL-4：ShortcutName 是应用桌面快捷方式；FolderShortcutName 是桌面直连沙箱工作区 /share
	// 的文件夹快捷方式（\\wsl.localhost\<发行版>\share，无需 WinFsp/rclone，双击即开工作区）。
	// T-RUST-6（2026-12-13）：FolderLinkName 优先 mklink /D 建的真目录符号链接名（无扩展名；
	// 没权限自动回退 FolderShortcutName 的 .lnk；卸载两者皆清理）。
	// LauncherExeName 是快捷方式与完成提示指向的启动器（W-WSL-3 拆分后）。

	// W-WSL-2 排障兜底（README 四十.34；J 真机「双击无反应」案）：
	LogFileName = "launcher.log" // 全程落盘日志（首选 %LOCALAPPDATA%\Tao\launcher.log）
	// MutexName 由 product.json 生成（core_names.go）
)

// LogPath：日志首选路径 %LOCALAPPDATA%\Tao\launcher.log；localAppData 为空回 ""（调用方走回退）。
func LogPath(localAppData string) string {
	if localAppData == "" {
		return ""
	}
	return filepath.Join(LocalInstallDir(localAppData), LogFileName)
}

// 状态窗步骤文案（统一口径：双击后 0.5 秒内可见，逐步刷新，消灭「点了像没反应」）。
const (
	StepCheckEnv    = "正在检查 WSL2 环境…"
	StepFixPrereq   = "正在配置底层运行环境（WSL）…"
	StepProbeDistro = "正在探测私有沙箱是否已部署…"
	StepVerify      = "正在校验运行包（约 10 秒）…"
	StepImport      = "正在导入私有运行环境（首次约 1～2 分钟，请勿关闭）…"
	StepConfigure   = "正在写入沙箱配置与桌面快捷方式…"
	StepStartSrv    = "正在启动服务…"
	StepOpening     = "服务就绪，正在打开工作台…"
	StepReady       = "环境已就绪！"
)

// rootfsGlobParts：把 RootfsGlob 劈成「* 前面／* 后面」两截（包内相对路径，斜杠分隔）。
// rootfs 文件名的形状只由这一条 glob 决定——它来自 product.json 的 installer_rootfs_glob。
func rootfsGlobParts() (head, tail string) {
	head, tail, _ = strings.Cut(RootfsGlob, "*")
	return head, tail
}

// RootfsRelPath：包内 rootfs 相对路径——把 RootfsGlob 的 * 换成 version（寻包时从同一个
// 文件名上抓下来的那一段）。出包脚本按 product.json 的 rootfs_prefix 写出来的名字、旧出包
// 一线带 legacy 的名字，只要落在这条 glob 里，就都原样拼得回去。
// INSTALL-1（2026-12-18，J 真机）：这里原先写死取 RootfsPrefixLegacy，与出包脚本取的
// rootfs_prefix 错开，拼出来的文件名多一截 legacy——0.28.0～0.29.1 三个包全装不上。
func RootfsRelPath(version string) string {
	head, tail := rootfsGlobParts()
	return head + version + tail
}

// WSLConfText：写进 /etc/wsl.conf 的出厂内容（关 automount，Windows 盘符不进沙箱；
// T-UX-4：再关 interop 与 Windows PATH 透传——不关的话席位里 browser／xdg-open 会
// 穿透到外部 Windows 开网页，没落在沙箱 VNC 桌面 ：99 上）。
// 与 scripts/wsl_start.sh 里的 WANT_CONF 保持同一份语义，改这里要同步那边。
func WSLConfText() string {
	return "[automount]\nenabled = false\n\n[interop]\nenabled = false\nappendWindowsPath = false\n"
}

// LocalInstallDir：用户本地安装目录（%LOCALAPPDATA%\Tao）。
func LocalInstallDir(localAppData string) string {
	return filepath.Join(localAppData, LocalDirName)
}

// BuildWslImportArgs / Terminate / Unregister / Start / WriteConf：wsl.exe 命令行拼装（可测）。
func BuildWslImportArgs(installDir, rootfsPath string) []string {
	return []string{"--import", DistroName, installDir, rootfsPath}
}
func BuildWslTerminateArgs() []string  { return []string{"--terminate", DistroName} }
func BuildWslUnregisterArgs() []string { return []string{"--unregister", DistroName} }
func BuildWslStartArgs() []string {
	return []string{"-d", DistroName, "--", "bash", WSLStartSh}
}

// BuildWslProbeArgs：发行版部署探针（W-WSL-3）——直接探 wsl_start.sh 在不在，以退出码为准；
// 彻底绕开 wsl -l 系输出的 UTF-16/BOM/本地化解析坑（J 真机「反复提示部署」死循环根因）。
func BuildWslProbeArgs() []string {
	return []string{"-d", DistroName, "--", "test", "-f", WSLStartSh}
}

// BuildWslLegacy*Args / LegacyLocalDir：旧环境同款拼装（RENAME-3c）——旧发行版探针口径
// 与 BuildWslProbeArgs 一致（旧版沙箱同布局，wsl_start.sh 路径相同）；卸载器清旧版用。
func BuildWslLegacyProbeArgs() []string {
	return []string{"-d", LegacyDistroName, "--", "test", "-f", WSLStartSh}
}
func BuildWslLegacyTerminateArgs() []string  { return []string{"--terminate", LegacyDistroName} }
func BuildWslLegacyUnregisterArgs() []string { return []string{"--unregister", LegacyDistroName} }

// LegacyLocalDir：旧版安装目录（%LOCALAPPDATA%\<LegacyLocalDirName>）。
func LegacyLocalDir(localAppData string) string {
	return filepath.Join(localAppData, LegacyLocalDirName)
}

// WorkspaceUNC：沙箱工作区 /share 的 Windows 直连路径（W-WSL-4）——桌面「Tao工作文件夹」
// 快捷方式的目标，\\wsl.localhost\<发行版>\share 双击即开，无需 WinFsp/rclone。
func WorkspaceUNC() string {
	return `\\wsl.localhost\` + DistroName + `\share`
}

// BuildWslTailLogArgs：取沙箱内服务日志末几行（启动超时报错框引用）。
func BuildWslTailLogArgs() []string {
	return []string{"-d", DistroName, "--", "tail", "-n", "5", "/tmp/studio-wsl.log"}
}
func BuildWslWriteConfArgs() []string {
	return []string{"-d", DistroName, "--user", "root", "--",
		"bash", "-c", "printf '[automount]\\nenabled = false\\n\\n[interop]\\nenabled = false\\nappendWindowsPath = false\\n' > /etc/wsl.conf"}
}

// BuildAppModeArgs：Edge/Chrome 应用模式参数（无地址栏窗口）。
func BuildAppModeArgs() []string { return []string{"--app=" + AppURL} }

var sumsLineRx = regexp.MustCompile(`^([0-9a-fA-F]{64})[ \t]+\*?(.+)$`)

// ParseSHA256SUMS：解析 sha256sum 格式（"hash  path"，兼容二进制标记 *与 CRLF），回 map[path]hash。
func ParseSHA256SUMS(content string) map[string]string {
	out := map[string]string{}
	for _, ln := range strings.Split(content, "\n") {
		ln = strings.TrimRight(ln, "\r")
		m := sumsLineRx.FindStringSubmatch(ln)
		if m == nil {
			continue
		}
		out[strings.TrimSpace(m[2])] = strings.ToLower(m[1])
	}
	return out
}

// VerifyFileAgainst：对 rootDir 下某相对路径现算 sha256 并与期望值比对，不符返回错误。
func VerifyFileAgainst(rootDir, relPath, want string) error {
	abs := filepath.Join(rootDir, filepath.FromSlash(relPath))
	f, err := os.Open(abs)
	if err != nil {
		return fmt.Errorf("打开 %s 失败: %w", relPath, err)
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return fmt.Errorf("读取 %s 失败: %w", relPath, err)
	}
	got := fmt.Sprintf("%x", h.Sum(nil))
	if got != strings.ToLower(want) {
		return fmt.Errorf("sha256 不符: %s（现算 %s，SHA256SUMS 记 %s）", relPath, got, want)
	}
	return nil
}

var verRx = regexp.MustCompile(`\d+(\.\d+){2,3}`)

// ParseWSLVersionText：从 wsl --version 输出抓版本号；先去 NUL 再匹配（wsl.exe 往输出里
// 写 UTF-16 双字节，与 Docker 版 studio.ps1 Get-WslVersion 同款坑）。
func ParseWSLVersionText(raw string) string {
	clean := strings.ReplaceAll(raw, "\x00", "")
	return verRx.FindString(clean)
}

// VersionAtLeast：逐段数字比较（段数可不同，缺段按 0；"2.1" < "2.1.5"）。
func VersionAtLeast(v, min string) bool {
	if v == "" {
		return false
	}
	a := strings.Split(v, ".")
	b := strings.Split(min, ".")
	for i := 0; i < len(a) || i < len(b); i++ {
		ai, bi := 0, 0
		if i < len(a) {
			ai, _ = strconv.Atoi(a[i])
		}
		if i < len(b) {
			bi, _ = strconv.Atoi(b[i])
		}
		if ai != bi {
			return ai > bi
		}
	}
	return true
}

// ResolveMode：模式分发——显式旗标 > 构建期注入（-X main.buildMode）> exe 文件名 > main。
// 导出包里三个 exe 同一码基：停止/卸载 exe 只是改名＋注入模式，改名即换行为。
func ResolveMode(flagMode, buildMode, exeName string) string {
	switch {
	case flagMode != "":
		return flagMode
	case buildMode == ModeStop, buildMode == ModeUninstall, buildMode == ModeInstall:
		return buildMode
	case strings.Contains(exeName, "停止"):
		return ModeStop
	case strings.Contains(exeName, "卸载"):
		return ModeUninstall
	case strings.Contains(exeName, "安装"):
		return ModeInstall
	default:
		return ModeMain
	}
}

// IsServiceReady：GET 健康端点，200/401 都算就绪（401＝门禁开着；口径同 Docker 版
// studio.ps1 的 Test-AppReady——端口通不算数，要 /api/health 真应答）。
// RENAME-3c 起启动器主流程改走 ClassifyHealthResponse 三态判（要认出答话的是谁），本函数保留兜底。
func IsServiceReady(client *http.Client, url string) bool {
	if client == nil {
		client = &http.Client{Timeout: 5 * time.Second}
	}
	req, err := http.NewRequest("GET", url, nil)
	if err != nil {
		return false
	}
	resp, err := client.Do(req)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	return resp.StatusCode == 200 || resp.StatusCode == 401
}

// ServiceState：/api/health 三态＋一特例（RENAME-3c：探针要认出答话的是不是自己人——
// 新旧两版不能并存，旧版还在跑时新版绝不能当「服务已在跑」直接开旧版的窗）。
type ServiceState int

const (
	ServiceStateDown      ServiceState = iota // 没就绪：没应答／连接失败／其余状态码
	ServiceStateSelf                          // 自己人：200 且应答 JSON 的 product 等于 Slug
	ServiceStateForeign                       // 别的服务：200 但 product 对不上（多半旧版还在跑）
	ServiceStateReadyNoID                     // 就绪但认不出：401（门禁开着，老口径也算就绪）
)

// ClassifyHealthResponse：按状态码与应答体判三态（可测纯函数）。
// 200 要再比对 body 里的 product 字段；解析不出或对不上＝别的服务；401＝就绪但认不出；
// 其余状态码＝没就绪。
func ClassifyHealthResponse(status int, body []byte) ServiceState {
	switch status {
	case 200:
		var payload struct {
			Product string `json:"product"`
		}
		if err := json.Unmarshal(body, &payload); err != nil || payload.Product != Slug {
			return ServiceStateForeign
		}
		return ServiceStateSelf
	case 401:
		return ServiceStateReadyNoID
	default:
		return ServiceStateDown
	}
}

// ParseRootfsVersion：从 rootfs 文件名抓版本——RootfsGlob 的 * 抓到什么就是什么
// （tao-rootfs-0.29.1.tar.gz → 0.29.1；旧出包一线 tao-rootfs-legacy-0.27.0.tar.gz → legacy-0.27.0，
// 拼回路径时正好还是原文件名）。对不上 glob 的文件名：去掉后缀原样返回。
func ParseRootfsVersion(baseName string) string {
	_, tail := rootfsGlobParts()
	head, _, _ := strings.Cut(path.Base(RootfsGlob), "*")
	return strings.TrimSuffix(strings.TrimPrefix(baseName, head), tail)
}

// detectVersion：在包里按 RootfsGlob 找 rootfs、从文件名抓版本；找不到返回 ""（调用方弹
// 「找不到 rootfs」）。放在纯逻辑层：核包那一把尺在 Linux 上对着真包跑的就是安装器这一段
// （windows-wsl/pkgcheck_test.go，INSTALL-1）。
func detectVersion(pkgDir string) string {
	matches, _ := filepath.Glob(filepath.Join(pkgDir, filepath.FromSlash(RootfsGlob)))
	if len(matches) == 0 {
		return ""
	}
	return ParseRootfsVersion(filepath.Base(matches[0]))
}

// VerifyPackage：对 SHA256SUMS 校验 rootfs 与随包 msi（缺记录或缺文件都算失败）。
func VerifyPackage(pkgDir, version string) error {
	data, err := os.ReadFile(filepath.Join(pkgDir, SumsName))
	if err != nil {
		return fmt.Errorf("找不到 %s（%v）", SumsName, err)
	}
	m := ParseSHA256SUMS(string(data))
	for _, rel := range []string{RootfsRelPath(version), MsiRelPath} {
		want, ok := m[rel]
		if !ok {
			return fmt.Errorf("%s 里没有 %s 的记录", SumsName, rel)
		}
		if err := VerifyFileAgainst(pkgDir, rel, want); err != nil {
			return err
		}
	}
	return nil
}

// ---------------- RENAME-3c：认旧环境（拦下指路）与卸载清单（可测纯函数） ----------------

// OwnDesktopEntryNames／LegacyDesktopEntryNames：桌面三个入口的名字（应用快捷方式、
// 工作文件夹 .lnk、工作文件夹真目录链接），新旧两代各一套，名字都从 product.json 生成。
func OwnDesktopEntryNames() []string {
	return []string{ShortcutName, FolderShortcutName, FolderLinkName}
}
func LegacyDesktopEntryNames() []string {
	return []string{LegacyShortcutName, LegacyFolderShortcutName, LegacyFolderLinkName}
}

// legacyHitLabels：旧环境命中项的人可读清单（纯函数）。distroFound＝旧发行版探针通过；
// legacyDir＝旧安装目录路径（非空＝在）；desktopHits＝命中的旧桌面入口完整路径。
func legacyHitLabels(distroFound bool, legacyDir string, desktopHits []string) []string {
	var hits []string
	if distroFound {
		hits = append(hits, "旧版私有沙箱（WSL 发行版 "+LegacyDistroName+"）")
	}
	if legacyDir != "" {
		hits = append(hits, "旧版安装目录 "+legacyDir)
	}
	for _, p := range desktopHits {
		hits = append(hits, "桌面旧入口 "+p)
	}
	return hits
}

// LegacyBlockTitle：安装器检出旧环境时的拦下框标题。
const LegacyBlockTitle = "检测到旧版"

// BuildLegacyBlockBody：拦下框正文——逐条列命中项、说明新旧不能并存（都用 8410 端口）、
// 指两条清理路（新卸载器一并清旧版／旧版自带卸载器）、结尾指回本安装程序。
func BuildLegacyBlockBody(hits []string) string {
	var b strings.Builder
	b.WriteString("在这台电脑上检测到旧版的环境，与「" + DisplayName + "」不能并存（都用 8410 端口）：\n")
	for _, h := range hits {
		b.WriteString("· " + h + "\n")
	}
	b.WriteString("\n请任选其一清理：\n" +
		"① 双击本文件夹里的「" + ExePrefix + "-卸载.exe」，它会把旧版一并清掉；\n" +
		"② 或用旧版自带的「" + LegacyExePrefix + "-卸载.exe」卸载旧版。\n\n" +
		"清理完再回来双击本安装程序。")
	return b.String()
}

// PortBusyTitle：8410 被别的服务应答时的弹框标题（启动器直探与 wsl_start.sh rc=3 共用）。
const PortBusyTitle = "端口被占用"

// BuildPortBusyBody：「端口被占用」框正文——8410 上不是本产品（多半旧版还在运行），
// 指路新卸载器一并清掉，或用旧版的停止程序停掉。
func BuildPortBusyBody() string {
	return "8410 端口上已经有别的服务在应答，不是「" + DisplayName + "」（多半是旧版「" +
		LegacyExePrefix + "」还在运行）。请先运行「" + ExePrefix + "-卸载.exe」把旧版一并清掉，" +
		"或用旧版的停止程序把它停了，再回来启动。"
}

// UninstallScan：卸载前探清的结果（RENAME-3c「先探清、再确认、后执行」）。
type UninstallScan struct {
	OwnDistroFound     bool     // 自己的发行版在（探针口径）
	LegacyDistroFound  bool     // 旧发行版在
	OwnDir             string   // 自己的安装目录（非空＝在）
	LegacyDir          string   // 旧版安装目录（非空＝在）
	OwnDesktop         []string // 自己的桌面入口命中（完整路径）
	LegacyDesktop      []string // 旧版桌面入口命中（完整路径）
	ShareProtocolFound bool     // 本包自有的 share 打开协议登记在（UX20-4b2；仅此登记存在也能被发现）
}

// AnyFound：新旧环境有没有任何一个在。
func (s UninstallScan) AnyFound() bool {
	return s.OwnDistroFound || s.LegacyDistroFound || s.OwnDir != "" || s.LegacyDir != "" ||
		len(s.OwnDesktop) > 0 || len(s.LegacyDesktop) > 0 || s.ShareProtocolFound
}

// BuildUninstallItems：将删除清单（人可读，逐条；确认框与完成框共用同一口径）。
func (s UninstallScan) BuildUninstallItems() []string {
	var items []string
	if s.OwnDistroFound {
		items = append(items, "私有沙箱（WSL 发行版 "+DistroName+"，其中全部数据）")
	}
	if s.OwnDir != "" {
		items = append(items, "安装目录 "+s.OwnDir)
	}
	for _, p := range s.OwnDesktop {
		items = append(items, "桌面入口 "+p)
	}
	if s.ShareProtocolFound {
		// UX20-4b2：本包自有的 share 打开协议登记（仅此登记存在也进确认清单；
		// 确认后由执行段重新核对归属再移除，外来/读失败零删除）
		items = append(items, shareProtocolUninstallLabel())
	}
	if s.LegacyDistroFound {
		items = append(items, "旧版私有沙箱（WSL 发行版 "+LegacyDistroName+"，其中全部数据）")
	}
	if s.LegacyDir != "" {
		items = append(items, "旧版安装目录 "+s.LegacyDir)
	}
	for _, p := range s.LegacyDesktop {
		items = append(items, "旧版桌面入口 "+p)
	}
	return items
}

// BuildUninstallConfirmBody：卸载确认框正文——逐条列将删除项，保留不可找回警示。
func BuildUninstallConfirmBody(items []string) string {
	var b strings.Builder
	b.WriteString("确定要卸载吗？将删除：\n")
	for _, it := range items {
		b.WriteString("· " + it + "\n")
	}
	b.WriteString("\n知识库、密钥库、工作目录都会消失，无法找回。\n\n点「是」继续卸载，点「否」取消。")
	return b.String()
}

// BuildUninstallDoneBody：卸载完成框正文——实际删掉的清单列上；有没成的单列一段。
func BuildUninstallDoneBody(deleted, failed []string) string {
	var b strings.Builder
	b.WriteString("卸载完成。已删除：\n")
	for _, it := range deleted {
		b.WriteString("· " + it + "\n")
	}
	if len(failed) > 0 {
		b.WriteString("\n以下项目未能删除（详见日志）：\n")
		for _, it := range failed {
			b.WriteString("· " + it + "\n")
		}
	}
	return b.String()
}

// BuildNothingFoundBody：新旧环境都不在时的提示正文。
func BuildNothingFoundBody() string {
	return "没有发现已安装的「" + DisplayName + "」，也没有旧版。"
}

// ---------------- RENAME-5a：悬空的桌面链接（按链接本身认、扫得出、摘得掉） ----------------

// 旧版发行版一注销，桌面上指向它共享盘的工作文件夹目录链接就成了悬空链接——
// os.Stat 会报不存在，pathExists 扫不到。下面三个函数按「链接本身」判，供卸载器
// 扫桌面入口与安装器顺手摘坏链接用（逻辑放这可在 Linux 上测，main_windows.go 只接线）。

// DesktopEntryPresent：桌面入口在不在——按链接本身判（Lstat 成功即真，不跟进目标），
// 悬空链接也算在。
func DesktopEntryPresent(p string) bool {
	_, err := os.Lstat(p)
	return err == nil
}

// DanglingLink：p 是不是悬空链接——Lstat 成功、是符号链接、目标 Stat 失败，三条同时
// 成立才算；普通文件与目录永远不算。
func DanglingLink(p string) bool {
	fi, err := os.Lstat(p)
	if err != nil || fi.Mode()&os.ModeSymlink == 0 {
		return false
	}
	_, err = os.Stat(p)
	return err != nil
}

// SweepDanglingDesktopEntries：摘掉桌面目录里名字在清单内、且已悬空的链接（只摘链接
// 本身，别的什么都不碰）；摘成的完整路径追加进返回清单；桌面目录为空串直接返回空。
func SweepDanglingDesktopEntries(desktopDir string, names []string) []string {
	if desktopDir == "" {
		return nil
	}
	var swept []string
	for _, name := range names {
		p := filepath.Join(desktopDir, name)
		if !DanglingLink(p) {
			continue
		}
		if err := os.Remove(p); err != nil {
			continue
		}
		swept = append(swept, p)
	}
	return swept
}
