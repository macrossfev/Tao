package main

// core_test.go — 纯逻辑层单测（在 Linux 上跑：go test ./...；README 四十.34.4）。
// 覆盖：配置文本、路径拼装、命令拼装、SHA256SUMS 解析与校验、版本解析与比较、
// 模式分发、就绪探测（httptest 假端点，零网络）。

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestWSLConfText(t *testing.T) {
	// T-UX-4：interop/appendWindowsPath 也必须关（browser/xdg-open 不再穿透外部 Windows）
	want := "[automount]\nenabled = false\n\n[interop]\nenabled = false\nappendWindowsPath = false\n"
	if WSLConfText() != want {
		t.Fatalf("WSLConfText() = %q, want %q", WSLConfText(), want)
	}
}

func TestLocalInstallDir(t *testing.T) {
	got := LocalInstallDir(`C:\Users\j\AppData\Local`)
	if !strings.HasSuffix(got, `Tao`) {
		t.Fatalf("LocalInstallDir = %q, 末段应为 Tao", got)
	}
	if !strings.Contains(got, `AppData`) {
		t.Fatalf("LocalInstallDir = %q, 应拼在给定根下", got)
	}
}

func TestRootfsRelPathAndParseVersion(t *testing.T) {
	// INSTALL-1：文件名的形状只由 RootfsGlob 决定——* 抓到什么、拼回去就是什么；
	// 现出包一线与旧出包一线的文件名都要认。
	for base, ver := range map[string]string{
		"tao-rootfs-0.29.1.tar.gz":        "0.29.1",
		"tao-rootfs-legacy-0.27.0.tar.gz": "legacy-0.27.0",
	} {
		if got := ParseRootfsVersion(base); got != ver {
			t.Fatalf("ParseRootfsVersion(%q) = %q, want %q", base, got, ver)
		}
		if got := RootfsRelPath(ver); got != "rootfs/"+base {
			t.Fatalf("RootfsRelPath(%q) = %q, want rootfs/%s", ver, got, base)
		}
	}
	if got := ParseRootfsVersion("no-such.tar.gz"); got != "no-such" {
		t.Fatalf("对不上 glob 的文件名应去掉后缀原样返回，得到 %q", got)
	}
}

func TestFolderShortcutAndWorkspaceUNC(t *testing.T) {
	if FolderShortcutName != "Tao工作文件夹.lnk" {
		t.Fatalf("FolderShortcutName = %q", FolderShortcutName)
	}
	if FolderLinkName != "Tao工作文件夹" {
		t.Fatalf("FolderLinkName = %q", FolderLinkName)
	}
	if got, want := WorkspaceUNC(), `\\wsl.localhost\`+DistroName+`\share`; got != want {
		t.Fatalf("WorkspaceUNC() = %q, want %q", got, want)
	}
	if want := `\\wsl.localhost\tao\share`; WorkspaceUNC() != want {
		t.Fatalf("WorkspaceUNC() = %q, want %q", WorkspaceUNC(), want)
	}
}

func TestBuildWslArgs(t *testing.T) {
	importArgs := BuildWslImportArgs(`C:\i\Tao`, `C:\p\rootfs.tar.gz`)
	want := []string{"--import", DistroName, `C:\i\Tao`, `C:\p\rootfs.tar.gz`}
	if strings.Join(importArgs, "|") != strings.Join(want, "|") {
		t.Fatalf("ImportArgs = %v", importArgs)
	}
	if strings.Join(BuildWslTerminateArgs(), " ") != "--terminate "+DistroName {
		t.Fatalf("TerminateArgs = %v", BuildWslTerminateArgs())
	}
	if strings.Join(BuildWslUnregisterArgs(), " ") != "--unregister "+DistroName {
		t.Fatalf("UnregisterArgs = %v", BuildWslUnregisterArgs())
	}
	start := strings.Join(BuildWslStartArgs(), " ")
	if !strings.Contains(start, "-d "+DistroName) || !strings.Contains(start, WSLStartSh) {
		t.Fatalf("StartArgs = %v", BuildWslStartArgs())
	}
	wc := strings.Join(BuildWslWriteConfArgs(), " ")
	if !strings.Contains(wc, "--user root") || !strings.Contains(wc, "/etc/wsl.conf") ||
		!strings.Contains(wc, "enabled = false") || !strings.Contains(wc, "[interop]") ||
		!strings.Contains(wc, "appendWindowsPath = false") {
		t.Fatalf("WriteConfArgs = %v", BuildWslWriteConfArgs())
	}
	probe := strings.Join(BuildWslProbeArgs(), " ")
	if !strings.Contains(probe, "-d "+DistroName) ||
		!strings.Contains(probe, `test -f `+WSLStartSh) {
		t.Fatalf("ProbeArgs = %v", BuildWslProbeArgs())
	}
	tail := strings.Join(BuildWslTailLogArgs(), " ")
	if !strings.Contains(tail, "tail") || !strings.Contains(tail, "/tmp/studio-wsl.log") {
		t.Fatalf("TailLogArgs = %v", BuildWslTailLogArgs())
	}
	app := BuildAppModeArgs()
	if len(app) != 1 || app[0] != "--app="+AppURL {
		t.Fatalf("AppModeArgs = %v", app)
	}
}

func TestParseSHA256SUMS(t *testing.T) {
	h1 := strings.Repeat("ab", 32) // 64 位小写十六进制
	h2 := strings.Repeat("CD", 32) // 大写＋二进制标记行
	content := h1 + "  rootfs/tao-rootfs-legacy-0.27.0.tar.gz\r\n" +
		h2 + " *prereq/wsl.3.0.5.0.x64.msi\n" +
		"这不是校验行\n" +
		"\n"
	m := ParseSHA256SUMS(content)
	if len(m) != 2 {
		t.Fatalf("应解析出 2 行，得到 %d：%v", len(m), m)
	}
	if m["rootfs/tao-rootfs-legacy-0.27.0.tar.gz"] != h1 {
		t.Fatalf("rootfs 行解析不对：%v", m)
	}
	if m["prereq/wsl.3.0.5.0.x64.msi"] != strings.ToLower(h2) {
		t.Fatalf("msi 行（含二进制标记与 CRLF）解析不对：%v", m)
	}
}

func TestVerifyFileAgainst(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "f.bin"), []byte("hello"), 0644); err != nil {
		t.Fatal(err)
	}
	// sha256("hello") = 2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824
	if err := VerifyFileAgainst(dir, "f.bin",
		"2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"); err != nil {
		t.Fatalf("一致文件应通过：%v", err)
	}
	if err := VerifyFileAgainst(dir, "f.bin", "deadbeef"); err == nil {
		t.Fatalf("不符文件应报错")
	}
	if err := VerifyFileAgainst(dir, "missing.bin", "deadbeef"); err == nil {
		t.Fatalf("缺文件应报错")
	}
}

func TestParseWSLVersionText(t *testing.T) {
	// wsl --version 实际输出带 UTF-16 的 NUL（studio.ps1 同款坑）
	if ParseWSLVersionText("WSL 版本: 2\x00.\x001\x00.\x005\x00.0\x00") != "2.1.5.0" {
		t.Fatalf("NUL 去除后应能抓版本号")
	}
	if ParseWSLVersionText("WSL 版本: 2.1.5.0") != "2.1.5.0" {
		t.Fatalf("普通输出解析不对")
	}
	if ParseWSLVersionText("") != "" {
		t.Fatalf("空输出应回空")
	}
}

func TestVersionAtLeast(t *testing.T) {
	cases := []struct {
		v, min string
		want   bool
	}{
		{"2.1.5.0", "2.1.5", true},
		{"2.1.5", "2.1.5", true},
		{"3.0.5", "2.1.5", true},
		{"2.0.5", "2.1.5", false},
		{"2.1", "2.1.5", false}, // 缺段按 0
		{"", "2.1.5", false},
	}
	for _, c := range cases {
		if got := VersionAtLeast(c.v, c.min); got != c.want {
			t.Fatalf("VersionAtLeast(%q, %q) = %v, want %v", c.v, c.min, got, c.want)
		}
	}
}

func TestResolveMode(t *testing.T) {
	cases := []struct {
		flag, build, name, want string
	}{
		{"uninstall", "main", "Tao工作台.exe", ModeUninstall}, // 旗标最优先
		{"", "stop", "Tao工作台.exe", ModeStop},               // 构建期注入
		{"", "main", "Tao工作台-停止.exe", ModeStop},            // exe 名分发
		{"", "main", "Tao工作台-卸载.exe", ModeUninstall},
		{"", "install", "Tao工作台.exe", ModeInstall}, // 构建期注入安装模式
		{"", "main", "Tao工作台-安装.exe", ModeInstall}, // exe 名分发（W-WSL-3 拆分）
		{"", "main", "Tao工作台.exe", ModeMain},
		{"", "", "Tao工作台.exe", ModeMain},
	}
	for _, c := range cases {
		if got := ResolveMode(c.flag, c.build, c.name); got != c.want {
			t.Fatalf("ResolveMode(%q,%q,%q) = %q, want %q", c.flag, c.build, c.name, got, c.want)
		}
	}
}

func TestLogPath(t *testing.T) {
	if got := LogPath(`C:\Users\j\AppData\Local`); !strings.HasSuffix(got, `Tao\launcher.log`) &&
		!strings.HasSuffix(got, filepath.Join("Tao", "launcher.log")) {
		t.Fatalf("LogPath = %q, 应落在安装目录下 launcher.log", got)
	}
	if LogPath("") != "" {
		t.Fatalf("空 LOCALAPPDATA 应回空串（走回退）")
	}
}

func TestStepTexts(t *testing.T) {
	// 每步文案非空、以省略号收尾；导入步要带「请勿关闭」与时长预期（真机「无反应」案钉死）
	for _, s := range []string{StepCheckEnv, StepFixPrereq, StepProbeDistro, StepVerify, StepImport, StepConfigure, StepStartSrv, StepOpening, StepReady} {
		if s == "" || (!strings.HasSuffix(s, "…") && s != StepReady) {
			t.Fatalf("步骤文案非法：%q", s)
		}
	}
	if !strings.Contains(StepImport, "请勿关闭") || !strings.Contains(StepImport, "1～2 分钟") {
		t.Fatalf("导入步文案要写明时长与请勿关闭：%q", StepImport)
	}
	if !strings.Contains(StepVerify, "约 10 秒") {
		t.Fatalf("校验步文案要写明预期耗时：%q", StepVerify)
	}
	if !strings.Contains(StepProbeDistro, "部署") {
		t.Fatalf("探针步文案要说明在探部署状态：%q", StepProbeDistro)
	}
}

func TestVerifyPackage(t *testing.T) {
	dir := t.TempDir()
	_ = os.MkdirAll(filepath.Join(dir, "rootfs"), 0755)
	_ = os.MkdirAll(filepath.Join(dir, "prereq"), 0755)
	rel := RootfsRelPath("0.27.0") // 现出包一线的文件名（寻包→拼路径走安装器自己的链）
	_ = os.WriteFile(filepath.Join(dir, filepath.FromSlash(rel)), []byte("rootfs"), 0644)
	_ = os.WriteFile(filepath.Join(dir, "prereq", "wsl.3.0.5.0.x64.msi"), []byte("msi"), 0644)
	_ = os.WriteFile(filepath.Join(dir, "SHA256SUMS"),
		[]byte("0000000000000000000000000000000000000000000000000000000000000000  "+rel+"\n"+
			"0000000000000000000000000000000000000000000000000000000000000000  prereq/wsl.3.0.5.0.x64.msi\n"), 0644)
	// 全 0 哈希对不上任何内容：应报「sha256 不符」
	if err := VerifyPackage(dir, "0.27.0"); err == nil || !strings.Contains(err.Error(), "sha256 不符") {
		t.Fatalf("哈希不符应报错，得到 %v", err)
	}
	// 删掉 SHA256SUMS：应报「找不到」
	_ = os.Remove(filepath.Join(dir, "SHA256SUMS"))
	if err := VerifyPackage(dir, "0.27.0"); err == nil || !strings.Contains(err.Error(), "找不到") {
		t.Fatalf("缺 SHA256SUMS 应报错，得到 %v", err)
	}
	// SHA256SUMS 里缺 rootfs 记录：应报「没有 … 的记录」
	_ = os.WriteFile(filepath.Join(dir, "SHA256SUMS"), []byte("\n"), 0644)
	if err := VerifyPackage(dir, "0.27.0"); err == nil || !strings.Contains(err.Error(), "没有") {
		t.Fatalf("缺记录应报错，得到 %v", err)
	}
}

func TestIsServiceReady(t *testing.T) {
	srv200 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(200)
	}))
	defer srv200.Close()
	srv401 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(401)
	}))
	defer srv401.Close()
	srv500 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(500)
	}))
	defer srv500.Close()
	client := &http.Client{Timeout: 2 * time.Second}
	if !IsServiceReady(client, srv200.URL) {
		t.Fatalf("200 应算就绪")
	}
	if !IsServiceReady(client, srv401.URL) {
		t.Fatalf("401（门禁开着）应算就绪")
	}
	if IsServiceReady(client, srv500.URL) {
		t.Fatalf("500 不应算就绪")
	}
	if IsServiceReady(client, "http://127.0.0.1:1/nope") {
		t.Fatalf("连不上不应算就绪")
	}
}

// ---------------- RENAME-3c：安装器认旧环境、探针认自己人、卸载器清旧版 ----------------

func TestLegacyWslArgsAndDir(t *testing.T) {
	probe := strings.Join(BuildWslLegacyProbeArgs(), " ")
	if !strings.Contains(probe, "-d "+LegacyDistroName) || !strings.Contains(probe, `test -f `+WSLStartSh) {
		t.Fatalf("LegacyProbeArgs = %v（要同 distroProbe 口径，探 LegacyDistroName）", BuildWslLegacyProbeArgs())
	}
	if strings.Join(BuildWslLegacyTerminateArgs(), " ") != "--terminate "+LegacyDistroName {
		t.Fatalf("LegacyTerminateArgs = %v", BuildWslLegacyTerminateArgs())
	}
	if strings.Join(BuildWslLegacyUnregisterArgs(), " ") != "--unregister "+LegacyDistroName {
		t.Fatalf("LegacyUnregisterArgs = %v", BuildWslLegacyUnregisterArgs())
	}
	got := LegacyLocalDir(`C:\Users\j\AppData\Local`)
	if !strings.HasSuffix(got, LegacyLocalDirName) || !strings.Contains(got, `AppData`) {
		t.Fatalf("LegacyLocalDir = %q，应拼在给定根下且末段为 LegacyLocalDirName", got)
	}
}

func TestDesktopEntryNames(t *testing.T) {
	own := OwnDesktopEntryNames()
	if len(own) != 3 || own[0] != ShortcutName || own[1] != FolderShortcutName || own[2] != FolderLinkName {
		t.Fatalf("OwnDesktopEntryNames = %v", own)
	}
	legacy := LegacyDesktopEntryNames()
	if len(legacy) != 3 || legacy[0] != LegacyShortcutName || legacy[1] != LegacyFolderShortcutName || legacy[2] != LegacyFolderLinkName {
		t.Fatalf("LegacyDesktopEntryNames = %v", legacy)
	}
	for _, o := range own {
		for _, l := range legacy {
			if o == l {
				t.Fatalf("新旧桌面入口不应同名：%q", o)
			}
		}
	}
}

func TestLegacyHitLabels(t *testing.T) {
	// 只命中发行版
	onlyDistro := legacyHitLabels(true, "", nil)
	if len(onlyDistro) != 1 || !strings.Contains(onlyDistro[0], LegacyDistroName) {
		t.Fatalf("只命中发行版：%v", onlyDistro)
	}
	// 只命中目录
	onlyDir := legacyHitLabels(false, LegacyLocalDir(`C:\u`), nil)
	if len(onlyDir) != 1 || !strings.Contains(onlyDir[0], LegacyLocalDirName) {
		t.Fatalf("只命中目录：%v", onlyDir)
	}
	// 全命中
	desktop := []string{`C:\d\` + LegacyShortcutName, `C:\d\` + LegacyFolderShortcutName, `C:\d\` + LegacyFolderLinkName}
	all := legacyHitLabels(true, LegacyLocalDir(`C:\u`), desktop)
	if len(all) != 5 {
		t.Fatalf("全命中应 5 条：%v", all)
	}
	// 全不命中
	if none := legacyHitLabels(false, "", nil); len(none) != 0 {
		t.Fatalf("全不命中应为空：%v", none)
	}
}

func TestClassifyHealthResponse(t *testing.T) {
	selfBody := `{"ok":true,"app_version":"0.27.0","product":"` + Slug + `"}`
	cases := []struct {
		name   string
		status int
		body   string
		want   ServiceState
	}{
		{"自己人", 200, selfBody, ServiceStateSelf},
		{"200但product对不上", 200, `{"ok":true,"product":"someone-else"}`, ServiceStateForeign},
		{"200缺product字段", 200, `{"ok":true}`, ServiceStateForeign},
		{"200空体", 200, "", ServiceStateForeign},
		{"200非法JSON", 200, `<html>not json</html>`, ServiceStateForeign},
		{"401就绪但认不出", 401, `{"detail":"Unauthorized"}`, ServiceStateReadyNoID},
		{"401空体", 401, "", ServiceStateReadyNoID},
		{"500", 500, "boom", ServiceStateDown},
		{"404", 404, "no route", ServiceStateDown},
		{"503", 503, "", ServiceStateDown},
	}
	for _, c := range cases {
		if got := ClassifyHealthResponse(c.status, []byte(c.body)); got != c.want {
			t.Fatalf("%s：ClassifyHealthResponse(%d,%q) = %v, want %v", c.name, c.status, c.body, got, c.want)
		}
	}
}

func TestLegacyBlockDialog(t *testing.T) {
	if LegacyBlockTitle != "检测到旧版" {
		t.Fatalf("LegacyBlockTitle = %q", LegacyBlockTitle)
	}
	newUn := ExePrefix + "-卸载.exe"
	oldUn := LegacyExePrefix + "-卸载.exe"
	// 只命中发行版
	b := BuildLegacyBlockBody(legacyHitLabels(true, "", nil))
	if !strings.Contains(b, LegacyDistroName) || !strings.Contains(b, newUn) || !strings.Contains(b, oldUn) ||
		!strings.Contains(b, "8410") || !strings.Contains(b, "不能并存") || !strings.Contains(b, "清理完再回来双击本安装程序") {
		t.Fatalf("只命中发行版的提示缺要素：%q", b)
	}
	// 只命中目录
	b = BuildLegacyBlockBody(legacyHitLabels(false, LegacyLocalDir(`C:\u`), nil))
	if !strings.Contains(b, LegacyLocalDirName) || !strings.Contains(b, newUn) {
		t.Fatalf("只命中目录的提示缺要素：%q", b)
	}
	// 全命中：逐条都在
	hits := legacyHitLabels(true, LegacyLocalDir(`C:\u`),
		[]string{`C:\d\` + LegacyShortcutName, `C:\d\` + LegacyFolderShortcutName, `C:\d\` + LegacyFolderLinkName})
	b = BuildLegacyBlockBody(hits)
	for _, h := range hits {
		if !strings.Contains(b, h) {
			t.Fatalf("全命中提示缺命中项 %q：%q", h, b)
		}
	}
}

func TestPortBusyDialog(t *testing.T) {
	if PortBusyTitle != "端口被占用" {
		t.Fatalf("PortBusyTitle = %q", PortBusyTitle)
	}
	if WslStartRcBusy != 3 {
		t.Fatalf("WslStartRcBusy = %d，应与 wsl_start.sh 的 exit 3 对上", WslStartRcBusy)
	}
	b := BuildPortBusyBody()
	for _, want := range []string{"8410", DisplayName, LegacyExePrefix, ExePrefix + "-卸载.exe", "旧版", "再回来启动"} {
		if !strings.Contains(b, want) {
			t.Fatalf("「端口被占用」正文缺 %q：%q", want, b)
		}
	}
}

func mustScan(own, legacy bool) UninstallScan {
	d := `C:\Users\j\Desktop`
	s := UninstallScan{}
	if own {
		s.OwnDistroFound = true
		s.OwnDir = `C:\Users\j\AppData\Local\` + LocalDirName
		s.OwnDesktop = []string{d + `\` + ShortcutName, d + `\` + FolderShortcutName, d + `\` + FolderLinkName}
	}
	if legacy {
		s.LegacyDistroFound = true
		s.LegacyDir = `C:\Users\j\AppData\Local\` + LegacyLocalDirName
		s.LegacyDesktop = []string{d + `\` + LegacyShortcutName, d + `\` + LegacyFolderShortcutName, d + `\` + LegacyFolderLinkName}
	}
	return s
}

func TestUninstallScanItems(t *testing.T) {
	// 只有自己：5 条（发行版＋目录＋3 桌面入口），不提旧版
	own := mustScan(true, false)
	items := own.BuildUninstallItems()
	if len(items) != 5 || !own.AnyFound() {
		t.Fatalf("只有自己应 5 条：%v", items)
	}
	if !strings.Contains(items[0], DistroName) || strings.Contains(strings.Join(items, "|"), LegacyDistroName) {
		t.Fatalf("只有自己的清单不应提旧版：%v", items)
	}
	// 只有旧版：5 条，全带旧名
	legacy := mustScan(false, true)
	items = legacy.BuildUninstallItems()
	if len(items) != 5 || !legacy.AnyFound() {
		t.Fatalf("只有旧版应 5 条：%v", items)
	}
	joined := strings.Join(items, "|")
	for _, want := range []string{LegacyDistroName, LegacyLocalDirName, LegacyShortcutName, LegacyFolderShortcutName, LegacyFolderLinkName} {
		if !strings.Contains(joined, want) {
			t.Fatalf("只有旧版的清单缺 %q：%v", want, items)
		}
	}
	// 都有：10 条
	both := mustScan(true, true)
	if got := both.BuildUninstallItems(); len(got) != 10 || !both.AnyFound() {
		t.Fatalf("都有应 10 条：%v", got)
	}
	// 都没有：0 条、AnyFound false
	none := UninstallScan{}
	if got := none.BuildUninstallItems(); len(got) != 0 || none.AnyFound() {
		t.Fatalf("都没有应 0 条：%v", got)
	}
}

func TestUninstallConfirmBody(t *testing.T) {
	items := mustScan(true, true).BuildUninstallItems()
	b := BuildUninstallConfirmBody(items)
	for _, it := range items {
		if !strings.Contains(b, it) {
			t.Fatalf("确认框缺将删除项 %q：%q", it, b)
		}
	}
	if !strings.Contains(b, "知识库、密钥库、工作目录都会消失，无法找回") ||
		!strings.Contains(b, "点「是」") || !strings.Contains(b, "点「否」") {
		t.Fatalf("确认框缺警示与按钮指引：%q", b)
	}
}

func TestUninstallDoneAndNothingFound(t *testing.T) {
	deleted := []string{"私有沙箱甲", "目录乙"}
	failed := []string{"入口丙"}
	b := BuildUninstallDoneBody(deleted, failed)
	for _, want := range []string{"卸载完成", "私有沙箱甲", "目录乙", "未能删除", "入口丙"} {
		if !strings.Contains(b, want) {
			t.Fatalf("完成框缺 %q：%q", want, b)
		}
	}
	b = BuildUninstallDoneBody(deleted, nil)
	if strings.Contains(b, "未能删除") {
		t.Fatalf("没有没成项时不应有「未能删除」段：%q", b)
	}
	n := BuildNothingFoundBody()
	if !strings.Contains(n, DisplayName) || !strings.Contains(n, "没有发现") || !strings.Contains(n, "也没有旧版") {
		t.Fatalf("「都没有」提示不对：%q", n)
	}
}

// ---------------- RENAME-5a：悬空的桌面链接（按链接本身认、扫得出、摘得掉） ----------------

func TestDesktopEntryPresent(t *testing.T) {
	dir := t.TempDir()
	// 悬空链接：链接本身在、目标不在 → 真；同一路径 os.Stat 报不存在（pathExists 扫不到的根因）
	dangling := filepath.Join(dir, "dangling")
	if err := os.Symlink(filepath.Join(dir, "no-such-target"), dangling); err != nil {
		t.Fatal(err)
	}
	if !DesktopEntryPresent(dangling) {
		t.Fatalf("悬空链接按链接本身判应为真")
	}
	if _, err := os.Stat(dangling); err == nil {
		t.Fatalf("悬空链接 os.Stat 应报不存在")
	}
	// 普通文件 → 真
	reg := filepath.Join(dir, "reg.txt")
	if err := os.WriteFile(reg, []byte("x"), 0644); err != nil {
		t.Fatal(err)
	}
	if !DesktopEntryPresent(reg) {
		t.Fatalf("普通文件应为真")
	}
	// 目标存在的链接 → 真
	live := filepath.Join(dir, "live")
	if err := os.Symlink(reg, live); err != nil {
		t.Fatal(err)
	}
	if !DesktopEntryPresent(live) {
		t.Fatalf("目标存在的链接应为真")
	}
	// 不存在的路径 → 假
	if DesktopEntryPresent(filepath.Join(dir, "absent")) {
		t.Fatalf("不存在的路径应为假")
	}
}

func TestDanglingLink(t *testing.T) {
	dir := t.TempDir()
	reg := filepath.Join(dir, "reg.txt")
	if err := os.WriteFile(reg, []byte("x"), 0644); err != nil {
		t.Fatal(err)
	}
	sub := filepath.Join(dir, "sub")
	if err := os.Mkdir(sub, 0755); err != nil {
		t.Fatal(err)
	}
	dangling := filepath.Join(dir, "dangling")
	if err := os.Symlink(filepath.Join(dir, "no-such-target"), dangling); err != nil {
		t.Fatal(err)
	}
	live := filepath.Join(dir, "live")
	if err := os.Symlink(reg, live); err != nil {
		t.Fatal(err)
	}
	if !DanglingLink(dangling) {
		t.Fatalf("悬空链接应为真")
	}
	if DanglingLink(live) {
		t.Fatalf("目标存在的链接应为假")
	}
	if DanglingLink(reg) {
		t.Fatalf("普通文件永远不算悬空")
	}
	if DanglingLink(sub) {
		t.Fatalf("真目录永远不算悬空")
	}
	if DanglingLink(filepath.Join(dir, "absent")) {
		t.Fatalf("不存在的路径应为假")
	}
}

func TestSweepDanglingDesktopEntries(t *testing.T) {
	names := LegacyDesktopEntryNames()
	// ① 名字＝旧版目录链接名、悬空 → 被摘（返回值恰含它一个完整路径，摘后它不在了）
	d1 := t.TempDir()
	p1 := filepath.Join(d1, LegacyFolderLinkName)
	if err := os.Symlink(filepath.Join(d1, "gone-target"), p1); err != nil {
		t.Fatal(err)
	}
	got := SweepDanglingDesktopEntries(d1, names)
	if len(got) != 1 || got[0] != p1 {
		t.Fatalf("①应恰摘一个完整路径：%v", got)
	}
	if _, err := os.Lstat(p1); !os.IsNotExist(err) {
		t.Fatalf("①摘后链接应不在：%v", err)
	}
	// ② 名字＝旧版目录链接名、目标存在 → 不摘
	d2 := t.TempDir()
	target := filepath.Join(d2, "target")
	if err := os.Mkdir(target, 0755); err != nil {
		t.Fatal(err)
	}
	p2 := filepath.Join(d2, LegacyFolderLinkName)
	if err := os.Symlink(target, p2); err != nil {
		t.Fatal(err)
	}
	if got := SweepDanglingDesktopEntries(d2, names); len(got) != 0 {
		t.Fatalf("②目标存在的链接不摘：%v", got)
	}
	if _, err := os.Lstat(p2); err != nil {
		t.Fatalf("②链接应还在：%v", err)
	}
	// ③ 名字＝旧版应用快捷方式名的普通文件 → 不摘
	d3 := t.TempDir()
	p3 := filepath.Join(d3, LegacyShortcutName)
	if err := os.WriteFile(p3, []byte("x"), 0644); err != nil {
		t.Fatal(err)
	}
	if got := SweepDanglingDesktopEntries(d3, names); len(got) != 0 {
		t.Fatalf("③普通文件不摘：%v", got)
	}
	if _, err := os.Lstat(p3); err != nil {
		t.Fatalf("③文件应还在：%v", err)
	}
	// ④ 名字＝旧版目录链接名的真空目录 → 不摘
	d4 := t.TempDir()
	p4 := filepath.Join(d4, LegacyFolderLinkName)
	if err := os.Mkdir(p4, 0755); err != nil {
		t.Fatal(err)
	}
	if got := SweepDanglingDesktopEntries(d4, names); len(got) != 0 {
		t.Fatalf("④真空目录不摘：%v", got)
	}
	if _, err := os.Lstat(p4); err != nil {
		t.Fatalf("④目录应还在：%v", err)
	}
	// ⑤ 悬空、但名字不在清单里 → 不摘
	d5 := t.TempDir()
	p5 := filepath.Join(d5, "清单外的名字")
	if err := os.Symlink(filepath.Join(d5, "gone"), p5); err != nil {
		t.Fatal(err)
	}
	if got := SweepDanglingDesktopEntries(d5, names); len(got) != 0 {
		t.Fatalf("⑤清单外的悬空链接不摘：%v", got)
	}
	if _, err := os.Lstat(p5); err != nil {
		t.Fatalf("⑤清单外链接应还在：%v", err)
	}
	// ⑥ 桌面目录给空串 → 返回空、什么都不发生
	if got := SweepDanglingDesktopEntries("", names); len(got) != 0 {
		t.Fatalf("⑥空桌面目录应返回空：%v", got)
	}
}
