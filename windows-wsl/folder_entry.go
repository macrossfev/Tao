package main

// folder_entry.go — 桌面「工作文件夹」入口的无损幂等维护决策逻辑（UX20-4a，2026-12-20）。
// 纯状态判断与动作选择；平台操作（mklink /D、PowerShell 建/读 .lnk）经 folderOps 回调注入，
// Linux 上可表驱动测试（同 core.go 纯逻辑层口径，README 四十.34.4）；Windows 真操作在
// main_windows.go realFolderOps() 接线。不造通用快捷方式框架，只服务这一个入口。
//
// 红线（UX20-4a 工单规格3，protect-user-data-first）：
//   - 入口已存在且认得出是当前目标——原样保留（含目标暂不可达的悬空链接：Readlink 按
//     链接本身读，不需要目标可达）；
//   - 目录/文件/读不出目标的链接——不删不覆盖；同名单纯同名不认作自己所有；
//   - .lnk 同名冲突（异目标/读不出）——保留不覆盖，日志说清冲突，不假报成功；
//   - 全程零删除、零数据迁移；失败只记日志回 false，可反复调用（幂等，同目标不重建）。

import (
	"os"
	"path/filepath"
	"strings"
)

// folderOps：平台操作回调。真实现见 main_windows.go realFolderOps()；测试注入记录桩。
type folderOps struct {
	lstat     func(p string) (os.FileInfo, error) // 按「链接本身」判存在（同 DesktopEntryPresent 口径，悬空也算在）
	readlink  func(p string) (string, error)      // 读目录链接目标；悬空链接也能读出
	mkLinkDir func(link, target string) error     // mklink /D 建目录链接；无权限等失败回 err
	createLnk func(lnkPath, target string) error  // PowerShell 建工作文件夹 .lnk
	readLnk   func(lnkPath string) (string, bool) // 读 .lnk 的 TargetPath；ok=false＝读不出
	logf      func(format string, args ...interface{})
}

// psQuote：PowerShell 单引号字面量转义——路径含空格、中文、单引号都不破坏参数
// （单引号成对翻倍，单引号串内其余字符皆字面）。集中转义，禁止裸路径拼成可执行语句。
func psQuote(s string) string {
	return "'" + strings.ReplaceAll(s, "'", "''") + "'"
}

// sameFolderTarget：两处目标是否同一处。Windows 路径不区分大小写，按 EqualFold 判；
// 只用于「认出是自己人」的保留判断——认不出一律按别人家的处理（保留不动）。
func sameFolderTarget(a, b string) bool {
	return strings.EqualFold(a, b)
}

// maintainFolderEntry：维护桌面「工作文件夹」入口——FolderLinkName 目录链接优先（沿用
// T-RUST-6 形态），FolderShortcutName .lnk 回退；target 由 WorkspaceUNC() 给出。
// 返回 true＝结束时桌面上有一个确认指向 target 的入口；false＝没维护成（被占用/冲突/失败），
// 日志里已说清，绝不假报成功。任何情况下都不删不覆盖既有条目。
func maintainFolderEntry(desktop, target string, ops folderOps) bool {
	p := filepath.Join(desktop, FolderLinkName)
	fi, err := ops.lstat(p)
	if err != nil {
		if !os.IsNotExist(err) {
			// 读失败（权限等）≠ 不存在：状态不可确定，保护优先——不建、不回退写、不假报
			ops.logf("工作文件夹入口状态读不出（%s：%v）——无法确认存在与否，不创建不回退，本处未维护成功", p, err)
			return false
		}
		// 入口缺失才尝试新建目录链接（Lstat 报 IsNotExist 才算真没有；误判形态见 core.go pathExists 注）
		mkErr := ops.mkLinkDir(p, target)
		if mkErr == nil {
			ops.logf("桌面真目录链接已就位：%s（指向 %s）", p, target)
			return true
		}
		ops.logf("mklink /D 未成功（%v）——回退为 .lnk 快捷方式", mkErr)
	} else if fi.Mode()&os.ModeSymlink != 0 {
		if cur, rErr := ops.readlink(p); rErr == nil {
			if sameFolderTarget(cur, target) {
				ops.logf("工作文件夹入口已是当前目标，保持不动：%s（→ %s）", p, cur)
				return true // 幂等；含悬空（目标暂不可达）的同目标链接——不误删
			}
			ops.logf("桌面已有同名目录链接但指向别处（%s → %s），保留不动，尝试 .lnk 回退", p, cur)
		} else {
			ops.logf("桌面已有同名链接但读不出目标（%s：%v），按不认识的链接保留，尝试 .lnk 回退", p, rErr)
		}
	} else {
		ops.logf("桌面已有同名文件/目录（%s），不是本产品的链接，保留不动，尝试 .lnk 回退", p)
	}
	return maintainFolderLnk(desktop, target, ops)
}

// maintainFolderLnk：.lnk 回退段——只在目录链接入口没维护成时走；同名 .lnk 已存在时
// 只认目标不认名字：确认指向当前 share 则保留，其余或读不出都保留不覆盖。
func maintainFolderLnk(desktop, target string, ops folderOps) bool {
	q := filepath.Join(desktop, FolderShortcutName)
	if _, err := ops.lstat(q); err == nil {
		if cur, ok := ops.readLnk(q); ok && sameFolderTarget(cur, target) {
			ops.logf("工作文件夹快捷方式已是当前目标，保持不动：%s（→ %s）", q, cur)
			return true
		}
		ops.logf("桌面已有同名 .lnk（%s）但读不出或指向别处——按同名不认领原则保留不覆盖；工作文件夹入口未维护成功", q)
		return false
	} else if !os.IsNotExist(err) {
		// 读失败 ≠ 不存在：CreateShortcut+Save 会覆盖状态读不出的已存在入口——不写入
		ops.logf("工作文件夹快捷方式状态读不出（%s：%v）——无法确认存在与否，不写入不覆盖，本处未维护成功", q, err)
		return false
	}
	if cErr := ops.createLnk(q, target); cErr == nil {
		ops.logf("桌面快捷方式已就位：%s（指向 %s）", q, target)
		return true
	} else {
		ops.logf("WARN: 建工作文件夹快捷方式未成功（%v，lnk=%s）——不影响使用，可手动建（包内附「映射工作文件夹到桌面.bat」）", cErr, q)
	}
	return false
}
