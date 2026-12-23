package main

// pkgcheck_test.go — 安装器「寻包 → 校验 → 导入路径」这条链，对着包跑（INSTALL-1，2026-12-18）。
//
// 背景：核包的尺都在 Linux 侧算校验值，安装器找 rootfs、拼文件名的那段 Go 代码从没对着真包跑过。
// 它把文件名拼错（多一截 legacy），0.28.0～0.29.1 三个包照样核包全绿，到 J 真机才弹
// 「文件校验失败 | SHA256SUMS 里没有 rootfs/tao-rootfs-legacy-tao-rootfs-0.29.1.tar.gz 的记录」。
//
// 三个测试：
//   TestInstallChainOnFixture  不用真包：按现出包一线、旧出包一线两种文件名各组一个假包，
//                              走安装器的链，都要通，而且校验的文件＝导入要用的文件＝包里那一个。
//   TestRealPackage            对着真包：TAO_PKG_DIR=<组好的包目录> 才跑（没设就跳过）。
//                              交人前必跑；红＝安装器在 Windows 上会弹「文件校验失败」。
//     TAO_PKG_DIR=<包目录> go test ./... -run TestRealPackage -v
//   TestRootfsNamingContract   出包脚本拼文件名用的前缀（product.json.rootfs_prefix）必须落在
//                              安装器的 RootfsGlob 里、拼得回去——两边哪一边改名另一边不跟，这里先红。

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// rootfsVerRx：出包脚本认的版本号形状（三段数字用点隔开）。
var rootfsVerRx = regexp.MustCompile(`^[0-9]+\.[0-9]+\.[0-9]+$`)

func sha256hex(s string) string {
	h := sha256.Sum256([]byte(s))
	return hex.EncodeToString(h[:])
}

// fakePackage：按给定的 rootfs 文件名组一个假包（rootfs、msi、SHA256SUMS 三样，哈希是真的）。
func fakePackage(t *testing.T, rootfsBase string) string {
	t.Helper()
	dir := t.TempDir()
	rootfs, msi := "rootfs 内容", "msi 内容"
	for _, d := range []string{"rootfs", filepath.Dir(MsiRelPath)} {
		if err := os.MkdirAll(filepath.Join(dir, d), 0755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, "rootfs", rootfsBase), []byte(rootfs), 0644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, filepath.FromSlash(MsiRelPath)), []byte(msi), 0644); err != nil {
		t.Fatal(err)
	}
	sums := sha256hex(rootfs) + "  rootfs/" + rootfsBase + "\n" +
		sha256hex(msi) + "  " + MsiRelPath + "\n"
	if err := os.WriteFile(filepath.Join(dir, SumsName), []byte(sums), 0644); err != nil {
		t.Fatal(err)
	}
	return dir
}

// installChain：runInstall 在校验、导入两步走的同一条链——寻包抓版本 → 按版本拼路径并校验 →
// 导入要用的就是拼出来的那个路径（importDistro 的第一行同样拼法）。
func installChain(pkgDir string) (version, rel string, err error) {
	version = detectVersion(pkgDir)
	if version == "" {
		return "", "", fmt.Errorf("找不到 %s", RootfsGlob)
	}
	if err = VerifyPackage(pkgDir, version); err != nil {
		return version, "", err
	}
	rel = RootfsRelPath(version)
	if _, err = os.Stat(filepath.Join(pkgDir, filepath.FromSlash(rel))); err != nil {
		return version, rel, fmt.Errorf("导入要用的文件不在：%s", rel)
	}
	return version, rel, nil
}

func TestInstallChainOnFixture(t *testing.T) {
	for _, base := range []string{
		"tao-rootfs-0.29.1.tar.gz",        // 现出包一线（product.json 的 rootfs_prefix）
		"tao-rootfs-legacy-0.27.0.tar.gz", // 旧出包一线（rootfs_prefix_legacy）
	} {
		dir := fakePackage(t, base)
		version, rel, err := installChain(dir)
		if err != nil {
			t.Fatalf("包里的 rootfs 叫 %s：安装器会报「%v」", base, err)
		}
		if want := "rootfs/" + base; rel != want {
			t.Fatalf("包里的 rootfs 叫 %s：安装器却去校验并导入 %s", base, rel)
		}
		t.Logf("%s → 版本 %q，校验并导入 %s", base, version, rel)
	}
}

func TestRealPackage(t *testing.T) {
	pkgDir := os.Getenv("TAO_PKG_DIR")
	if pkgDir == "" {
		t.Skip("TAO_PKG_DIR 没设：这一把尺只对着真包跑")
	}
	matches, _ := filepath.Glob(filepath.Join(pkgDir, filepath.FromSlash(RootfsGlob)))
	if len(matches) != 1 {
		t.Fatalf("包里按 %s 找到 %d 个 rootfs，应恰 1 个：%v", RootfsGlob, len(matches), matches)
	}
	version, rel, err := installChain(pkgDir)
	if err != nil {
		t.Fatalf("包 %s：安装器在 Windows 上会弹「%v」", pkgDir, err)
	}
	if want := "rootfs/" + filepath.Base(matches[0]); rel != want {
		t.Fatalf("包 %s：包里的 rootfs 是 %s，安装器却去校验并导入 %s", pkgDir, want, rel)
	}
	if !rootfsVerRx.MatchString(version) {
		t.Fatalf("包 %s：rootfs 版本 %q 不是三段数字（出包脚本的口径）", pkgDir, version)
	}
	t.Logf("包 %s：rootfs 版本 %q，校验并导入 %s", pkgDir, version, rel)
}

func TestRootfsNamingContract(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "product.json"))
	if err != nil {
		t.Fatal(err)
	}
	var names map[string]any
	if err := json.Unmarshal(data, &names); err != nil {
		t.Fatal(err)
	}
	if strings.Count(RootfsGlob, "*") != 1 {
		t.Fatalf("RootfsGlob=%q 应恰有一个 *", RootfsGlob)
	}
	if i := strings.Index(RootfsGlob, "*"); strings.Contains(RootfsGlob[i:], "/") {
		t.Fatalf("RootfsGlob=%q 的 * 应在文件名那一段", RootfsGlob)
	}
	for _, field := range []string{"rootfs_prefix", "rootfs_prefix_legacy"} {
		prefix, _ := names[field].(string)
		if prefix == "" {
			t.Fatalf("product.json 缺 %s", field)
		}
		base := prefix + "-9.9.9.tar.gz"
		if ok, err := filepath.Match(filepath.Base(RootfsGlob), base); err != nil || !ok {
			t.Fatalf("出包脚本按 product.json.%s 拼出的 %s 落不进安装器的 %s", field, base, RootfsGlob)
		}
		if got := RootfsRelPath(ParseRootfsVersion(base)); got != "rootfs/"+base {
			t.Fatalf("%s：安装器从 %s 抓版本再拼回去得到 %s，拼不回原文件名", field, base, got)
		}
	}
}
