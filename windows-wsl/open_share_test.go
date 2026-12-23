package main

import (
	"strings"
	"testing"
)

// UX20-4b1 窄检查（Linux 隔离层）：参数判定与回调次数/目标，不触任何平台调用。

// recorder：记录注入回调的调用次数与目标。
type recorder struct {
	calls   int
	targets []string
	ret     bool
}

func (r *recorder) open(target string) bool {
	r.calls++
	r.targets = append(r.targets, target)
	return r.ret
}

// TestOpenShareExactArgsOpensWorkspaceUNConce：恰单个 --open-share → handled、恰 1 次回调、
// 目标恰 WorkspaceUNC()、无错误。
func TestOpenShareExactArgsOpensWorkspaceUNConce(t *testing.T) {
	r := &recorder{ret: true}
	handled, err := handleOpenShare([]string{openShareFlag}, r.open)
	if !handled {
		t.Fatalf("handled=false，应认领本分支")
	}
	if err != nil {
		t.Fatalf("合法请求不应报错，得 %v", err)
	}
	if r.calls != 1 {
		t.Fatalf("回调次数=%d，应恰为 1", r.calls)
	}
	if len(r.targets) != 1 || r.targets[0] != WorkspaceUNC() {
		t.Fatalf("打开目标=%v，应恰为 %q", r.targets, WorkspaceUNC())
	}
}

// TestOpenShareAbsentLeavesOldPath：没有本参数（含别的合法旗标）→ 不认领、零回调，
// 旧日常启动路径原样。
func TestOpenShareAbsentLeavesOldPath(t *testing.T) {
	cases := [][]string{
		nil,
		{},
		{"--stop"},
		{"--install"},
		{"--uninstall"},
		{"--install-prereq"},
		{"--open", "--share"}, // 分开的两个参数不属于本分支
	}
	for _, args := range cases {
		r := &recorder{ret: true}
		handled, err := handleOpenShare(args, r.open)
		if handled {
			t.Errorf("args=%v：handled=true，应留给旧启动路径", args)
		}
		if err != nil {
			t.Errorf("args=%v：不认领不应报错，得 %v", args, err)
		}
		if r.calls != 0 {
			t.Errorf("args=%v：回调次数=%d，应为 0", args, r.calls)
		}
	}
}

// TestOpenShareRejectsBadForms：多参数/混用/重复/带值/拼错一律 handled＋报错＋零回调。
func TestOpenShareRejectsBadForms(t *testing.T) {
	cases := [][]string{
		{"--open-share", "--stop"},
		{"--stop", "--open-share"},
		{"--open-share", "--install"},
		{"--open-share", "--uninstall"},
		{"--open-share", "--install-prereq"},
		{"--open-share", "--open-share"}, // 重复
		{"--open-share=xxx"},             // 带值
		{"--open-share", "D:\\某路径"},      // 外来路径
		{"--open-shares"},                // 拼错（前缀形态）
		{"--open-share", "extra"},
		{"extra", "--open-share=xxx"},
	}
	for _, args := range cases {
		r := &recorder{ret: true}
		handled, err := handleOpenShare(args, r.open)
		if !handled {
			t.Errorf("args=%v：handled=false，会误启动旧模式", args)
		}
		if err == nil {
			t.Errorf("args=%v：应报错拒绝，得 nil", args)
		} else if !strings.Contains(err.Error(), openShareFlag) {
			t.Errorf("args=%v：错误提示应点名本参数，得 %q", args, err.Error())
		}
		if r.calls != 0 {
			t.Errorf("args=%v：拒绝形态回调次数=%d，应为 0", args, r.calls)
		}
	}
}

// TestOpenShareCallbackFailureReturnsError：回调回 false → handled 保持、错误原样上报，
// 不进旧模式；且错误不声称窗口已呈现。
func TestOpenShareCallbackFailureReturnsError(t *testing.T) {
	r := &recorder{ret: false}
	handled, err := handleOpenShare([]string{openShareFlag}, r.open)
	if !handled {
		t.Fatalf("handled=false，失败也必须由本分支收尾")
	}
	if err == nil {
		t.Fatalf("回调失败必须报错，得 nil")
	}
	if r.calls != 1 {
		t.Fatalf("回调次数=%d，应恰为 1", r.calls)
	}
	if strings.Contains(err.Error(), "已打开") || strings.Contains(err.Error(), "成功") {
		t.Errorf("失败提示不得声称窗口已呈现，得 %q", err.Error())
	}
}

// TestClaimOpenSharePrefix：认领判定本身——精确与前缀形态认领，无关参数不认领。
func TestClaimOpenSharePrefix(t *testing.T) {
	if !claimOpenShare([]string{"--open-share"}) ||
		!claimOpenShare([]string{"--open-share=1"}) ||
		!claimOpenShare([]string{"--open-shares"}) {
		t.Fatalf("精确/带值/拼错形态都应认领")
	}
	if claimOpenShare([]string{"--open", "--share", "--openfile"}) {
		t.Fatalf("无关参数不应认领")
	}
}
