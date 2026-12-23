//go:build windows

// log_windows.go — 全程落盘日志＋panic 兜底（W-WSL-2；J 真机「双击无反应」案）。
// 程序一启动（main 第一行）就开日志；首选 %LOCALAPPDATA%\Tao\launcher.log，
// 打不开依次回退 exe 同目录、%TEMP%。每一步的入参、命令、退出码、输出与耗时都进日志；
// 任何 panic 用 recover 捕获、写堆栈并弹中文错误框——绝不静默退出。

package main

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"time"
)

var (
	logMu   sync.Mutex
	logFile *os.File
	logPath string
)

// openLog：开日志文件（main 第一行调用）；logPath 供报错框展示。
func openLog(exeDir string) {
	var cands []string
	if p := LogPath(os.Getenv("LOCALAPPDATA")); p != "" {
		cands = append(cands, p)
	}
	if exeDir != "" {
		cands = append(cands, filepath.Join(exeDir, LogFileName))
	}
	if t := os.TempDir(); t != "" {
		cands = append(cands, filepath.Join(t, Slug+"-launcher.log"))
	}
	for _, p := range cands {
		_ = os.MkdirAll(filepath.Dir(p), 0755)
		f, err := os.OpenFile(p, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0644)
		if err == nil {
			logFile = f
			logPath = p
			return
		}
	}
	// 三个候选都打不开：日志不可用（报错框里就不带日志路径，功能照常）
}

func logf(format string, args ...interface{}) {
	logMu.Lock()
	defer logMu.Unlock()
	line := fmt.Sprintf("[%s] %s\n", time.Now().Format("2006-01-02 15:04:05.000"), fmt.Sprintf(format, args...))
	if logFile != nil {
		_, _ = logFile.WriteString(line)
	}
}

// logOutput：子进程输出进日志；wsl.exe 系 UTF-16LE 输出的 NUL 自动去掉，超长截断。
func logOutput(raw string) {
	clean := strings.TrimSpace(strings.ReplaceAll(raw, "\x00", ""))
	if clean == "" {
		return
	}
	if len(clean) > 4096 {
		clean = clean[:4096] + "…(截断)"
	}
	logf("  输出：%s", strings.ReplaceAll(clean, "\n", "\n  "))
}

// panicRecover：main 里 defer 调用——panic 写日志＋弹中文错误框。
func panicRecover() {
	if r := recover(); r != nil {
		logf("PANIC: %v\n%s", r, debug.Stack())
		errorBox("程序异常", fmt.Sprintf("程序内部出错：%v\n\n详细堆栈已写入日志文件。", r))
	}
}

// errorBox：任何失败必弹的中文报错框——说明哪一步失败＋简要原因＋日志文件完整路径。
func errorBox(title, text string) {
	statusWindowClose()
	if logPath != "" {
		text += "\n\n日志文件：" + logPath
	}
	logf("错误框：%s | %s", title, strings.ReplaceAll(text, "\n", " / "))
	MessageBox(title, text, mbOK|mbIconErr)
}

// infoBox：提示框（不关状态窗——「安装完成」类提示在关窗后调用，由调用方定次序）。
func infoBox(title, text string) {
	logf("提示框：%s | %s", title, strings.ReplaceAll(text, "\n", " / "))
	MessageBox(title, text, mbOK|mbIconInfo)
}
