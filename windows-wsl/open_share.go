package main

// open_share.go — Windows 启动器「打开工作文件夹」固定入口的判定与接线逻辑（UX20-4b1，2026-12-20）。
// 纯逻辑层，无 build tag，Linux 上可表驱动测试（口径同 core.go／folder_entry.go，README 四十.34.4）。
// 平台动作只有注入的 open 回调一个（真实现＝main_windows.go openURL，ShellExecuteW「open」，
// 不经 cmd/PowerShell/explorer 字符串拼接）；不造通用 CLI 框架，不新增依赖。
//
// 规格（UX20-4b1 工单，R4 第一步——只打开当前 share，不注册协议、不接浏览器唤起）：
//   - 命令行恰为单个 --open-share 才执行打开：目标固定 WorkspaceUNC()（当前发行版 /share），
//     open 回调恰调 1 次；回调回 false 即报错（不声称窗口一定已呈现／失败）。
//   - 一切其它形态——多参数、与 --install/--uninstall/--stop/--install-prereq 混用、重复、
//     --open-share=xxx 带值、以 --open-share 开头的拼错参数——一律按本分支认领（handled），
//     报错、零回调、零动作、绝不回落日常启动（防止误启动成旧的启动/安装流程）。
//   - 命令行里完全没有 --open-share 系参数 → handled=false，旧启动路径原样。
//   - 本分支不安装、不停止、不卸载、不提权、不维护桌面入口、不等资源管理器窗口关闭。

import (
	"fmt"
	"strings"
)

// openShareFlag：严格固定动作参数（只能单独出现）。
const openShareFlag = "--open-share"

// claimOpenShare：命令行里有没有 --open-share 系参数（精确相等或以其为前缀的拼错/带值形态）。
func claimOpenShare(args []string) bool {
	for _, a := range args {
		if strings.HasPrefix(a, openShareFlag) {
			return true
		}
	}
	return false
}

// handleOpenShare：--open-share 分支判定（UX20-4b1）。回（handled, err）：
//   - handled=false：命令行没有本分支参数——main 照旧走旧 flagMode 扫描/ResolveMode；
//   - handled=true：本分支认领（合法请求或拒绝）——main 必须就此返回，绝不进旧模式分发。
//     合法请求 err=nil（打开请求已发出）；其余形态 err 非 nil（含回调失败原样上报）。
func handleOpenShare(args []string, open func(target string) bool) (bool, error) {
	if !claimOpenShare(args) {
		return false, nil
	}
	if len(args) != 1 || args[0] != openShareFlag {
		return true, fmt.Errorf("%s 用法错误：本参数只能单独使用，不接受任何其他参数"+
			"（与 --install/--uninstall/--stop/--install-prereq 混用、重复或 --open-share=xxx 均无效）", openShareFlag)
	}
	target := WorkspaceUNC()
	if !open(target) {
		return true, fmt.Errorf("%s：向系统发出打开请求未被接受（目标 %s）", openShareFlag, target)
	}
	return true, nil
}
