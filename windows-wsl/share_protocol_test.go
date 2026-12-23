package main

// share_protocol_test.go — UX20-4b2 登记归属保护与生命周期清理的表驱动测试（Linux 上跑，
// 同 folder_entry_test.go 口径）。保护用值内容/调用记录断言，不只打印 PASS；尝试记录
// 「进回调即记」（含被注入错误挡回的——4a 补做教训：只统计成功调用抓不到被挡的尝试）。
// 本测试只验决策逻辑与输出解析；PowerShell 真注册表路径未在 Windows 真机执行（工单禁止），
// 由 GOOS=windows 交叉编译证接线可编译，不冒充运行证据。

import (
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
)

// launchPlain＝带空格的常规包目录；launchWeird＝空格＋中文＋单引号齐活的路径（工单点名形态）。
var (
	launchPlain = `C:\Program Files\Tao\` + LauncherExeName
	launchWeird = `D:\工具 Tao's 沙盒\` + LauncherExeName
)

// recShareReg：注册表记录桩。state nil＝键不存在；写成功替换现场、删成功清空现场；
// 三个 attempts 进回调即记（含被注入错误挡回的那次）。
type recShareReg struct {
	state          *shareRegState
	readErr        error
	writeErr       error
	deleteErr      error
	readAttempts   int
	writeAttempts  int
	deleteAttempts int
	logs           []string
}

func (r *recShareReg) ops() shareRegOps {
	return shareRegOps{
		readKey: func() (shareRegState, bool, error) {
			r.readAttempts++
			if r.readErr != nil {
				return shareRegState{}, false, r.readErr
			}
			if r.state == nil {
				return shareRegState{}, false, nil
			}
			return *r.state, true, nil
		},
		writeKey: func(s shareRegState) error {
			r.writeAttempts++
			if r.writeErr != nil {
				return r.writeErr
			}
			cp := s
			r.state = &cp
			return nil
		},
		deleteKey: func() error {
			r.deleteAttempts++
			if r.deleteErr != nil {
				return r.deleteErr
			}
			r.state = nil
			return nil
		},
		logf: func(f string, a ...interface{}) { r.logs = append(r.logs, fmt.Sprintf(f, a...)) },
	}
}

// assertCommandFixed：登记命令串必须恰为「双引号绝对路径＋一个 --open-share」，无 %1。
func assertCommandFixed(t *testing.T, where, path, got string) {
	t.Helper()
	want := `"` + path + `" ` + openShareFlag
	if got != want {
		t.Fatalf("%s：命令串不符\n got=%q\nwant=%q", where, got, want)
	}
	if strings.Contains(got, "%1") {
		t.Fatalf("%s：命令串不得携带 %%1", where)
	}
	if !strings.HasPrefix(got, `"`) {
		t.Fatalf("%s：路径未双引号包裹", where)
	}
}

func TestEnsureShareProtocol(t *testing.T) {
	t.Run("缺失可登记_五值写全_命令无%1", func(t *testing.T) {
		r := &recShareReg{}
		if ok := ensureShareProtocol(launchPlain, r.ops()); !ok {
			t.Fatalf("缺失时应登记成功，got false；日志 %v", r.logs)
		}
		if r.writeAttempts != 1 {
			t.Fatalf("写入尝试应恰 1 次，got %d", r.writeAttempts)
		}
		s := expectedShareState(launchPlain)
		if r.state == nil || *r.state != s {
			t.Fatalf("写入内容与期望态不符：got %+v want %+v", r.state, s)
		}
		if r.state.defaultValue != "URL:Tao share" || r.state.urlProtocol != "" || r.state.owner != "tao-share-v1" {
			t.Fatalf("显示值/URL Protocol/Owner 不符：%+v", r.state)
		}
		assertCommandFixed(t, "登记命令", launchPlain, r.state.command)
	})
	t.Run("已是当前完整登记零写入", func(t *testing.T) {
		s := expectedShareState(launchPlain)
		r := &recShareReg{state: &s}
		if ok := ensureShareProtocol(launchPlain, r.ops()); !ok {
			t.Fatalf("已是当前应回 true，got false")
		}
		if r.writeAttempts != 0 {
			t.Fatalf("已是当前不得重写：写尝试 %d", r.writeAttempts)
		}
	})
	t.Run("启动器路径仅大小写不同视为当前零写入", func(t *testing.T) {
		s := expectedShareState(strings.ToUpper(launchPlain[:5]) + launchPlain[5:])
		r := &recShareReg{state: &s}
		if ok := ensureShareProtocol(launchPlain, r.ops()); !ok || r.writeAttempts != 0 {
			t.Fatalf("同路径不同大小写应零写入复用：ok=%v writes=%d", ok, r.writeAttempts)
		}
	})
	t.Run("本产品旧包路径可更新", func(t *testing.T) {
		old := expectedShareState(`C:\old place\` + LauncherExeName)
		r := &recShareReg{state: &old}
		if ok := ensureShareProtocol(launchPlain, r.ops()); !ok {
			t.Fatalf("自有旧登记应可更新，got false；日志 %v", r.logs)
		}
		if r.writeAttempts != 1 || r.state == nil || r.state.launcherPath != launchPlain {
			t.Fatalf("更新后应为当前启动器：writes=%d state=%+v", r.writeAttempts, r.state)
		}
		assertCommandFixed(t, "更新后命令", launchPlain, r.state.command)
	})
	t.Run("外来占用不覆盖不认领", func(t *testing.T) {
		for _, owner := range []string{"", "someone-else"} {
			f := shareRegState{defaultValue: "URL:Other", owner: owner, launcherPath: `C:\other\x.exe`, command: `setup.exe /q`}
			r := &recShareReg{state: &f}
			if ok := ensureShareProtocol(launchPlain, r.ops()); ok {
				t.Fatalf("外来登记不得报成功（owner=%q）", owner)
			}
			if r.writeAttempts != 0 || *r.state != f {
				t.Fatalf("外来登记必须原样保留：writes=%d state=%+v", r.writeAttempts, r.state)
			}
		}
	})
	t.Run("残留半截登记不认领", func(t *testing.T) {
		f := shareRegState{owner: shareOwnerMark, launcherPath: launchPlain, command: ""} // Owner 在命令缺
		r := &recShareReg{state: &f}
		if ok := ensureShareProtocol(launchPlain, r.ops()); ok || r.writeAttempts != 0 {
			t.Fatalf("半截登记不得认领：ok=%v writes=%d", ok, r.writeAttempts)
		}
		if *r.state != f {
			t.Fatalf("半截登记必须保留：%+v", r.state)
		}
	})
	t.Run("Owner对但LauncherPath空不认领", func(t *testing.T) {
		f := shareRegState{owner: shareOwnerMark, command: `"x" --open-share`}
		r := &recShareReg{state: &f}
		if ok := ensureShareProtocol(launchPlain, r.ops()); ok || r.writeAttempts != 0 {
			t.Fatalf("LauncherPath 空（对不上命令归属）不得认领：ok=%v writes=%d", ok, r.writeAttempts)
		}
	})
	t.Run("读失败不创建不更新", func(t *testing.T) {
		r := &recShareReg{readErr: errors.New("access denied")}
		if ok := ensureShareProtocol(launchPlain, r.ops()); ok {
			t.Fatalf("读失败不得报成功")
		}
		if r.writeAttempts != 0 {
			t.Fatalf("读失败不得尝试写入：writes=%d", r.writeAttempts)
		}
	})
	t.Run("写失败如实返回不重试", func(t *testing.T) {
		r := &recShareReg{writeErr: errors.New("registry locked")}
		if ok := ensureShareProtocol(launchPlain, r.ops()); ok {
			t.Fatalf("写失败不得假报成功")
		}
		if r.writeAttempts != 1 {
			t.Fatalf("写尝试应恰 1 次（不重试），got %d", r.writeAttempts)
		}
		if r.state != nil {
			t.Fatalf("写失败不得留下半成品：%+v", r.state)
		}
	})
	t.Run("奇路径命令串逐字符保留", func(t *testing.T) {
		assertCommandFixed(t, "奇路径命令", launchWeird, shareCommandFor(launchWeird))
	})
	t.Run("命令参数大小写变体不认领不覆盖", func(t *testing.T) {
		f := shareRegState{owner: shareOwnerMark, launcherPath: launchPlain,
			command: `"` + launchPlain + `" --OPEN-SHARE`} // 参数非法变体：4b1 严格 --open-share
		r := &recShareReg{state: &f}
		if ok := ensureShareProtocol(launchPlain, r.ops()); ok || r.writeAttempts != 0 || *r.state != f {
			t.Fatalf("参数变体不得认领不覆盖：ok=%v writes=%d state=%+v", ok, r.writeAttempts, r.state)
		}
	})
	t.Run("URLProtocol值缺失时可信归属应修复一次", func(t *testing.T) {
		f := shareRegState{defaultValue: shareDisplayValue, urlProtocol: "", urlProtocolPresent: false,
			owner: shareOwnerMark, launcherPath: launchPlain, command: shareCommandFor(launchPlain)}
		r := &recShareReg{state: &f}
		if ok := ensureShareProtocol(launchPlain, r.ops()); !ok {
			t.Fatalf("可信归属缺必需值应修复成功；日志 %v", r.logs)
		}
		if r.writeAttempts != 1 || r.state == nil || *r.state != expectedShareState(launchPlain) {
			t.Fatalf("缺 URL Protocol 值应恰修复一次并补全：writes=%d state=%+v", r.writeAttempts, r.state)
		}
	})
}

// rawShareRegOut：按真实适配器约定拼原始输出（真实脚本逐行 名=base64(UTF8)＋CRLF 结尾），
// 测试经 parse→ensure 全链，不手造最终状态绕开解析（首验退回第 1 条）。
func rawShareRegOut(s shareRegState) string {
	b := func(v string) string { return base64.StdEncoding.EncodeToString([]byte(v)) }
	flag := "0"
	if s.urlProtocolPresent {
		flag = "1"
	}
	return strings.Join([]string{
		"TAO=OK",
		"default=" + b(s.defaultValue),
		"url=" + b(s.urlProtocol),
		"urlpresent=" + b(flag),
		"owner=" + b(s.owner),
		"launcher=" + b(s.launcherPath),
		"command=" + b(s.command),
	}, "\n") + "\r\n"
}

func TestEnsureViaRawParse(t *testing.T) {
	ensure := func(t *testing.T, raw string) (*recShareReg, bool) {
		t.Helper()
		s, found, err := parseShareRegRead(raw, 0, nil)
		if err != nil {
			return nil, false // 读失败路径：调用方收到 err
		}
		if !found {
			return nil, false
		}
		r := &recShareReg{state: &s}
		return r, ensureShareProtocol(launchPlain, r.ops())
	}
	t.Run("URLProtocol存在空串_完整零写入", func(t *testing.T) {
		r, ok := ensure(t, rawShareRegOut(expectedShareState(launchPlain)))
		if !ok || r.writeAttempts != 0 {
			t.Fatalf("存在空串才是完整：ok=%v writes=%d logs=%v", ok, r.writeAttempts, r.logs)
		}
	})
	t.Run("缺URLProtocol值_恰修复一次", func(t *testing.T) {
		miss := expectedShareState(launchPlain)
		miss.urlProtocolPresent = false
		r, ok := ensure(t, rawShareRegOut(miss))
		if !ok || r.writeAttempts != 1 || *r.state != expectedShareState(launchPlain) {
			t.Fatalf("缺值应修复一次：ok=%v writes=%d state=%+v", ok, r.writeAttempts, r.state)
		}
	})
	t.Run("输出缺urlpresent字段_按读失败零写入", func(t *testing.T) {
		raw := strings.Replace(rawShareRegOut(expectedShareState(launchPlain)),
			"urlpresent="+base64.StdEncoding.EncodeToString([]byte("1"))+"\n", "", 1)
		r, ok := ensure(t, raw)
		if ok || r != nil {
			t.Fatalf("缺存在性字段必须按读失败处理，不得默认完整：ok=%v r=%v", ok, r)
		}
	})
}

func TestRemoveShareProtocolIfOwned(t *testing.T) {
	pkg := expectedShareState(launchPlain) // 本包当前启动器对应的完整登记
	t.Run("本包自有且对应当前包_移除这一个键", func(t *testing.T) {
		r := &recShareReg{state: &pkg}
		if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); !ok {
			t.Fatalf("自有登记应可移除；日志 %v", r.logs)
		}
		if r.deleteAttempts != 1 || r.state != nil {
			t.Fatalf("删除尝试应恰 1 次且现场已清：deletes=%d state=%+v", r.deleteAttempts, r.state)
		}
	})
	t.Run("登记指向别的包路径_零删除", func(t *testing.T) {
		moved := expectedShareState(`E:\elsewhere\` + LauncherExeName)
		r := &recShareReg{state: &moved}
		if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); ok {
			t.Fatalf("LauncherPath 对不上当前包不得删")
		}
		if r.deleteAttempts != 0 || r.state == nil || *r.state != moved {
			t.Fatalf("必须零删除零改动：deletes=%d state=%+v", r.deleteAttempts, r.state)
		}
	})
	t.Run("外来与无标记_零删除", func(t *testing.T) {
		for _, f := range []shareRegState{
			{owner: "", launcherPath: launchPlain, command: shareCommandFor(launchPlain)},      // 无标记
			{owner: "other", launcherPath: launchPlain, command: shareCommandFor(launchPlain)}, // 异包改过
		} {
			ff := f
			r := &recShareReg{state: &ff}
			if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); ok || r.deleteAttempts != 0 {
				t.Fatalf("归属不符必须零删除：ok=%v deletes=%d state=%+v", ok, r.deleteAttempts, r.state)
			}
		}
	})
	t.Run("读失败_零删除", func(t *testing.T) {
		r := &recShareReg{readErr: errors.New("boom")}
		if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); ok || r.deleteAttempts != 0 {
			t.Fatalf("读失败必须零删除：ok=%v deletes=%d", ok, r.deleteAttempts)
		}
	})
	t.Run("键本来就没有_零删除且不算失败", func(t *testing.T) {
		r := &recShareReg{}
		if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); !ok || r.deleteAttempts != 0 {
			t.Fatalf("键不在应回 true 且零删除：ok=%v deletes=%d", ok, r.deleteAttempts)
		}
	})
	t.Run("删除失败如实返回", func(t *testing.T) {
		r := &recShareReg{state: &pkg, deleteErr: errors.New("in use")}
		if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); ok || r.deleteAttempts != 1 {
			t.Fatalf("删除失败不得假报：ok=%v deletes=%d", ok, r.deleteAttempts)
		}
	})
	t.Run("命令参数大小写变体_零删除", func(t *testing.T) {
		f := shareRegState{owner: shareOwnerMark, launcherPath: launchPlain,
			command: `"` + launchPlain + `" --OPEN-SHARE`}
		r := &recShareReg{state: &f}
		if ok := removeShareProtocolIfOwned(launchPlain, r.ops()); ok || r.deleteAttempts != 0 || *r.state != f {
			t.Fatalf("参数变体不得删：ok=%v deletes=%d state=%+v", ok, r.deleteAttempts, r.state)
		}
	})
}

func TestScanShareProtocolOwned(t *testing.T) {
	ours := expectedShareState(launchPlain)
	if !scanShareProtocolOwned(launchPlain, (&recShareReg{state: &ours}).ops()) {
		t.Fatalf("本包自有登记应命中（仅此登记存在也能被发现）")
	}
	if scanShareProtocolOwned(launchPlain, (&recShareReg{}).ops()) {
		t.Fatalf("键不在不得命中")
	}
	foreign := shareRegState{owner: "other", launcherPath: launchPlain, command: shareCommandFor(launchPlain)}
	if scanShareProtocolOwned(launchPlain, (&recShareReg{state: &foreign}).ops()) {
		t.Fatalf("外来登记不得命中（确认清单只列本包自有）")
	}
	// 首验退回第 3 条：同归属但登记指向别的包路径——不得列进本包卸载清单
	elsewhere := expectedShareState(`E:\elsewhere\` + LauncherExeName)
	if scanShareProtocolOwned(launchPlain, (&recShareReg{state: &elsewhere}).ops()) {
		t.Fatalf("异包路径登记不得命中本包扫描")
	}
	if scanShareProtocolOwned(launchPlain, (&recShareReg{readErr: errors.New("x")}).ops()) {
		t.Fatalf("读失败不得命中（不假报存在）")
	}
}

func TestShareProtocolUninstallScanItems(t *testing.T) {
	only := UninstallScan{ShareProtocolFound: true}
	if !only.AnyFound() {
		t.Fatalf("仅协议登记存在也必须被 AnyFound 发现")
	}
	items := only.BuildUninstallItems()
	if len(items) != 1 || items[0] != shareProtocolUninstallLabel() {
		t.Fatalf("仅协议登记时清单应恰 1 项协议项：got %v", items)
	}
	mixed := UninstallScan{OwnDistroFound: true, ShareProtocolFound: true}
	got := mixed.BuildUninstallItems()
	if len(got) != 2 || got[1] != shareProtocolUninstallLabel() {
		t.Fatalf("混合清单应含协议项恰 1 次：got %v", got)
	}
	if (UninstallScan{}).AnyFound() {
		t.Fatalf("全空不得误报")
	}
}

// TestShareRegReadScriptOrder：真实 shareRegReadKey 脚本的结构窄检查（UX20-4b2 补做2）——
// 直接读 main_windows.go 里该函数的脚本源码段：URL Protocol 存在性（GetValueNames）必须在
// $k.Close() 之前读取缓存；Close 之后不得再调任何 $k 方法；urlpresent 输出的是缓存变量。
// 明确：这只是脚本结构检查（字符串断言），不冒充真注册表执行（真注册表未在 Windows 执行）。
func TestShareRegReadScriptOrder(t *testing.T) {
	src, err := os.ReadFile("main_windows.go")
	if err != nil {
		t.Fatalf("读 main_windows.go 失败：%v", err)
	}
	text := string(src)
	start := strings.Index(text, "func shareRegReadKey")
	if start < 0 {
		t.Fatalf("找不到 shareRegReadKey 函数")
	}
	end := strings.Index(text[start:], "\nfunc ")
	seg := text[start:]
	if end >= 0 {
		seg = text[start : start+end]
	}
	// 脚本体＝函数内反引号原始字面串
	bt1 := strings.Index(seg, "`")
	bt2 := strings.LastIndex(seg, "`")
	if bt1 < 0 || bt2 <= bt1 {
		t.Fatalf("找不到脚本体原始字面串")
	}
	script := seg[bt1+1 : bt2]
	lines := strings.Split(script, "\n")
	closeLine := -1
	for i, ln := range lines {
		if strings.Contains(ln, "$k.Close()") {
			closeLine = i
			break
		}
	}
	if closeLine < 0 {
		t.Fatalf("脚本里找不到 $k.Close()")
	}
	if n := strings.Count(script, "$k.Close()"); n != 1 {
		t.Fatalf("$k.Close() 应恰 1 次，got %d", n)
	}
	if gn := strings.Count(script, "GetValueNames"); gn != 1 {
		t.Fatalf("GetValueNames 应恰 1 次，got %d", gn)
	}
	for i, ln := range lines {
		if i > closeLine && strings.Contains(ln, "$k.") {
			t.Fatalf("Close 之后（第 %d 行）不得再调 $k 方法：%q", i+1, strings.TrimSpace(ln))
		}
	}
	gnLine := -1
	for i, ln := range lines {
		if strings.Contains(ln, "GetValueNames") {
			gnLine = i
			break
		}
	}
	if gnLine >= closeLine {
		t.Fatalf("GetValueNames（第 %d 行）必须在 $k.Close()（第 %d 行）之前缓存存在性", gnLine+1, closeLine+1)
	}
	if !strings.Contains(lines[gnLine], "$p=") {
		t.Fatalf("存在性必须读进缓存变量 $p：%q", strings.TrimSpace(lines[gnLine]))
	}
	for _, ln := range lines[closeLine:] {
		if strings.Contains(ln, "urlpresent") {
			if !strings.Contains(ln, "(E $p)") || strings.Contains(ln, "GetValueNames") {
				t.Fatalf("urlpresent 输出必须用缓存变量 $p、不得现调句柄：%q", strings.TrimSpace(ln))
			}
		}
	}
}

func TestParseShareRegRead(t *testing.T) {
	b := func(v string) string { return base64.StdEncoding.EncodeToString([]byte(v)) }
	t.Run("ABSENT_键确实不存在", func(t *testing.T) {
		s, found, err := parseShareRegRead("TAO=ABSENT\r\n", 0, nil)
		if err != nil || found || s != (shareRegState{}) {
			t.Fatalf("ABSENT 应＝不存在且无错：found=%v err=%v s=%+v", found, err, s)
		}
	})
	t.Run("OK_值解码含空格中文单引号", func(t *testing.T) {
		out := strings.Join([]string{
			"TAO=OK",
			"default=" + b("URL:Tao share"),
			"url=" + b(""),
			"urlpresent=" + b("1"),
			"owner=" + b("tao-share-v1"),
			"launcher=" + b(launchWeird),
			"command=" + b(shareCommandFor(launchWeird)),
		}, "\n")
		s, found, err := parseShareRegRead(out+"\r\n", 0, nil)
		if err != nil || !found {
			t.Fatalf("OK 应解出存在且无错：found=%v err=%v", found, err)
		}
		want := expectedShareState(launchWeird)
		if s != want {
			t.Fatalf("解码值不符：got %+v want %+v", s, want)
		}
	})
	t.Run("urlpresent为0_缺值状态照实解析", func(t *testing.T) {
		out := strings.Join([]string{
			"TAO=OK",
			"default=" + b("URL:Tao share"),
			"url=" + b(""),
			"urlpresent=" + b("0"),
			"owner=" + b("tao-share-v1"),
			"launcher=" + b(launchPlain),
			"command=" + b(shareCommandFor(launchPlain)),
		}, "\n")
		s, found, err := parseShareRegRead(out, 0, nil)
		if err != nil || !found || s.urlProtocolPresent {
			t.Fatalf("urlpresent=0 应照实解析为缺值：found=%v err=%v present=%+v", found, err, s.urlProtocolPresent)
		}
	})
	t.Run("非法存在性标志_按读失败", func(t *testing.T) {
		out := strings.Join([]string{
			"TAO=OK",
			"default=" + b("URL:Tao share"),
			"url=" + b(""),
			"urlpresent=" + b("2"),
			"owner=" + b("tao-share-v1"),
			"launcher=" + b(launchPlain),
			"command=" + b(shareCommandFor(launchPlain)),
		}, "\n")
		if _, _, err := parseShareRegRead(out, 0, nil); err == nil {
			t.Fatalf("非法标志（非0/1）不得当完整")
		}
	})
	t.Run("ERROR或非零码_读失败不是不存在", func(t *testing.T) {
		if _, found, err := parseShareRegRead("TAO=ERROR", 1, nil); err == nil || found {
			t.Fatalf("ERROR(rc=1) 应按读失败处理：found=%v err=%v", found, err)
		}
		if _, found, err := parseShareRegRead("TAO=ABSENT", 1, nil); err == nil || found {
			t.Fatalf("非零码的 ABSENT 不得当键不存在：found=%v err=%v", found, err)
		}
		if _, found, err := parseShareRegRead("", 0, errors.New("exec fail")); err == nil || found {
			t.Fatalf("调用失败应按读失败处理：found=%v err=%v", found, err)
		}
	})
	t.Run("输出残缺_按读失败保护", func(t *testing.T) {
		if _, _, err := parseShareRegRead("垃圾输出", 0, nil); err == nil {
			t.Fatalf("认不出的输出不得当不存在")
		}
		if _, _, err := parseShareRegRead("TAO=OK\ndefault="+b("x"), 0, nil); err == nil {
			t.Fatalf("缺字段不得当完整状态")
		}
		if _, _, err := parseShareRegRead("TAO=OK\ndefault=!!!", 0, nil); err == nil {
			t.Fatalf("坏 base64 不得静默")
		}
	})
}
