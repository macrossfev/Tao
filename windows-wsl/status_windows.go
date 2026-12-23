//go:build windows

// status_windows.go — 原生 Win32 小状态窗（W-WSL-2；J 真机「双击无反应」案）。
// 双击后立刻弹出（建窗毫秒级，先建窗再返回主流程），实时刷新当前步骤文本；
// 打开浏览器后由主流程关窗。纯标准库 syscall：窗口线程 LockOSThread 自转消息泵，
// 主线程跨线程 SetWindowTextW 刷新；WM_CLOSE 经 PostMessage 从主线程投递关窗。

package main

import (
	"runtime"
	"syscall"
	"unsafe"
)

var (
	procRegisterClassEx = modUser32.NewProc("RegisterClassExW")
	procCreateWindowEx  = modUser32.NewProc("CreateWindowExW")
	procDefWindowProc   = modUser32.NewProc("DefWindowProcW")
	procGetMessage      = modUser32.NewProc("GetMessageW")
	procTranslateMsg    = modUser32.NewProc("TranslateMessage")
	procDispatchMsg     = modUser32.NewProc("DispatchMessageW")
	procPostQuitMessage = modUser32.NewProc("PostQuitMessage")
	procSetWindowText   = modUser32.NewProc("SetWindowTextW")
	procPostMessage     = modUser32.NewProc("PostMessageW")
	procDestroyWindow   = modUser32.NewProc("DestroyWindow")
	procShowWindow      = modUser32.NewProc("ShowWindow")
	procGetModuleHandle = modKernel32.NewProc("GetModuleHandleW")
)

const (
	wmClose      = 0x0010
	wmDestroy    = 0x0002
	wsExTopmost  = 0x00000008
	wsCaption    = 0x00C00000
	wsSysMenu    = 0x00080000
	wsChild      = 0x40000000
	wsVisible    = 0x10000000
	swShow       = 5
	cwUseDefault = uintptr(0x80000000) // CW_USEDEFAULT（int32 最小值的位型）
	statusWndCls = StatusWindowClass   // 由 product.json 生成（core_names.go）
	statusWndW   = 440
	statusWndH   = 180
)

type wndClassEx struct {
	CbSize, Style                                                                  uint32
	LpfnWndProc                                                                    uintptr
	CbClsExtra, CbWndExtra                                                         int32
	HInstance, HIcon, HCursor, HbrBackground, LpszMenuName, LpszClassName, HIconSm uintptr
}

type msgStruct struct {
	Hwnd     uintptr
	Message  uint32
	_        uint32
	WParam   uintptr
	LParam   uintptr
	Time     uint32
	_        uint32
	PtX, PtY int32
}

var (
	statusHwnd     uintptr
	statusTextHwnd uintptr
)

func statusWndProc(hwnd, msg, wp, lp uintptr) uintptr {
	switch msg {
	case wmClose:
		procDestroyWindow.Call(hwnd)
		return 0
	case wmDestroy:
		procPostQuitMessage.Call(0)
		return 0
	}
	r, _, _ := procDefWindowProc.Call(hwnd, msg, wp, lp)
	return r
}

// statusWindowStart：建状态窗＋启动消息泵（独立锁线程）。返回时窗口已建好（0.5 秒内可见）。
func statusWindowStart(title string) {
	ready := make(chan struct{})
	go func() {
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()
		hInst, _, _ := procGetModuleHandle.Call(0)
		var wc wndClassEx
		wc.CbSize = uint32(unsafe.Sizeof(wc))
		wc.LpfnWndProc = syscall.NewCallback(statusWndProc)
		wc.HInstance = hInst
		wc.HbrBackground = 6 // (HBRUSH)(COLOR_WINDOW+1)
		wc.LpszClassName = utf16Ptr(statusWndCls)
		// 类已注册（重复启动）返回 0＋ERROR_CLASS_ALREADY_EXISTS：无害，接着建窗
		procRegisterClassEx.Call(uintptr(unsafe.Pointer(&wc)))
		hwnd, _, _ := procCreateWindowEx.Call(
			uintptr(wsExTopmost), utf16Ptr(statusWndCls), utf16Ptr(title),
			uintptr(wsCaption|wsSysMenu),
			cwUseDefault, cwUseDefault, statusWndW, statusWndH,
			0, 0, hInst, 0)
		if hwnd == 0 {
			close(ready)
			return
		}
		th, _, _ := procCreateWindowEx.Call(0, utf16Ptr("STATIC"), utf16Ptr(StepCheckEnv),
			uintptr(wsChild|wsVisible), 16, 16, statusWndW-32, statusWndH-48, hwnd, 0, hInst, 0)
		statusHwnd = hwnd
		statusTextHwnd = th
		procShowWindow.Call(hwnd, uintptr(swShow))
		close(ready)
		var m msgStruct
		for {
			r, _, _ := procGetMessage.Call(uintptr(unsafe.Pointer(&m)), 0, 0, 0)
			if r == 0 {
				return
			}
			procTranslateMsg.Call(uintptr(unsafe.Pointer(&m)))
			procDispatchMsg.Call(uintptr(unsafe.Pointer(&m)))
		}
	}()
	<-ready
}

// statusUpdate：刷新步骤文本（主线程跨线程调用，SetWindowTextW 线程安全）。
func statusUpdate(text string) {
	if statusTextHwnd != 0 {
		procSetWindowText.Call(statusTextHwnd, utf16Ptr(text))
	}
}

// statusWindowClose：关状态窗（PostMessage WM_CLOSE 给窗口线程；没开过＝空操作）。
func statusWindowClose() {
	if statusHwnd != 0 {
		procPostMessage.Call(statusHwnd, uintptr(wmClose), 0, 0)
		statusHwnd = 0
		statusTextHwnd = 0
	}
}
