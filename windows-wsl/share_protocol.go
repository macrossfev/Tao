package main

// share_protocol.go — Windows share 专用协议（tao-share://open）的用户级登记、归属保护与
// 生命周期清理判定逻辑（UX20-4b2，2026-12-20）。纯逻辑层，无 build tag，Linux 上可表驱动
// 测试（同 core.go／folder_entry.go／open_share.go 口径，README 四十.34.4）；注册表读写经
// shareRegOps 回调注入，Windows 真适配器在 main_windows.go realShareRegOps()（PowerShell＋
// Microsoft.Win32.Registry，只碰 HKCU\Software\Classes\tao-share——不用 HKLM、不提权、
// 不遍历其它树）。本班只做登记生命周期；协议固定一个动作，URL 固定 tao-share://open
// （网页按钮另班，不接前端）。
//
// 规格（UX20-4b2 工单「方案定稿」）：
//   - shell\open\command＝完整绝对启动器路径双引号包裹＋一个 --open-share，故意不附 %1：
//     任何 URI 参数都不进启动器，原生入口仍只处理固定 share（4b1 严格参数规则不变），
//     不把 URI 当命令执行；
//   - 归属保护（读取失败≠不存在的已验原则，同 UX20-4a）：键不存在才创建；已有键只有
//     Owner 完全匹配且现有 command 恰为登记内 LauncherPath 对应的固定 --open-share 命令
//     才视为本产品可更新；无标记／不一致／读取失败一律保留，日志报冲突或失败，不覆盖、
//     不假报成功；已是当前完整登记则零写入；写入失败如实返回，不重试，残留的不确定
//     状态（半截登记 command 对不上）下一轮也不会被认领。

import (
	"encoding/base64"
	"fmt"
	"strings"
)

// 登记常量（UX20-4b2 工单规格1：scheme、显示值、登记位置全部固定）。
const (
	shareScheme        = "tao-share"                  // 专用 scheme（只做一个动作，不接任意路径/命令）
	shareProtocolPath  = `Software\Classes\tao-share` // 登记键路径（唯一位置：HKCU 下）
	shareOwnerMark     = "tao-share-v1"               // 本产品自有标记值 Owner
	shareDisplayValue  = "URL:Tao share"              // 键默认值（显示值）
	shareURLProtocol   = ""                           // URL Protocol 值（固定空字符串）
	shareOpenURL       = shareScheme + "://open"      // 供未来按钮使用的固定 URL（本班不接前端）
	shareCommandSubKey = `shell\open\command`         // 命令子键（值名＝默认值）
)

// shareRegState：登记键的判定值（shell\open\command 子键默认值拍平成 command 字段）。
type shareRegState struct {
	defaultValue       string // 键默认值（显示值）
	urlProtocol        string // URL Protocol 值
	urlProtocolPresent bool   // URL Protocol 值是否存在（存在空串才是完整；缺值＝不完整，UX20-4b2 补做）
	owner              string // Owner 标记值
	launcherPath       string // LauncherPath 标记值（当次完整启动器路径）
	command            string // shell\open\command 子键默认值
}

// shareRegOps：注册表读写回调。真实现＝main_windows.go realShareRegOps()；测试注入记录桩。
// readKey 三态：err≠nil＝读取失败（不是不存在）；found=false 且 err=nil＝键确实不存在；
// found=true＝键在（缺的值回空串）。
type shareRegOps struct {
	readKey   func() (shareRegState, bool, error)
	writeKey  func(state shareRegState) error
	deleteKey func() error
	logf      func(format string, args ...interface{})
}

// shareCommandFor：登记命令串——完整绝对启动器路径双引号包裹＋一个 --open-share；故意
// 不带 %1（任何 URI 参数都不进启动器）。注册表命令串由系统按引号拆分，不经 shell 再解释；
// 路径含空格/中文/单引号原样保留（PowerShell 侧文本一律 base64 传递，见 realShareRegOps）。
func shareCommandFor(launcherPath string) string {
	return `"` + launcherPath + `" ` + openShareFlag
}

// expectedShareState：当前包对应的完整登记（写入的目标态、比较的基准态）。完整＝URL
// Protocol 值存在且为空串（urlProtocolPresent 必须 true——缺这个必需值协议无法被 Windows
// 按 URL 处理，UX20-4b2 首验退回第 1 条）。
func expectedShareState(launcherPath string) shareRegState {
	return shareRegState{
		defaultValue:       shareDisplayValue,
		urlProtocol:        shareURLProtocol,
		urlProtocolPresent: true,
		owner:              shareOwnerMark,
		launcherPath:       launcherPath,
		command:            shareCommandFor(launcherPath),
	}
}

// ownShareCommand：command 是否本产品固定命令形态——引号/空格结构与固定参数 --open-share
// 严格字面匹配（大小写变体如 --OPEN-SHARE 一律不算：4b1 严格匹配 --open-share，变体会落
// 到旧启动路径），仅其中双引号内的启动器路径按 Windows 路径惯例不区分大小写。
func ownShareCommand(command, launcherPath string) bool {
	const tail = ` ` + openShareFlag
	if !strings.HasSuffix(command, tail) || !strings.HasPrefix(command, `"`) {
		return false
	}
	head := strings.TrimSuffix(command, tail) // 形如 `"C:\...\Tao工作台.exe"`（收尾引号保留在 head）
	if len(head) < 2 || !strings.HasSuffix(head, `"`) {
		return false
	}
	inner := head[1 : len(head)-1]
	return inner != "" && strings.EqualFold(inner, launcherPath)
}

// ownableShareState：已有登记是否本产品自有、可更新——Owner 完全匹配且现有 command 恰
// 为登记内 LauncherPath 对应的固定 --open-share 命令（ownShareCommand 严格形态；路径大小写
// 差异可复用，参数变体不认领）。URL Protocol 值缺失不影响归属判定（可信归属照常修复一次）。
// LauncherPath 为空＝对不上；残留半截登记 command 形态对不上，一律不认领。
func ownableShareState(s shareRegState) bool {
	if s.owner != shareOwnerMark || s.launcherPath == "" {
		return false
	}
	return ownShareCommand(s.command, s.launcherPath)
}

// sameShareState：完整逐项相等（Windows 路径不分大小写：launcherPath 按 EqualFold、
// command 按固定形态匹配（参数严格字面）；其余值精确比较；URL Protocol 存在性必须一致
// ——存在空串才是完整，缺值＝不完整＝要修复）。已是当前完整登记＝零写入。
func sameShareState(a, b shareRegState) bool {
	return a.defaultValue == b.defaultValue && a.urlProtocol == b.urlProtocol &&
		a.urlProtocolPresent == b.urlProtocolPresent && a.owner == b.owner &&
		strings.EqualFold(a.launcherPath, b.launcherPath) &&
		ownShareCommand(a.command, b.launcherPath)
}

// ensureShareProtocol：维护 HKCU share 协议登记（安装收尾两路径与日常启动两开窗路径共用的
// 小 helper；--open-share 本身不登记、不进安装/日常启动分支）。launcherPath＝当前包目录＋
// LauncherExeName（调用方已确认文件存在，不回退把安装器当启动器）。返回 true＝结束时登记
// 为当前完整登记；false＝未维护成（冲突/读失败/写失败），日志已说清，不覆盖不假报成功；
// 失败不拦调用方（原 Tao 使用照常）。
func ensureShareProtocol(launcherPath string, ops shareRegOps) bool {
	want := expectedShareState(launcherPath)
	cur, found, err := ops.readKey()
	if err != nil {
		// 读失败≠不存在：状态不可确定，保护优先——不创建、不更新、不假报
		ops.logf("share协议登记状态读不出（%v）——无法确认存在与否，不创建不更新，本处未维护成功", err)
		return false
	}
	if !found {
		// 键不存在才创建；写入失败如实返回，不无限重试
		if wErr := ops.writeKey(want); wErr != nil {
			ops.logf("share协议登记写入未成功（%v）——不重试不假报", wErr)
			return false
		}
		ops.logf("share协议登记已创建：%s（命令 %s）", shareProtocolPath, want.command)
		return true
	}
	if sameShareState(cur, want) {
		ops.logf("share协议登记已是当前登记，保持不动（launcher %s）", cur.launcherPath)
		return true // 幂等：零写入
	}
	if ownableShareState(cur) {
		// 本产品自有旧登记（如包目录搬迁后的旧路径）：整键更新为当前登记
		if wErr := ops.writeKey(want); wErr != nil {
			ops.logf("share协议登记更新未成功（%v）——不重试不假报", wErr)
			return false
		}
		ops.logf("share协议登记已更新：%s（%s → %s）", shareProtocolPath, cur.launcherPath, launcherPath)
		return true
	}
	// 无标记/不一致：别人家的或残缺登记——保留不动，日志报冲突
	ops.logf("share协议登记非本产品所有或与标记不符（owner=%q launcher=%q command=%q），保留不动不覆盖",
		cur.owner, cur.launcherPath, cur.command)
	return false
}

// scanShareProtocolOwned：卸载扫描用——登记存在、是本产品自有（ownableShareState 成立）、
// 且登记内 LauncherPath 对应当前包的启动器，三条同时成立才算命中；仅本包此登记存在时
// 也能被发现为卸载确认清单的一项。同归属但异包路径不命中（不列进本包清单）；读取失败＝
// 不命中（不假报存在；执行段会重新读取确认，读失败照样零删除）。
func scanShareProtocolOwned(pkgLauncherPath string, ops shareRegOps) bool {
	s, found, err := ops.readKey()
	return err == nil && found && ownableShareState(s) &&
		strings.EqualFold(s.launcherPath, pkgLauncherPath)
}

// shareProtocolUninstallLabel：卸载确认框与完成框里这一项的人可读说法（同口径）。
func shareProtocolUninstallLabel() string {
	return "share打开协议登记（HKCU\\" + shareProtocolPath + "）"
}

// removeShareProtocolIfOwned：卸载执行段——重新读取确认归属（Owner/command/LauncherPath
// 匹配，且 LauncherPath 对应当前包的启动器）才移除这一个键；其它包／用户改过／无标记／
// 读取失败一律保留（返回 false，零删除）。键本来就没有＝清理目标已达成（true）。禁止清
// 全部 Classes 或其它协议，不触旧版无关项。
func removeShareProtocolIfOwned(pkgLauncherPath string, ops shareRegOps) bool {
	cur, found, err := ops.readKey()
	if err != nil {
		ops.logf("share协议登记状态读不出（%v）——卸载零删除", err)
		return false
	}
	if !found {
		ops.logf("share协议登记不在：无需删除")
		return true
	}
	if !ownableShareState(cur) || !strings.EqualFold(cur.launcherPath, pkgLauncherPath) {
		ops.logf("share协议登记非本包所有（owner=%q launcher=%q ≠ 当前包 %q）——保留不删",
			cur.owner, cur.launcherPath, pkgLauncherPath)
		return false
	}
	if dErr := ops.deleteKey(); dErr != nil {
		ops.logf("share协议登记删除未成功（%v）——如实报告，不重试", dErr)
		return false
	}
	ops.logf("share协议登记已移除：%s", shareProtocolPath)
	return true
}

// parseShareRegRead：解析真适配器 readKey 的输出协议（纯函数，Linux 可测）。
// 输出首行 TAO=ABSENT／TAO=OK／TAO=ERROR；OK 后每行「名=base64(UTF8)」；退出码 0＝
// ABSENT/OK、非 0＝ERROR。回（状态, 键是否存在, 错误）：err≠nil＝读取失败（不是不存在）。
// 不依赖任何本地化文本；解析不出、码不对一律按读失败处理（保护优先）。
func parseShareRegRead(out string, rc int, callErr error) (shareRegState, bool, error) {
	lines := strings.Split(strings.ReplaceAll(out, "\x00", ""), "\n")
	first := ""
	for _, ln := range lines {
		if t := strings.TrimSpace(ln); t != "" {
			first = t
			break
		}
	}
	fail := func() (shareRegState, bool, error) {
		return shareRegState{}, false, fmt.Errorf("注册表读取失败（rc=%d err=%v 首行=%q）", rc, callErr, first)
	}
	if callErr != nil || rc != 0 {
		return fail()
	}
	if first == "TAO=ABSENT" {
		return shareRegState{}, false, nil
	}
	if first != "TAO=OK" {
		return fail()
	}
	var s shareRegState
	seen := map[string]bool{}
	for _, ln := range lines {
		ln = strings.TrimSpace(ln)
		name, val, ok := strings.Cut(ln, "=")
		if !ok || name == "TAO" {
			continue
		}
		raw, dErr := base64.StdEncoding.DecodeString(val)
		if dErr != nil {
			return shareRegState{}, false, fmt.Errorf("注册表读取输出解析失败（%s: %v）", name, dErr)
		}
		switch name {
		case "default":
			s.defaultValue, seen["default"] = string(raw), true
		case "url":
			s.urlProtocol, seen["url"] = string(raw), true
		case "urlpresent":
			if string(raw) != "0" && string(raw) != "1" {
				return shareRegState{}, false, fmt.Errorf("注册表读取输出非法存在性标志（%q）", string(raw))
			}
			s.urlProtocolPresent, seen["urlpresent"] = string(raw) == "1", true
		case "owner":
			s.owner, seen["owner"] = string(raw), true
		case "launcher":
			s.launcherPath, seen["launcher"] = string(raw), true
		case "command":
			s.command, seen["command"] = string(raw), true
		}
	}
	if !(seen["default"] && seen["url"] && seen["urlpresent"] && seen["owner"] && seen["launcher"] && seen["command"]) {
		return shareRegState{}, false, fmt.Errorf("注册表读取输出缺字段（首行=%q）", first)
	}
	return s, true, nil
}
