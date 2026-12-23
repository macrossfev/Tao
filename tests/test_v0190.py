#!/usr/bin/env python3
"""v0.19 系列单测：四处版本真源动态比对＋fetch_linux_clients 来源白名单／sha 校验／
签名一致性＋启动器与 Dockerfile.deps 静态检查（README 三十一节；队长补令 2026-12-05）.

第 54 班改口径（J 令 2026-12-13：客户端彻底出镜像）：启动器相关的三个类
（静态检查的 BIN 钉、环境导出、im_link 合并）随 bin/studio-qq、bin/studio-wechat
整件删退场，改钉「启动器不存在＋bin/ 无 qq／wechat 残留引用」；fetch 白名单／
sha 校验／签名与 Dockerfile.deps 无安装段的钉保持不变。

纪律（同 test_v0180.py）：
- 只读仓库源码＋在临时目录调 fetch 脚本的纯函数／打桩过的网络路径，不写真包、
  不碰 /share、不做真实下载（下载走 stub OPENER）；
- **本文件不钉死版本号**：版本每班前进，钉死就每班必挂（沿 test_v0170/v0180 写法）。

跑法（容器内或宿主）：python3 tests/test_v0190.py   （标准库 unittest）
"""

from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent

STUDIO_WECHAT = ROOT / "bin" / "studio-wechat"
STUDIO_QQ = ROOT / "bin" / "studio-qq"
DOCKERFILE = ROOT / "Dockerfile.deps"
FETCH = ROOT / "scripts" / "fetch_linux_clients.py"


def _load_module(path: Path, name: str):
    # 无 .py 扩展名的启动器 spec_from_file_location 推不出 loader，显式给
    # SourceFileLoader（test_v0180 实测教训）。
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, str(path), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestV0190VersionSources(unittest.TestCase):
    """① VERSION＝app.version＝app_version＝徽章：四处相等，且不钉死具体数字."""

    def test_four_version_sources_equal(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(ver, r"^\d+\.\d+\.\d+$", "VERSION 应是 X.Y.Z")
        main_src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        # RENAME-2a：接口自述版本改读 APP_VERSION（＝VERSION 文件，README 四十二.5）
        m = re.search(r'FastAPI\([^)]*?version=APP_VERSION', main_src, re.S)
        self.assertIsNotNone(m, "main.py 里找不到 FastAPI(version=…)")
        self.assertIsNotNone(re.search(r'APP_VERSION\s*=\s*\(APP_DIR / "VERSION"\)\.read_text', main_src),
                             "main.py APP_VERSION 应读 VERSION 文件")
        m2 = re.search(r'"app_version":\s*"([^"]+)"', main_src)
        self.assertIsNotNone(m2, "main.py 里找不到 app_version 字段")
        self.assertEqual(m2.group(1), ver, "app_version 应与 VERSION 一致")
        badge = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        m3 = re.search(r"v(\d+\.\d+\.\d+)", badge)
        self.assertIsNotNone(m3, "index.html 徽章里找不到 vX.Y.Z")
        self.assertEqual(m3.group(1), ver, "徽章版本应与 VERSION 一致")

    def test_this_file_has_no_hardcoded_version(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        src = Path(__file__).read_text(encoding="utf-8")
        self.assertNotIn(ver, src, "本文件不得钉死版本号（版本每班前进，钉死就每班必挂）")
        self.assertNotRegex(src, r"v\d+\.\d+\.\d+", "本文件不得出现 vX.Y.Z 字面量")


class TestFetchSourceWhitelist(unittest.TestCase):
    """② fetch_linux_clients 来源白名单（队长补令第 1、6 条）.

    白名单＝scheme https ＋ 主机 qq.com 本域或以 .qq.com 结尾，或恰为 qqdl.gtimg.cn；
    gtimg.cn 其余子域、evil 仿冒、http 明文一律拒。
    """

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(FETCH, "fetch_linux_clients_under_test")

    def test_positive_urls_accepted(self):
        for url in (
            "https://dldir1v6.qq.com/weixin/Universal/Linux/WeChatLinux_x86_64.deb",
            "https://im.qq.com/linuxqq/",
            "https://qqdl.gtimg.cn/qqfile/QQNTV2/9.9.38/release/94678ac2/QQ_3.2.36_261202_amd64_01.deb",
            "https://qq.com/",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.mod.validate_source_url(url), url, f"应放行: {url}")

    def test_negative_urls_rejected(self):
        for url in (
            "https://example.com/x.deb",
            "http://qq.com.evil.cn/x.deb",
            "https://xqq.com/x.deb",
            "https://other.gtimg.cn/x.deb",            # gtimg.cn 只有精确主机放行
            "https://qqdl.gtimg.cn.evil.cn/x.deb",     # 仿冒后缀
            "http://qqdl.gtimg.cn/x.deb",              # 明文 http
            "ftp://qqdl.gtimg.cn/x.deb",               # 非 https scheme
        ):
            with self.subTest(url=url):
                with self.assertRaises(self.mod.SourceError, msg=f"应拒绝: {url}"):
                    self.mod.validate_source_url(url)


class TestFetchSha256AndSign(unittest.TestCase):
    """②续 sha256 不符即拒绝；签名 URL 换主机／路径即拒绝（队长补令第 3、4、6 条）."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_module(FETCH, "fetch_linux_clients_under_test_sha")

    def test_signed_url_consistent(self):
        base = "https://qqdl.gtimg.cn/qqfile/QQNTV2/x/QQ_1.0_amd64_01.deb"
        self.assertTrue(
            self.mod.signed_url_consistent(base, base + "?sign=abc&t=123"),
            "只多查询参数应算一致")
        self.assertFalse(
            self.mod.signed_url_consistent(
                base, "https://evil.example.com/qqfile/QQNTV2/x/QQ_1.0_amd64_01.deb?sign=abc"),
            "换了主机应不一致")
        self.assertFalse(
            self.mod.signed_url_consistent(
                base, "https://qqdl.gtimg.cn/qqfile/OTHER/x/QQ_1.0_amd64_01.deb?sign=abc"),
            "换了路径应不一致")
        self.assertFalse(
            self.mod.signed_url_consistent(
                base, "http://qqdl.gtimg.cn/qqfile/QQNTV2/x/QQ_1.0_amd64_01.deb?sign=abc"),
            "换了 scheme 应不一致")

    def test_qq_sign_rejects_inconsistent_signed_url(self):
        """GetSign 回来的签名 URL 换了主机／路径 → qq_sign 必须拒绝（打桩，不走真网）."""

        class _FakeResp:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return b'{"retcode":0,"data":{"url":"%s"}}' % self._payload.encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        original = "https://qqdl.gtimg.cn/qqfile/QQNTV2/x/QQ_1.0_amd64_01.deb"
        bad = "https://evil.example.com/qqfile/QQNTV2/x/QQ_1.0_amd64_01.deb?sign=abc"
        old_opener = self.mod.OPENER

        class _FakeOpener:
            def open(self, *a, **k):
                return _FakeResp(bad)

        self.mod.OPENER = _FakeOpener()
        try:
            with self.assertRaises(self.mod.SourceError, msg="签名 URL 换主机必须拒绝"):
                self.mod.qq_sign(original)
        finally:
            self.mod.OPENER = old_opener

    def test_download_rejects_sha256_mismatch(self):
        """下载字节 sha256 与钉死值不符 → SourceError，不落正式文件（打桩，不走真网）."""
        tmp = tempfile.mkdtemp(prefix="fetch-sha-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        dest = Path(tmp) / "fake.deb"

        class _FakeResp:
            # read 返回一次假包字节后必须结束——无限流会把 /tmp tmpfs 写满
            def __init__(self):
                self._done = False

            def read(self, n=-1):
                if self._done:
                    return b""
                self._done = True
                return b"not-a-real-package" * 8

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _FakeOpener:
            def open(self, *a, **k):
                return _FakeResp()

        old_opener = self.mod.OPENER
        self.mod.OPENER = _FakeOpener()
        try:
            with self.assertRaises(self.mod.SourceError, msg="sha256 不符必须拒绝"):
                self.mod._download(
                    "https://qqdl.gtimg.cn/x/fake.deb", dest, "0" * 64)
        finally:
            self.mod.OPENER = old_opener
        self.assertFalse(dest.exists(), "校验失败不得留正式文件")


class TestV0190StaticChecks(unittest.TestCase):
    """③ 静态检查（第 54 班改口径）：Dockerfile.deps 无 QQ／微信安装段；启动器整件删、
    bin/ 全目录无 qq／wechat 残留引用."""

    @classmethod
    def setUpClass(cls):
        cls.dockerfile = DOCKERFILE.read_text(encoding="utf-8")

    def test_launchers_gone(self):
        for p in (STUDIO_WECHAT, STUDIO_QQ):
            self.assertFalse(p.exists(), f"{p.name} 应已整件删（第 54 班）")

    def test_dockerfile_has_no_im_clients(self):
        """QQ／微信不再内置（README 三十五）——Dockerfile.deps 不再出现
        安装目标路径与两个官方包名（安装段已整段删除）."""
        for absent in ("/opt/qq", "/opt/wechat", "WeChatLinux_x86_64.deb", "QQ_3.2.36"):
            self.assertNotIn(absent, self.dockerfile,
                             f"Dockerfile.deps 不应再出现 {absent}（已不内置）")

    def test_bin_tree_has_no_im_references(self):
        hits = []
        for p in sorted((ROOT / "bin").iterdir()):
            if not p.is_file():
                continue
            src = p.read_text(encoding="utf-8", errors="replace").lower()
            for token in ("studio-qq", "studio-wechat", "/opt/qq", "/opt/wechat",
                          "/app/data/im", "/tmp/studio-im.log"):
                if token in src:
                    hits.append(f"{p.name}: {token}")
        self.assertEqual(hits, [],
                         f"bin/ 不应再有 QQ／微信启动器残留引用：{hits}")

    def test_fetch_script_manifest_and_pinning_wiring(self):
        fetch = FETCH.read_text(encoding="utf-8")
        # manifest 只记原始 URL；钉死值常量存在
        self.assertIn("PINNED_SHA256", fetch, "取包脚本应有 sha256 钉死值常量")
        self.assertIn('"source_url"', fetch, "manifest 条目应记 source_url")
        self.assertNotIn("signed_url\"", fetch, "manifest 条目不应记签名 URL")
        # GetSign 只走官方接口
        self.assertIn(
            "https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign",
            fetch, "签名只走 im.qq.com 官方 GetSign 接口")


class TestProductStagingSkipsLinuxInstallers(unittest.TestCase):
    """补做必修 2（第 27 班）：产品暂存跳过 static/installers/linux/——Linux deb
    已解包进基底镜像 /opt，产品上下文不再带第二份；暂存、指纹、校验用同一份跳过规则.
    顶层 manifest 里故意放一条 linux/ 防御条目（size/sha 为假值）：校验若没跳过
    linux/ 条目，stage 会因 size 不符退出码 4，rc==0 即证明校验也跳过了."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_fake_assets(self) -> Path:
        """造 PRODUCT_ASSET_ROOT 布局的假资产根（engine/herdr/ucc-ro/personality/ntd-avatars）."""
        fake = self.base / "assets"
        (fake / "engine").mkdir(parents=True)
        (fake / "engine" / "ucc-glm53flash").write_bytes(b"#!/bin/sh\nfake\n")
        (fake / "engine" / "tao-agent").write_bytes(b"#!/bin/sh\nfake-tao\n")
        ts = fake / "tao-skills"
        ts.mkdir(parents=True)
        (ts / "captain").mkdir()
        (ts / "captain" / "SKILL.md").write_bytes(b"captain\n")
        (fake / "herdr").mkdir()
        (fake / "herdr" / "herdr.real").write_bytes(b"fake-herdr")
        for rel, name in (("ucc-ro/skills", "s.md"), ("ucc-ro/agents", "a.md"),
                          ("ucc-ro/cc-continuity", "c.md"), ("personality", "p.md"),
                          ("ntd-avatars", "av.png")):
            d = fake / rel
            d.mkdir(parents=True)
            (d / name).write_bytes(b"x")
        return fake

    def _make_installers(self) -> Path:
        """假 installers：顶层 manifest 两条（pkg.bin 有效＋linux/ 防御条目），
        linux/ 子目录带两个假 deb 与自己的 manifest.json."""
        inst = self.base / "installers"
        inst.mkdir(parents=True)
        (inst / "pkg.bin").write_bytes(b"data")
        (inst / "manifest.json").write_text(json.dumps([
            {"id": "pkg", "filename": "pkg.bin", "size": 4,
             "sha256": hashlib.sha256(b"data").hexdigest()},
            {"id": "linux-qq", "filename": "linux/QQ_x.deb", "size": 999999,
             "sha256": "0" * 64},
        ]), encoding="utf-8")
        lin = inst / "linux"
        lin.mkdir(parents=True)
        (lin / "manifest.json").write_text("[]", encoding="utf-8")
        (lin / "QQ_x.deb").write_bytes(b"\x00fake-qq")
        (lin / "WeChat_x.deb").write_bytes(b"\x00fake-wechat")
        return inst

    def test_stage_context_has_no_linux_installers(self):
        fake = self._make_fake_assets()
        inst = self._make_installers()
        context = self.base / "ctx"
        env = dict(os.environ)
        env["PRODUCT_ASSET_ROOT"] = str(fake)
        env["PRODUCT_INSTALLERS_DIR"] = str(inst)
        r = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "product_assets.py"),
             "stage", "--context", str(context)],
            capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(r.returncode, 0,
                         f"stage 应成功（linux/ 防御条目被校验跳过）：{r.stdout + r.stderr}")
        self.assertFalse((context / "installers" / "linux").exists(),
                         "产品上下文不应有 installers/linux/")
        self.assertEqual([str(p) for p in context.rglob("*.deb")], [],
                         "产品上下文不应有任何 .deb")
        self.assertTrue((context / "installers" / "pkg.bin").is_file(),
                        "Windows 安装包照常暂存（跳过规则不得误伤）")
        info = json.loads((context / "build-info.json").read_text(encoding="utf-8"))
        inst_info = next(a for a in info["assets"] if a["name"] == "installers")
        self.assertEqual(inst_info["file_count"], 2,
                         "installers 条目数应只含顶层 manifest.json＋pkg.bin（linux/ 已跳过）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
