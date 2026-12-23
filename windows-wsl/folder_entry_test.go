package main

// folder_entry_test.go — UX20-4a 无损幂等维护的表驱动测试（Linux 上跑，同 core_test.go 口径）。
// 文件保护用字节/链接目标/调用记录断言，不只打印 PASS（UX20-4a 工单「必要检查」节）：
// 每个用例先摆好现场，跑 maintainFolderEntry 后核对——既有条目字节/链接目标不变、
// mklink/.lnk 调用次数符合预期、返回值不假报成功。
// 说明：本测试只在 Linux 桩上验决策逻辑；mklink/PowerShell 真平台路径未在 Windows 真机执行
//（工单禁止），由 GOOS=windows 交叉编译证接线可编译，不冒充运行证据。

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// uncTarget＝WorkspaceUNC() 同值字面（常量来自 core_names.go，不硬写另一发行版）。
var uncTarget = WorkspaceUNC()

// recOps：调用记录桩。mkLinkDir/createLnk 真在临时桌面目录里建符号链接/假 .lnk 文件，
// 同时记账；mkErr/lnkErr 注入失败（模拟无权限等）；readLnkFail 注入读不出。
type recOps struct {
	mkLinkDirs  []string // 每次 mklink 调用记 "link -> target"
	createLnks  []string // 每次 .lnk 创建记 "lnk -> target"
	mkErr       error
	lnkErr      error
	readLnkFail bool
	// 退回补做（2026-12-20）：Lstat 读错误注入——statErr 非 nil 时对 failLstat 指定的路径
	// 返回该错误（空串＝对所有路径），其余路径照走真 os.Lstat。
	statErr   error
	failLstat string
	// 创建调用「尝试」记录：进回调即记（含返回注入错误的那次）——统计成功调用不足以抓
	// 「对着读不出的名字尝试创建」；断言用 attempts==0（禁止调用即失败）。
	mkAttempts  []string
	lnkAttempts []string
}

func newRecOps(t *testing.T) (*recOps, folderOps) {
	r := &recOps{}
	ops := folderOps{
		lstat: func(p string) (os.FileInfo, error) {
			if r.statErr != nil && (r.failLstat == "" || p == r.failLstat) {
				return nil, r.statErr
			}
			return os.Lstat(p)
		},
		readlink: os.Readlink,
		mkLinkDir: func(link, target string) error {
			r.mkAttempts = append(r.mkAttempts, link+" -> "+target)
			if r.mkErr != nil {
				return r.mkErr
			}
			r.mkLinkDirs = append(r.mkLinkDirs, link+" -> "+target)
			return os.Symlink(target, link) // Linux 上 \\wsl.localhost\… 天然悬空＝顺带模拟悬空
		},
		createLnk: func(lnkPath, target string) error {
			r.lnkAttempts = append(r.lnkAttempts, lnkPath+" -> "+target)
			if r.lnkErr != nil {
				return r.lnkErr
			}
			r.createLnks = append(r.createLnks, lnkPath+" -> "+target)
			return os.WriteFile(lnkPath, []byte("lnk:"+target), 0o644) // 假 .lnk，内容即目标
		},
		readLnk: func(lnkPath string) (string, bool) {
			if r.readLnkFail {
				return "", false
			}
			b, err := os.ReadFile(lnkPath)
			if err != nil || !strings.HasPrefix(string(b), "lnk:") {
				return "", false
			}
			return strings.TrimPrefix(string(b), "lnk:"), true
		},
		logf: func(format string, args ...interface{}) { t.Logf(format, args...) },
	}
	return r, ops
}

func linkTarget(t *testing.T, p string) string {
	t.Helper()
	cur, err := os.Readlink(p)
	if err != nil {
		t.Fatalf("Readlink(%s) 失败：%v", p, err)
	}
	return cur
}

func fileBytes(t *testing.T, p string) string {
	t.Helper()
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatalf("读 %s 失败：%v", p, err)
	}
	return string(b)
}

// 入口全无 → 创建目录链接（mklink 恰一次），返回 true。
func TestFolderEntryCreatesWhenAbsent(t *testing.T) {
	dir := t.TempDir()
	r, ops := newRecOps(t)
	if ok := maintainFolderEntry(dir, uncTarget, ops); !ok {
		t.Fatalf("入口全无时应创建成功，got false")
	}
	p := filepath.Join(dir, FolderLinkName)
	if len(r.mkLinkDirs) != 1 {
		t.Fatalf("mklink 调用应恰 1 次，got %d（%v）", len(r.mkLinkDirs), r.mkLinkDirs)
	}
	if fi, err := os.Lstat(p); err != nil || fi.Mode()&os.ModeSymlink == 0 {
		t.Fatalf("目录链接未建出来（err=%v）", err)
	}
	if got := linkTarget(t, p); !sameFolderTarget(got, uncTarget) {
		t.Fatalf("链接目标应=%s，got %s", uncTarget, got)
	}
}

// 同目标链接（含悬空）→ 保持不动、零动作、返回 true；链接目标原样。
func TestFolderEntryKeepsCurrentLinkEvenDangling(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, FolderLinkName)
	if err := os.Symlink(uncTarget, p); err != nil {
		t.Fatalf("摆现场失败：%v", err)
	}
	if _, err := os.Stat(p); err == nil {
		t.Fatalf("预置条件：目标应不可达（悬空）")
	}
	r, ops := newRecOps(t)
	if ok := maintainFolderEntry(dir, uncTarget, ops); !ok {
		t.Fatalf("同目标悬空链接应原样保留并算维护成功，got false")
	}
	if len(r.mkLinkDirs)+len(r.createLnks) != 0 {
		t.Fatalf("幂等：不应有任何动作，mklink=%v lnk=%v", r.mkLinkDirs, r.createLnks)
	}
	if got := linkTarget(t, p); !sameFolderTarget(got, uncTarget) {
		t.Fatalf("链接被改动：目标应=%s，got %s", uncTarget, got)
	}
}

// 异目标链接 → 保留不删；真实同名文件/目录 → 保留不动；两种场合都可走 .lnk 回退。
func TestFolderEntryProtectsForeignLinkAndRealNames(t *testing.T) {
	cases := []struct {
		name  string
		setup func(t *testing.T, dir string)
		check func(t *testing.T, dir string) // 被占用的名字必须原样
	}{
		{"异目标链接保留", func(t *testing.T, dir string) {
			if err := os.Symlink(filepath.Join(dir, "user-files"), filepath.Join(dir, FolderLinkName)); err != nil {
				t.Fatal(err)
			}
		}, func(t *testing.T, dir string) {
			if got := linkTarget(t, filepath.Join(dir, FolderLinkName)); got != filepath.Join(dir, "user-files") {
				t.Fatalf("异目标链接被改动：%q", got)
			}
		}},
		{"真实同名文件保留", func(t *testing.T, dir string) {
			if err := os.WriteFile(filepath.Join(dir, FolderLinkName), []byte("用户的普通文件"), 0o644); err != nil {
				t.Fatal(err)
			}
		}, func(t *testing.T, dir string) {
			if got := fileBytes(t, filepath.Join(dir, FolderLinkName)); got != "用户的普通文件" {
				t.Fatalf("同名文件被改动：%q", got)
			}
		}},
		{"真实同名目录保留", func(t *testing.T, dir string) {
			d := filepath.Join(dir, FolderLinkName)
			if err := os.MkdirAll(filepath.Join(d, "inner"), 0o755); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(d, "inner", "data.txt"), []byte("用户数据"), 0o644); err != nil {
				t.Fatal(err)
			}
		}, func(t *testing.T, dir string) {
			if got := fileBytes(t, filepath.Join(dir, FolderLinkName, "inner", "data.txt")); got != "用户数据" {
				t.Fatalf("同名目录内容被改动：%q", got)
			}
		}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			tc.setup(t, dir)
			r, ops := newRecOps(t)
			ok := maintainFolderEntry(dir, uncTarget, ops)
			// 被占用的名字必须原样
			tc.check(t, dir)
			// mklink 不许对着被占用的名字调（更不许删了重建）
			if len(r.mkLinkDirs) != 0 {
				t.Fatalf("被占用时不应尝试 mklink：%v", r.mkLinkDirs)
			}
			// .lnk 回退建出来（固定 FolderShortcutName），返回 true
			q := filepath.Join(dir, FolderShortcutName)
			if len(r.createLnks) != 1 || !ok {
				t.Fatalf("应走 .lnk 回退恰一次且成功：n=%d ok=%v", len(r.createLnks), ok)
			}
			if got := fileBytes(t, q); got != "lnk:"+uncTarget {
				t.Fatalf(".lnk 内容应指向当前 share，got %q", got)
			}
		})
	}
}

// mklink 无权限失败 → .lnk 回退成功。
func TestFolderEntryLnkFallbackWhenMklinkDenied(t *testing.T) {
	dir := t.TempDir()
	r, ops := newRecOps(t)
	r.mkErr = errors.New("A required privilege is not held by the client")
	if ok := maintainFolderEntry(dir, uncTarget, ops); !ok {
		t.Fatalf("mklink 失败应由 .lnk 回退成功，got false")
	}
	if len(r.createLnks) != 1 {
		t.Fatalf("应建 .lnk 恰一次，got %d", len(r.createLnks))
	}
	q := filepath.Join(dir, FolderShortcutName)
	if fi, err := os.Lstat(q); err != nil || fi.IsDir() {
		t.Fatalf(".lnk 未落盘（err=%v）", err)
	}
}

// .lnk 同名冲突：异目标/读不出 → 不覆盖（字节不变、零创建调用）、返回 false 不假报；
// 同目标 → 保留即成功。
func TestFolderEntryLnkConflictNotOverwritten(t *testing.T) {
	cases := []struct {
		name     string
		content  string
		readFail bool
		wantOK   bool
	}{
		{"异目标不覆盖", "lnk:C:\\别的目录", false, false},
		{"损坏读不出不覆盖", "not-a-lnk-garbage", false, false},
		{"读取失败不覆盖", "lnk:" + uncTarget, true, false},
		{"同目标保留即成功", "lnk:" + uncTarget, false, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			q := filepath.Join(dir, FolderShortcutName)
			if err := os.WriteFile(q, []byte(tc.content), 0o644); err != nil {
				t.Fatal(err)
			}
			r, ops := newRecOps(t)
			r.mkErr = errors.New("no privilege") // 目录链接走不通才落到 .lnk 段
			r.readLnkFail = tc.readFail
			ok := maintainFolderEntry(dir, uncTarget, ops)
			if got := fileBytes(t, q); got != tc.content {
				t.Fatalf("已有 .lnk 被覆盖：before=%q after=%q", tc.content, got)
			}
			if len(r.createLnks) != 0 {
				t.Fatalf("同名冲突时不许 CreateShortcut+Save 覆盖：%v", r.createLnks)
			}
			if ok != tc.wantOK {
				t.Fatalf("ok=%v，want %v（不假报成功）", ok, tc.wantOK)
			}
		})
	}
}

// 目录名被真实目录占用 + .lnk 已是当前目标 → 零动作、目录原样、true（.lnk 路径的幂等）。
func TestFolderEntryOccupiedButLnkAlreadyCurrent(t *testing.T) {
	dir := t.TempDir()
	d := filepath.Join(dir, FolderLinkName)
	if err := os.MkdirAll(d, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(d, "keep.txt"), []byte("用户数据"), 0o644); err != nil {
		t.Fatal(err)
	}
	q := filepath.Join(dir, FolderShortcutName)
	if err := os.WriteFile(q, []byte("lnk:"+uncTarget), 0o644); err != nil {
		t.Fatal(err)
	}
	r, ops := newRecOps(t)
	if ok := maintainFolderEntry(dir, uncTarget, ops); !ok {
		t.Fatalf("已有同目标 .lnk 应算维护成功，got false")
	}
	if len(r.mkLinkDirs)+len(r.createLnks) != 0 {
		t.Fatalf("幂等：不应有动作：%v %v", r.mkLinkDirs, r.createLnks)
	}
	if got := fileBytes(t, filepath.Join(d, "keep.txt")); got != "用户数据" {
		t.Fatalf("用户目录内容被改动：%q", got)
	}
}

// 连续运行 → 不重复重建：两轮共 mklink 恰一次，第二轮零动作。
func TestFolderEntryIdempotentAcrossRuns(t *testing.T) {
	dir := t.TempDir()
	r, ops := newRecOps(t)
	if !maintainFolderEntry(dir, uncTarget, ops) {
		t.Fatal("第一轮应成功")
	}
	first := len(r.mkLinkDirs)
	if !maintainFolderEntry(dir, uncTarget, ops) {
		t.Fatal("第二轮应成功（保留即成功）")
	}
	if len(r.mkLinkDirs) != first || len(r.createLnks) != 0 {
		t.Fatalf("连续运行不应重建：mklink=%v lnk=%v", r.mkLinkDirs, r.createLnks)
	}
}

// 全链失败（mklink 拒绝＋.lnk 建失败）→ 返回 false、不 panic、不假报；入口保持缺席。
func TestFolderEntryAllFailReturnsFalseCleanly(t *testing.T) {
	dir := t.TempDir()
	r, ops := newRecOps(t)
	r.mkErr = errors.New("no privilege")
	r.lnkErr = errors.New("powershell exit 1")
	if ok := maintainFolderEntry(dir, uncTarget, ops); ok {
		t.Fatalf("全失败必须返回 false（不假报成功），got true")
	}
	if _, err := os.Lstat(filepath.Join(dir, FolderLinkName)); !os.IsNotExist(err) {
		t.Fatalf("失败路径不应留下半成品（err=%v）", err)
	}
	if _, err := os.Lstat(filepath.Join(dir, FolderShortcutName)); !os.IsNotExist(err) {
		t.Fatalf("失败路径不应留下半成品 .lnk（err=%v）", err)
	}
}

// psQuote：空格/中文/单引号/双引号都包成安全单引号字面量；单引号成对翻倍。
func TestPsQuote(t *testing.T) {
	cases := []struct{ in, want string }{
		{`plain`, `'plain'`},
		{`C:\Users\张三 的桌面`, `'C:\Users\张三 的桌面'`},
		{`it's here`, `'it''s here'`},
		{`a"b`, `'a"b'`},
		{``, `''`},
	}
	for _, tc := range cases {
		if got := psQuote(tc.in); got != tc.want {
			t.Fatalf("psQuote(%q)=%q，want %q", tc.in, got, tc.want)
		}
	}
	if s := psQuote("x'y"); strings.Count(s, "'") != 4 { // 'x''y' → 4 个单引号
		t.Fatalf("单引号未成对翻倍：%q", s)
	}
}

// sameFolderTarget：Windows 路径不区分大小写（认自己人），差异目标不认。
func TestSameFolderTarget(t *testing.T) {
	if !sameFolderTarget(`\\wsl.localhost\Tao\share`, `\\wsl.localhost\tao\share`) {
		t.Fatal("仅大小写不同应视为同目标")
	}
	if sameFolderTarget(`\\wsl.localhost\tao\share`, `\\wsl.localhost\ntd-herdr-studio\share`) {
		t.Fatal("异目标不得认成同目标")
	}
}

// 退回补做（veda 首验退回，2026-12-20）：Lstat 读失败（权限/其它 I/O）≠ 不存在——
// 目录入口与 .lnk 入口都只认 os.IsNotExist 才允许创建；其它读错误一律回 false、预放内容
// 原样保留、创建回调不得被调用（attempts==0，含被注入错误挡回的那次尝试也不许发生）、
// 不转另一个入口写入。
func TestFolderEntryLstatErrorIsNotAbsence(t *testing.T) {
	cases := []struct {
		name      string
		placeName string // 预放用户内容的位置（目录入口名或 .lnk 名）＝Lstat 注入错误的路径
		place     string // 预放的内容
		mkDenied  bool   // lnk 段用例置真：目录入口真缺失时允许 mklink 尝试（恰 1 次、被 mkErr 挡回）
		err       error
	}{
		{"目录入口权限错误", FolderLinkName, "用户的普通文件", false, os.ErrPermission},
		{"目录入口其它读错误", FolderLinkName, "用户的普通文件", false, errors.New("io timeout")},
		{"lnk入口权限错误", FolderShortcutName, "lnk:C:\\别的目录", true, os.ErrPermission},
		{"lnk入口其它读错误", FolderShortcutName, "lnk:C:\\别的目录", true, errors.New("io timeout")},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			p := filepath.Join(dir, tc.placeName)
			if err := os.WriteFile(p, []byte(tc.place), 0o644); err != nil {
				t.Fatal(err)
			}
			r, ops := newRecOps(t)
			r.statErr = tc.err
			r.failLstat = p // 注入错误的就是这个读不出的入口
			if tc.mkDenied {
				r.mkErr = errors.New("no privilege")
			}
			ok := maintainFolderEntry(dir, uncTarget, ops)
			if ok {
				t.Fatalf("读失败必须回 false（不假报成功），got true")
			}
			if got := fileBytes(t, p); got != tc.place {
				t.Fatalf("预放内容被覆盖：before=%q after=%q", tc.place, got)
			}
			// 读失败的入口不许有创建回调（目录段：mklink/lnk 都 0 次；lnk 段：lnk 0 次；
			// 目录入口真缺失的 mklink 是合法路径，恰 1 次且必须被 mkErr 挡回）
			wantMk := 0
			if tc.mkDenied {
				wantMk = 1
			}
			if len(r.mkAttempts) != wantMk || len(r.lnkAttempts) != 0 {
				t.Fatalf("创建调用越权：mk=%v（want %d 次）lnk=%v（want 0 次）", r.mkAttempts, wantMk, r.lnkAttempts)
			}
			// 未预放的那个入口也不许被新建出来
			other := filepath.Join(dir, FolderLinkName)
			if tc.placeName == FolderLinkName {
				other = filepath.Join(dir, FolderShortcutName)
			}
			if _, err := os.Lstat(other); !os.IsNotExist(err) {
				t.Fatalf("读失败时不得转另一入口写入（err=%v）", err)
			}
		})
	}
}
