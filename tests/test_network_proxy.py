#!/usr/bin/env python3
"""网络与代理首班（J 2026-12-24 批）单测：订阅归一／安全解析／受控配置／路由策略／
复用检测校验／SSRF 拒内网／保险箱存储分流／CLI／探测走代理 fail-closed／四处静态检查。

纪律（沿 test_v0210）：
- 零真实网络：urlopen／build_opener／getaddrinfo 全打桩；
- 零真实保险箱：npx._sec／_vault_pub／llm.sec 全打桩，不 setup、不解锁；
- 合成数据隔离：订阅样例全部本文件内造，正反两面都测；
- backend.main 相关用例直接调端点函数（不起 TestClient、不跑 lifespan、不经门禁）；
- data/ 在 .gitignore 里，测试落盘全在临时目录（模块路径打桩到 tmp）。

跑法：python3 tests/test_network_proxy.py   （标准库 unittest；缺依赖的用例自动跳过）
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import socket
import stat
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

SEAT_SH = ROOT / "scripts" / "tao_seat.sh"
INDEX_HTML = ROOT / "frontend" / "index.html"
APP_JS = ROOT / "frontend" / "app.js"
API_RS = ROOT / "tao-agent" / "src" / "api.rs"


def _load_module(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, str(path), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 合成订阅样例（正例：三种受支持类型＋一种不支持＋一个缺名；无任何真实节点信息）
SUB_YAML = """\
proxies:
  - {name: 合成-ss-01, type: ss, server: 198.51.100.1, port: 8388, cipher: aes-128-gcm, password: synth-pass}
  - {name: 合成-vmess-01, type: vmess, server: 198.51.100.2, port: 443, uuid: 00000000-0000-4000-8000-000000000000, alterId: 0, cipher: auto}
  - {name: 合成-trojan-01, type: trojan, server: 198.51.100.3, port: 443, password: synth-pass2, sni: synth.example}
  - {name: 合成-不认识, type: ray-protocol, server: 198.51.100.4, port: 1}
  - {type: ss, server: 198.51.100.5, port: 8388}
  - {name: 合成-ss-01, type: ss, server: 198.51.100.6, port: 8388}
"""

UNSAFE_YAML = "proxies: !!python/object/apply:os.system ['echo pwned']\n"


class _FakeSecUnconfigured:
    """保险箱未配置替身：state()=unconfigured；ref_set 一律 SecretsError."""

    class SecretsError(Exception):
        def __init__(self, status="unconfigured", detail=""):
            super().__init__(detail or status)
            self.status = status
            self.detail = detail or status

    @staticmethod
    def state():
        return "unconfigured"

    @staticmethod
    def resolve(name):
        raise _FakeSecUnconfigured.SecretsError("not_found")

    @staticmethod
    def ref_set(name, value, note=None):
        raise _FakeSecUnconfigured.SecretsError("unconfigured")


class _FakeSecUnlocked:
    """保险箱已解锁替身：内存表收 ref_set／resolve."""

    class SecretsError(Exception):
        def __init__(self, status="locked", detail=""):
            super().__init__(detail or status)
            self.status = status
            self.detail = detail or status

    table: dict = {}

    @classmethod
    def state(cls):
        return "unlocked"

    @classmethod
    def ref_set(cls, name, value, note=None):
        cls.table[name] = value

    @classmethod
    def resolve(cls, name):
        v = cls.table.get(name)
        if v is None:
            raise cls.SecretsError("not_found")
        return v


def _net_with_tmp():
    """加载 network_proxy 并把全部落盘路径指到临时目录；回 (mod, tmpdir)."""
    npx = _load_module(ROOT / "backend" / "network_proxy.py", "tao_network_proxy")
    tmp = Path(tempfile.mkdtemp(prefix="tao-net-test-"))
    net = tmp / "network"
    net.mkdir()
    tmpsh = tmp / "shm"
    tmpsh.mkdir()
    npx.DATA_DIR = tmp
    npx.NET_DIR = net
    npx.CONFIG_PATH = tmp / "network-proxy.json"
    npx.RUNTIME_PATH = net / "runtime.json"
    npx.SUB_CACHE_SOPS = net / "sub-cache.yaml.sops"
    npx.MIHOMO_LOG = net / "mihomo.log"
    npx._TMP_ROOT = tmpsh / "tao-net"
    return npx, tmp


# ---------------------------------------------------------------- 订阅输入归一

class TestNormalizeSubInput(unittest.TestCase):
    def setUp(self):
        self.npx, _tmp = _net_with_tmp()

    def test_https_url_kept(self):
        r = self.npx.normalize_sub_input("https://pub.example/sub/token/clash.yaml")
        self.assertEqual(r, {"kind": "url", "url": "https://pub.example/sub/token/clash.yaml"})

    def test_deep_link_inner_params_preserved(self):
        # 内层 URL 自己的 query（flag=clash&emoji=…）必须完整保留，不能被 & 截断
        inner = "https://pub.example/sub/tok?flag=clash&emoji=1&list=true"
        link = "clash://install-config?url=" + inner.replace(":", "%3A").replace("/", "%2F").replace("?", "%3F").replace("=", "%3D").replace("&", "%26")
        r = self.npx.normalize_sub_input(link)
        self.assertEqual(r["kind"], "deep_link")
        self.assertEqual(r["url"], inner)

    def test_clash_verge_deep_link(self):
        inner = "https://a.example/s?token=x"
        enc = inner.replace(":", "%3A").replace("/", "%2F").replace("?", "%3F").replace("=", "%3D").replace("&", "%26")
        r = self.npx.normalize_sub_input("clash-verge://install-config?url=" + enc)
        self.assertEqual(r["url"], inner)

    def test_bad_inputs_rejected(self):
        for bad in ("", "javascript:alert(1)", "http://insecure.example/sub",  # http 明文拒
                    "clash://install-config?name=x", "ftp://x/y", "x" * 5000):
            with self.assertRaises(self.npx.NetworkError, msg=bad[:40]):
                self.npx.normalize_sub_input(bad)


# ---------------------------------------------------------------- 安全解析＋受控配置

class TestParseSubscription(unittest.TestCase):
    def setUp(self):
        self.npx, _tmp = _net_with_tmp()

    def test_extract_supported_nodes_and_dedup(self):
        r = self.npx.parse_subscription(SUB_YAML)
        names = [n["name"] for n in r["nodes"]]
        self.assertEqual(r["raw_count"], 6)
        self.assertEqual(len(r["nodes"]), 4)          # 不认识＋缺名各丢一个
        self.assertEqual(len(names), len(set(names)))  # 重名去重
        self.assertIn("合成-trojan-01", names)
        types = {n["type"] for n in r["nodes"]}
        self.assertEqual(types, {"ss", "vmess", "trojan"})

    def test_unsafe_yaml_rejected(self):
        with self.assertRaises(self.npx.NetworkError) as cm:
            self.npx.parse_subscription(UNSAFE_YAML)
        self.assertEqual(cm.exception.status, "parse")
        self.assertIn("安全模式", cm.exception.detail)

    def test_structural_failures(self):
        for bad in ("just a string", "- a\n- b", "other: {}", "proxies: []",
                    "proxies:\n  - {name: x, type: nope, server: s}"):
            with self.assertRaises(self.npx.NetworkError, msg=bad[:30]):
                self.npx.parse_subscription(bad)

    def test_controlled_config_shape(self):
        nodes = self.npx.parse_subscription(SUB_YAML)["nodes"]
        cfg = self.npx.build_controlled_config(nodes, 41001, 41002, "ab" * 16)
        self.assertIn("mixed-port: 41001", cfg)
        self.assertIn("external-controller: 127.0.0.1:41002", cfg)
        self.assertIn("allow-lan: false", cfg)
        self.assertIn("bind-address: 127.0.0.1", cfg)
        self.assertIn(f"  - MATCH,{self.npx.GROUP_NAME}", cfg)
        self.assertNotIn("- DIRECT", cfg)   # r2：组内不放 DIRECT（不回退直连）
        low = cfg.lower()
        self.assertNotIn("tun", low)      # 不开 TUN
        self.assertNotIn("dns:", low)     # 不写 DNS
        for n in nodes:
            self.assertIn(n["name"], cfg)

    def test_sanitize_drops_exotic(self):
        v = self.npx._sanitize({"ok": 1, "f": 1.5, "b": True, "s": "x" * 3000,
                                "l": list(range(100)), "d": {"a": {"b": 1}},
                                "fn": object(), "__meta": 1, "!tag": 1})
        self.assertEqual(v["ok"], 1)
        self.assertEqual(len(v["s"]), 2048)
        self.assertEqual(len(v["l"]), 64)
        self.assertEqual(v["d"], {"a": {"b": 1}})
        self.assertNotIn("fn", v)
        self.assertNotIn("__meta", v)
        self.assertNotIn("!tag", v)


# ---------------------------------------------------------------- 拉取与 SSRF 拒内网

class TestFetchGuards(unittest.TestCase):
    def setUp(self):
        self.npx, _tmp = _net_with_tmp()

    def test_https_only(self):
        with self.assertRaises(self.npx.NetworkError) as cm:
            self.npx._assert_public_https("http://pub.example/sub")
        self.assertEqual(cm.exception.status, "bad_params")

    def test_intranet_rejected(self):
        real = socket.getaddrinfo
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx._assert_public_https("https://rebind.example/sub")
            self.assertEqual(cm.exception.status, "fetch")

    def test_redirect_to_intranet_rejected(self):
        h = self.npx._PublicRedirectHandler()
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("10.0.0.5", 443))]):
            with self.assertRaises(urllib.error.URLError):
                h.redirect_request(None, None, 302, "x", {}, "https://evil.example/sub")

    def test_oversize_body_rejected(self):
        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getcode(self):
                return 200

            def read(self, n):
                return b"x" * (n + 1)

            headers = {"Content-Type": "text/yaml"}

        fake = mock.Mock()
        fake.open.return_value = _FakeResp()
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("93.184.216.34", 443))]), \
             mock.patch.object(self.npx.urllib.request, "build_opener", return_value=fake):
            # read(MAX+1) 原样超限 → 拒
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.fetch_subscription("https://ok.example/sub")
            self.assertEqual(cm.exception.status, "fetch")
            self.assertIn("体积", cm.exception.detail)

    def test_fetch_happy_path(self):
        class _FakeResp:
            headers = {"Content-Type": "text/yaml"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getcode(self):
                return 200

            def read(self, n):
                return SUB_YAML.encode("utf-8")

        fake = mock.Mock()
        fake.open.return_value = _FakeResp()
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("93.184.216.34", 443))]), \
             mock.patch.object(self.npx.urllib.request, "build_opener", return_value=fake):
            text = self.npx.fetch_subscription("https://ok.example/sub")
        self.assertIn("合成-ss-01", text)


# ---------------------------------------------------------------- 路由策略（共用）

class TestRoutePolicy(unittest.TestCase):
    """r3：预设分桶＝文件内置真实地址表，测试不打桩预设成功——真表直测."""

    def setUp(self):
        self.npx, _tmp = _net_with_tmp()

    def _cfg(self, **kw):
        cfg = self.npx.default_config()
        cfg.update(kw)
        return cfg

    def test_bucket_table_real_not_stubbed(self):
        # 真表（非打桩）：三家海外预设进外网桶、国产进国内桶；表非空
        t = self.npx._preset_hosts()
        self.assertTrue(t)
        for h in ("api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com"):
            self.assertFalse(t[h], h)
        for h in ("open.bigmodel.cn", "api.moonshot.cn", "api.deepseek.com", "api.minimax.cn"):
            self.assertTrue(t[h], h)

    def test_preset_table_matches_llm_launcher_source(self):
        # 漂移钉子：文本解析 llm_launcher.py 的 PRESETS（不导入、不吃 cryptography），
        # 逐条比对 base_url 主机与 cn_direct——表漏更/错更在这里炸
        import re as _re
        src = (ROOT / "backend" / "llm_launcher.py").read_text(encoding="utf-8")
        # PRESETS[0] 的 base_url 引用常量 PRESET_BASE_URL：先从源码解出常量真值
        consts: dict[str, str] = dict(_re.findall(
            r'^(PRESET_[A-Z_]+)\s*=\s*"([^"]+)"', src, _re.M))
        m = _re.search(r"PRESETS\s*=\s*\((.*?)\n\)", src, _re.S)
        self.assertIsNotNone(m, "llm_launcher.py 里找不到 PRESETS 块")
        blocks = _re.findall(r"\{[^{}]*\}", m.group(1), _re.S)
        found: dict[str, bool] = {}
        for b in blocks:
            mb = _re.search(r'"base_url"\s*:\s*"?([A-Z_]+|https?://[^"]+)"?', b)
            mc = _re.search(r'"cn_direct"\s*:\s*(True|False)', b)
            if mb and mc:
                url = mb.group(1)
                if not url.startswith("http"):
                    url = consts.get(url, "")
                host = urllib.parse.urlparse(url).hostname or ""
                if host:
                    found[host.lower()] = mc.group(1) == "True"
        self.assertTrue(found, "文本解析没提取到任何预设")
        table = self.npx.PRESET_HOST_BUCKETS
        for host, cn in found.items():
            self.assertIn(host, table, f"预设 {host} 不在网络分桶表里（漏更）")
            self.assertEqual(table[host], cn, f"预设 {host} 的国内外归属跟 PRESETS 不一致（错更）")
        extras = set(table) - set(found)
        self.assertEqual(extras, set(), f"分桶表里多出的主机（不在 PRESETS 里）：{extras}")

    def test_direct_mode_always_direct(self):
        cfg = self._cfg(mode="direct", reuse={"host": "127.0.0.1", "port": 7890, "confirmed": True})
        self.assertEqual(self.npx.route_for("https://api.anthropic.com", "m", cfg)["via"], "direct")

    def test_foreign_via_proxy_cn_direct(self):
        cfg = self._cfg(mode="reuse", reuse={"host": "127.0.0.1", "port": 7890, "confirmed": True})
        r = self.npx.route_for("https://api.anthropic.com", "", cfg)
        self.assertEqual((r["via"], r["proxy_url"]), ("proxy", "http://127.0.0.1:7890"))
        r = self.npx.route_for("https://open.bigmodel.cn/api/anthropic", "", cfg)
        self.assertEqual(r["via"], "direct")
        r = self.npx.route_for("https://my-own.example/api", "", cfg)
        self.assertEqual(r["via"], "direct")   # 真未覆盖的自定义默认直连（可配）
        self.assertIn("自定义", r["reason"])

    def test_unknown_custom_default_proxy_configurable(self):
        cfg = self._cfg(mode="reuse", reuse={"host": "127.0.0.1", "port": 7890, "confirmed": True},
                        routing={"foreign": "proxy", "cn": "direct", "unknown": "proxy"})
        self.assertEqual(self.npx.route_for("https://my-own.example/api", "", cfg)["via"], "proxy")

    def test_model_override_wins_with_and_without_1m(self):
        cfg = self._cfg(mode="reuse", reuse={"host": "127.0.0.1", "port": 7890, "confirmed": True},
                        overrides={"glm-5.4": "proxy", "claude-x": "direct"})
        self.assertEqual(self.npx.route_for("https://open.bigmodel.cn", "glm-5.4[1m]", cfg)["via"], "proxy")
        self.assertEqual(self.npx.route_for("https://api.anthropic.com", "claude-x[1m]", cfg)["via"], "direct")
        self.assertIn("按模型覆盖", self.npx.route_for("https://open.bigmodel.cn", "glm-5.4", cfg)["reason"])

    def test_policy_proxy_without_url_stays_proxy_fail_closed(self):
        cfg = self._cfg(mode="mihomo")   # mihomo 没在跑：无 URL
        r = self.npx.route_for("https://api.anthropic.com", "", cfg)
        self.assertEqual(r["via"], "proxy")
        self.assertEqual(r["proxy_url"], "")   # 空 URL＝调用方明报错，不给直连兜底

    def test_routing_never_by_model_name_alone(self):
        # 模型名带 claude 字样但接口地址是国产预设：按地址直连（不凭名字猜）
        cfg = self._cfg(mode="reuse", reuse={"host": "127.0.0.1", "port": 7890, "confirmed": True})
        self.assertEqual(
            self.npx.route_for("https://open.bigmodel.cn/api/anthropic", "claude-mimic[1m]", cfg)["via"],
            "direct")

    def test_foreign_preset_hosts_default_proxy(self):
        # 三家海外目标默认代理——直接用真表（r3：不打桩预设成功）
        cfg = self._cfg(mode="reuse", reuse={"host": "127.0.0.1", "port": 7890, "confirmed": True})
        for h in ("api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com"):
            self.assertEqual(self.npx.route_for(f"https://{h}/x", "", cfg)["via"], "proxy", h)

    def test_route_matrix_all_combos(self):
        # 组合矩阵：3 模式 × 3 桶 × 3 覆盖 = 27 条路径全数断言（真表，无打桩）
        for mode in ("direct", "reuse", "mihomo"):
            for bucket_host, bucket in (("api.anthropic.com", "foreign"),
                                        ("open.bigmodel.cn", "cn"),
                                        ("my-own.example", "unknown")):
                for ov_name, ov in (("none", ""), ("ov-proxy", "proxy"), ("ov-direct", "direct")):
                    cfg = self._cfg(mode=mode)
                    cfg["reuse"] = {"host": "127.0.0.1", "port": 7890, "confirmed": True}
                    cfg["routing"] = {"foreign": "proxy", "cn": "direct", "unknown": "direct"}
                    if ov:
                        cfg["overrides"] = {"glm-5.4": ov}
                    if mode == "mihomo":
                        self.npx._write_runtime({"pid": 0, "mixed_port": 0, "ctrl_port": 0})
                    r = self.npx.route_for(f"https://{bucket_host}/v1", "glm-5.4[1m]", cfg)
                    # 独立推期望（不抄实现）：direct 模式恒直连；覆盖最优先；否则按桶默认
                    if mode == "direct":
                        want = "direct"
                    elif ov:
                        want = ov
                    elif bucket == "foreign":
                        want = "proxy"
                    else:
                        want = "direct"
                    self.assertEqual(r["via"], want,
                                     f"{mode}/{bucket}/{ov_name}")


# ---------------------------------------------------------------- 复用代理校验

class TestReuseValidation(unittest.TestCase):
    def setUp(self):
        self.npx, _tmp = _net_with_tmp()

    def test_private_host_ok_public_rejected(self):
        real = socket.getaddrinfo
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("192.168.0.82", 7890))]):
            self.npx._validate_reuse({"host": "host.lan", "port": 7890})   # 不抛＝过
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("8.8.8.8", 7890))]):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx._validate_reuse({"host": "pub.example", "port": 7890})
        self.assertIn("公网", cm.exception.detail)
        with mock.patch.object(socket, "getaddrinfo", side_effect=real):
            with self.assertRaises(self.npx.NetworkError):
                self.npx._validate_reuse({"host": "127.0.0.1", "port": 80})   # 端口低位拒

    def test_save_requires_confirmation_for_reuse(self):
        cfg = self.npx.default_config()
        cfg["mode"] = "reuse"
        cfg["reuse"] = {"host": "127.0.0.1", "port": 7890, "confirmed": False}
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("127.0.0.1", 7890))]):
            self.npx.save_config(cfg)   # 校验通过（确认标记由接口层把关，配置层只校验地址）
        bad = self.npx.default_config()
        bad["mode"] = "nope"
        with self.assertRaises(self.npx.NetworkError):
            self.npx.save_config(bad)


# ---------------------------------------------------------------- 存储：加密强制（r2）

class _FakeSops:
    """sops 替身（r3）：核 stdin 管道输入、产出伪密文到 --output；rc 可注入故障."""

    def __init__(self, store, rc=0):
        self.store = store
        self.rc = rc

    def __call__(self, cmd, capture_output=True, text=True, timeout=30, input=None):
        self.store.append({"cmd": list(cmd), "input": input})
        out = Path(cmd[cmd.index("--output") + 1])
        if self.rc != 0:
            out.write_text("SOPS-FAKE-PARTIAL", encoding="utf-8")   # 模拟中途残留
            return mock.Mock(returncode=self.rc, stderr="boom SECRET-MARKER leaked")
        out.write_text("SOPS-FAKE-CIPHERTEXT", encoding="utf-8")
        os.chmod(out, 0o600)
        return mock.Mock(returncode=0, stderr="")


class TestStorageAndImport(unittest.TestCase):
    def setUp(self):
        self.npx, self.tmp = _net_with_tmp()
        _FakeSecUnlocked.table.clear()

    def _listing(self):
        return sorted(p.name for p in self.npx.NET_DIR.iterdir())

    def test_store_url_unconfigured_refuses_no_plaintext(self):
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnconfigured):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.store_subscription_url("https://pub.example/sub/tok")
        self.assertEqual(cm.exception.status, "state")
        self.assertIn("加密", cm.exception.detail)
        self.assertEqual(self._listing(), [])          # 持久目录没落任何东西

    def test_store_url_locked_refuses(self):
        sec = _FakeSecUnconfigured
        with mock.patch.object(sec, "state", return_value="locked"), \
             mock.patch.object(self.npx, "_sec", return_value=sec):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.store_subscription_url("https://x.example/s")
        self.assertEqual(cm.exception.status, "locked")
        self.assertEqual(self._listing(), [])

    def test_store_url_unlocked_goes_vault(self):
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnlocked):
            where = self.npx.store_subscription_url("https://x.example/sub?token=t")
        self.assertEqual(where, "vault")
        self.assertEqual(_FakeSecUnlocked.table.get("net_sub_url"), "https://x.example/sub?token=t")

    def test_store_content_requires_pub(self):
        with mock.patch.object(self.npx, "_vault_pub", return_value=""):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.store_subscription_content(SUB_YAML)
        self.assertIn("加密", cm.exception.detail)
        self.assertEqual(self._listing(), [])          # 无明文兜底

    def test_store_content_sops_encrypted_0600(self):
        calls: list = []
        with mock.patch.object(self.npx, "_vault_pub", return_value="age1fake"), \
             mock.patch.object(self.npx.subprocess, "run", _FakeSops(calls)):
            where = self.npx.store_subscription_content(SUB_YAML)
        self.assertEqual(where, "vault")
        self.assertTrue(self.npx.SUB_CACHE_SOPS.is_file())
        self.assertEqual(stat.S_IMODE(self.npx.SUB_CACHE_SOPS.stat().st_mode), 0o600)
        rec = calls[0]
        self.assertIn("--input-type", rec["cmd"])            # yaml 输入型
        self.assertEqual(rec["input"], SUB_YAML.encode("utf-8"))   # r3：明文走 stdin 管道
        blob = " ".join(rec["cmd"])
        self.assertNotIn("synth-pass", blob)                 # 明文不在 argv/命令行里
        for p in self.npx.NET_DIR.iterdir():                 # 持久区只有密文形态
            self.assertNotIn("synth-pass", p.read_text(encoding="utf-8"))

    def test_store_content_failure_keeps_old_no_stderr_echo(self):
        # r3：中途故障——旧密文原样保留、暂存收走、报错只带 rc 不回显 stderr 内容
        calls: list = []
        with mock.patch.object(self.npx, "_vault_pub", return_value="age1fake"), \
             mock.patch.object(self.npx.subprocess, "run", _FakeSops(calls)):
            self.npx.store_subscription_content(SUB_YAML)
        before = self.npx.SUB_CACHE_SOPS.read_bytes()
        with mock.patch.object(self.npx, "_vault_pub", return_value="age1fake"), \
             mock.patch.object(self.npx.subprocess, "run", _FakeSops([], rc=1)):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.store_subscription_content(SUB_YAML)
        self.assertIn("rc=1", cm.exception.detail)
        self.assertNotIn("SECRET-MARKER", cm.exception.detail)   # 不回显敏感 stderr
        self.assertIn("保留", cm.exception.detail)
        self.assertEqual(self.npx.SUB_CACHE_SOPS.read_bytes(), before)   # 旧版未动
        leftovers = [p.name for p in self.npx.NET_DIR.iterdir()
                     if p.name.startswith(".subcache-")]
        self.assertEqual(leftovers, [])                          # 暂存收走
        trace = self.npx.NET_DIR / "cleanup-stale.txt"
        self.assertFalse(trace.exists() and "PARTIAL" in trace.read_text(encoding="utf-8"))

    def test_import_yaml_end_to_end_vault(self):
        _FakeSecUnlocked.table.clear()
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnlocked), \
             mock.patch.object(self.npx, "_vault_pub", return_value="age1fake"), \
             mock.patch.object(self.npx.subprocess, "run", _FakeSops([])):
            r = self.npx.import_subscription(yaml_text=SUB_YAML)
        self.assertEqual(r["node_count"], 4)
        self.assertEqual(r["storage"], "vault")
        cfg = self.npx.load_config()
        self.assertEqual(cfg["sub"]["node_count"], 4)
        # 状态汇总不泄 URL／节点真值
        st = self.npx.overview()
        blob = json.dumps(st, ensure_ascii=False)
        self.assertNotIn("synth-pass", blob)
        self.assertNotIn("198.51.100", blob)

    def test_import_without_vault_refuses_and_writes_nothing(self):
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnconfigured), \
             mock.patch.object(self.npx, "_vault_pub", return_value=""):
            with self.assertRaises(self.npx.NetworkError):
                self.npx.import_subscription(yaml_text=SUB_YAML)
        self.assertEqual(self._listing(), [])
        self.assertEqual(self.npx.load_config()["sub"]["node_count"], 0)   # 配置不动

    def test_refresh_failure_keeps_old(self):
        _FakeSecUnlocked.table.clear()
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnlocked), \
             mock.patch.object(self.npx, "_vault_pub", return_value="age1fake"), \
             mock.patch.object(self.npx.subprocess, "run", _FakeSops([])):
            self.npx.import_subscription(yaml_text=SUB_YAML)
            before = self.npx.SUB_CACHE_SOPS.read_bytes()
            with mock.patch.object(self.npx, "load_subscription_url",
                                   return_value=("https://down.example/s", "vault")), \
                 mock.patch.object(self.npx, "fetch_subscription",
                                   side_effect=self.npx.NetworkError("fetch", "挂了")):
                with self.assertRaises(self.npx.NetworkError):
                    self.npx.refresh_subscription()
        cfg = self.npx.load_config()
        self.assertEqual(cfg["sub"]["node_count"], 4)       # 旧版还在
        self.assertIn("挂了", cfg["sub"]["last_error"])
        self.assertEqual(self.npx.SUB_CACHE_SOPS.read_bytes(), before)   # 密文未动


# ---------------------------------------------------------------- mihomo：内核发现＋运行态

class TestMihomo(unittest.TestCase):
    def setUp(self):
        self.npx, self.tmp = _net_with_tmp()

    def test_find_kernel_missing_hint(self):
        cfg = self.npx.default_config()
        with mock.patch.object(self.npx.shutil, "which", return_value=None), \
             mock.patch.object(self.npx.Path, "is_file", return_value=False):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.find_kernel(cfg)
        self.assertEqual(cm.exception.status, "kernel")
        self.assertIn("自动下载", cm.exception.detail)

    def test_find_kernel_rejects_custom_bin_path(self):
        # r2：不收任意可执行路径——配置里填的 bin 不参与发现，结果只会出自可信白名单
        cfg = self.npx.default_config()
        cfg["mihomo"]["bin"] = "/tmp/evil-kernel"
        with mock.patch.object(self.npx.shutil, "which", return_value=None), \
             mock.patch.object(self.npx.Path, "is_file", return_value=True), \
             mock.patch.object(self.npx.os, "access", return_value=True):
            got = self.npx.find_kernel(cfg)
        self.assertNotEqual(got, "/tmp/evil-kernel")
        self.assertIn(got, self.npx._KERNEL_TRUSTED_PATHS)

    def test_controlled_config_has_no_direct_member(self):
        # r2：选择组不含 DIRECT——固定节点不回退直连
        nodes = self.npx.parse_subscription(SUB_YAML)["nodes"]
        cfg = self.npx.build_controlled_config(nodes, 41001, 41002, "ab" * 16)
        self.assertNotIn("- DIRECT", cfg)
        self.assertNotIn("DIRECT,", cfg)
        self.assertIn(f"  - MATCH,{self.npx.GROUP_NAME}", cfg)
        low = cfg.lower()
        self.assertNotIn("tun", low)
        self.assertNotIn("dns:", low)

    def test_status_dead_pid_not_running(self):
        self.npx._write_runtime({"pid": 999999, "mixed_port": 41001, "ctrl_port": 41002,
                                 "started_at": ""})
        st = self.npx.status()
        self.assertFalse(st["running"])
        self.assertEqual(st["pid"], 0)

    def test_stop_idempotent_no_runtime(self):
        self.assertTrue(self.npx.stop()["ok"])

    def test_start_requires_subscription_locked_refuses(self):
        cfg = self.npx.default_config() | {"mode": "mihomo"}
        with mock.patch.object(self.npx, "load_subscription_text",
                               side_effect=self.npx.NetworkError("locked", "先解锁")):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.start(cfg)
        self.assertEqual(cm.exception.status, "locked")

    def test_start_no_subscription_refuses(self):
        cfg = self.npx.default_config() | {"mode": "mihomo"}
        with mock.patch.object(self.npx, "load_subscription_text", return_value=("", "")):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx.start(cfg)
        self.assertEqual(cm.exception.status, "not_found")

    def test_apply_selection_verifies_now(self):
        names = ["节点A", "节点B"]
        calls = []

        def fake_ctrl(port, secret, method, path, body=None, timeout=2.0):
            calls.append((method, path, body))
            if method == "PUT":
                return 204, ""
            return 200, json.dumps({"now": "节点B"})   # 内核没按选择生效

        with mock.patch.object(self.npx, "_ctrl_request", fake_ctrl):
            with self.assertRaises(self.npx.NetworkError) as cm:
                self.npx._apply_selection(1, "s", "TaoExit", "节点A", names)
        self.assertIn("节点B", cm.exception.detail)
        self.assertIn("节点A", cm.exception.detail)     # 报错列可用节点，不静默回退

    def test_apply_selection_ok(self):
        with mock.patch.object(self.npx, "_ctrl_request",
                               lambda p, s, m, path, body=None, timeout=2.0:
                               (204, "") if m == "PUT" else (200, json.dumps({"now": "节点A"}))):
            self.assertEqual(self.npx._apply_selection(1, "s", "TaoExit", "节点A", ["节点A"]), "节点A")

    def test_safe_unlink_failure_leaves_trace(self):
        victim = self.tmp / "victim.yaml"
        victim.write_text("x", encoding="utf-8")
        real_unlink = Path.unlink

        def denying(self, *a, **kw):
            if self == victim:
                raise PermissionError(13, "deny")
            return real_unlink(self, *a, **kw)

        with mock.patch.object(Path, "unlink", denying):
            ok = self.npx._safe_unlink(victim)
        self.assertFalse(ok)
        trace = self.npx.NET_DIR / "cleanup-stale.txt"
        self.assertTrue(trace.is_file())               # 有界清理：删不掉留痕
        self.assertIn("victim.yaml", trace.read_text(encoding="utf-8"))

    def test_tmp_paths_refuses_without_memory_fs(self):
        # r3：普通临时目录是磁盘不算内存——无 tmpfs 明确拒启，不落盘兜底
        self.npx._TMP_ROOT = Path("/proc/tao-net-no-such/root")
        with self.assertRaises(self.npx.NetworkError) as cm:
            self.npx._tmp_paths()
        self.assertEqual(cm.exception.status, "state")
        self.assertIn("拒绝启动", cm.exception.detail)

    def test_stop_tolerates_missing_memory_fs(self):
        self.npx._TMP_ROOT = Path("/proc/tao-net-no-such/root")
        self.assertTrue(self.npx.stop()["ok"])   # 收尾路径不受拒启影响


# ---------------------------------------------------------------- CLI（tao_seat.sh 消费）

class TestCli(unittest.TestCase):
    def setUp(self):
        self.npx, _tmp = _net_with_tmp()

    def _run(self, argv, cfg):
        buf = StringIO()
        with mock.patch.object(self.npx, "load_config", return_value=cfg), \
             redirect_stdout(buf):
            rc = self.npx._cli(["network_proxy.py"] + argv)
        return rc, buf.getvalue().strip()

    def test_direct_mode_prints_direct(self):
        rc, out = self._run(["route", "--model", "m", "--base-url", "https://api.anthropic.com"],
                            self.npx.default_config())
        self.assertEqual((rc, out), (0, "direct"))

    def test_proxy_policy_prints_url(self):
        cfg = self.npx.default_config() | {"mode": "reuse",
                                           "reuse": {"host": "127.0.0.1", "port": 7890, "confirmed": True}}
        rc, out = self._run(["route", "--model", "m", "--base-url", "https://api.anthropic.com"], cfg)
        self.assertEqual((rc, out), (0, "http://127.0.0.1:7890"))

    def test_proxy_unavailable_rc3_no_direct_fallback(self):
        rc, out = self._run(["route", "--model", "m", "--base-url", "https://api.anthropic.com"],
                            self.npx.default_config() | {"mode": "mihomo"})
        self.assertEqual((rc, out), (3, ""))   # 不打 direct 兜底

    def test_router_fault_blocks_rc4(self):
        # r2：策略器故障＝fail-closed，退出码 4、不给 direct 兜底（引擎按 REQUIRED 阻止请求）
        with mock.patch.object(self.npx, "route_for", side_effect=RuntimeError("boom")):
            rc, out = self._run(["route", "--model", "m", "--base-url", "https://x.example"], {})
        self.assertEqual((rc, out), (4, ""))


# ---------------------------------------------------------------- 探测链：走代理＋fail-closed

class TestLlmProbeRouting(unittest.TestCase):
    def setUp(self):
        self.llm = _load_module(ROOT / "backend" / "llm_launcher.py", "tao_llm_launcher_probe")

    class _FakeSec:
        class SecretsError(Exception):
            pass

        @staticmethod
        def resolve(name):
            return {"llm_base_url": "https://api.anthropic.com",
                    "llm_api_key": "sk-test", "llm_model": "m1"}[name]

    def test_probe_via_proxy_and_connection_error_fail_closed(self):
        self.llm._invalidate_reg_cache()
        self.llm.set_route_hook(lambda b, m: {"via": "proxy", "proxy_url": "http://127.0.0.1:49999", "reason": ""})

        def _dead_opener(*a, **kw):
            opener = mock.Mock()
            opener.open.side_effect = urllib.error.URLError(OSError("proxy dead"))
            return opener

        with mock.patch.object(self.llm, "sec", self._FakeSec), \
             mock.patch.object(self.llm, "build_opener", _dead_opener):
            r = self.llm.probe()
        self.assertFalse(r["ok"])
        self.assertTrue(r["proxied"])
        self.assertIn("不自动改直连", r["reason"])
        self.llm.set_route_hook(None)
        self.llm._invalidate_reg_cache()

    def test_probe_policy_proxy_without_url_errors_clearly(self):
        self.llm._invalidate_reg_cache()
        self.llm.set_route_hook(lambda b, m: {"via": "proxy", "proxy_url": "", "reason": ""})
        with mock.patch.object(self.llm, "sec", self._FakeSec), \
             mock.patch.object(self.llm, "urlopen",
                               side_effect=AssertionError("直连请求不该发出")):
            r = self.llm.probe()
        self.assertFalse(r["ok"])
        self.assertIn("代理不可用", r["reason"])
        self.llm.set_route_hook(None)
        self.llm._invalidate_reg_cache()

    def test_probe_hook_crash_fails_closed_no_direct(self):
        # r2：策略器故障＝探测明报错，且不发任何请求（fail-closed）
        self.llm._invalidate_reg_cache()

        def _boom(b, m):
            raise RuntimeError("policy exploded")

        self.llm.set_route_hook(_boom)
        with mock.patch.object(self.llm, "sec", self._FakeSec), \
             mock.patch.object(self.llm, "urlopen",
                               side_effect=AssertionError("直连请求不该发出")):
            r = self.llm.probe()
        self.assertFalse(r["ok"])
        self.assertIn("直连", r["reason"])
        self.llm.set_route_hook(None)
        self.llm._invalidate_reg_cache()

    def test_probe_direct_path_unchanged_without_hook(self):
        # 旧姿势回归：没钩子＝urlopen 直连，行为与首班前一致
        self.llm._invalidate_reg_cache()

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getcode(self):
                return 200

            def read(self):
                return '{"content":[{"type":"text","text":"好"}]}'.encode("utf-8")

        with mock.patch.object(self.llm, "sec", self._FakeSec), \
             mock.patch.object(self.llm, "urlopen", return_value=_Resp()):
            r = self.llm.probe()
        self.assertTrue(r["ok"])
        self.assertFalse(r.get("proxied", False))
        self.llm._invalidate_reg_cache()


# ---------------------------------------------------------------- main.py 端点（直调函数，不经门禁）

class TestMainEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("APP_DIR", str(ROOT))
        sys.path.insert(0, str(ROOT))   # 直跑 python3 tests/… 时 sys.path 只有 tests/
        try:
            from backend import main  # noqa: F401 — 需要 fastapi
            cls.main = main
            cls.npx = main.npx
        except Exception:  # noqa: BLE001
            raise unittest.SkipTest("backend.main 导入不了（缺 fastapi 或依赖）")
        cls.tmp = Path(tempfile.mkdtemp(prefix="tao-net-main-"))
        (cls.tmp / "network").mkdir()
        npx = cls.npx
        npx.DATA_DIR = cls.tmp
        npx.NET_DIR = cls.tmp / "network"
        npx.CONFIG_PATH = cls.tmp / "network-proxy.json"
        npx.RUNTIME_PATH = npx.NET_DIR / "runtime.json"
        npx.SUB_CACHE_SOPS = npx.NET_DIR / "sub-cache.yaml.sops"
        npx.MIHOMO_LOG = npx.NET_DIR / "mihomo.log"
        npx._TMP_ROOT = cls.tmp / "shm" / "tao-net"

    def test_get_put_roundtrip(self):
        body = self.main.NetworkBody(
            mode="reuse", reuse_host="127.0.0.1", reuse_port=7890, reuse_confirmed=True,
            routing_foreign="proxy", routing_cn="direct", routing_unknown="direct",
            overrides={"glm-5.4": "direct"})
        with mock.patch.object(socket, "getaddrinfo",
                               return_value=[(socket.AF_INET, 1, 6, "", ("127.0.0.1", 7890))]):
            st = self.main.api_network_put(body)
        self.assertEqual(st["mode"], "reuse")
        self.assertEqual(st["overrides"], {"glm-5.4": "direct"})
        self.assertEqual(self.npx.load_config()["mode"], "reuse")
        got = self.main.api_network_get()
        self.assertEqual(got["reuse"]["port"], 7890)
        # 坏模式打回
        bad = self.main.NetworkBody(mode="nope")
        with self.assertRaises(Exception):
            self.main.api_network_put(bad)

    def test_sub_endpoint_yaml_vault_and_refusal(self):
        body = self.main.NetworkSubBody(yaml_text=SUB_YAML)
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnlocked), \
             mock.patch.object(self.npx, "_vault_pub", return_value="age1fake"), \
             mock.patch.object(self.npx.subprocess, "run", _FakeSops([])):
            r = self.main.api_network_sub(body)
        self.assertEqual(r["node_count"], 4)
        # 保险箱不可用：端点拒绝（400/423），不落任何东西
        with mock.patch.object(self.npx, "_sec", return_value=_FakeSecUnconfigured), \
             mock.patch.object(self.npx, "_vault_pub", return_value=""):
            from fastapi import HTTPException
            with self.assertRaises(HTTPException) as cm:
                self.main.api_network_sub(self.main.NetworkSubBody(yaml_text=SUB_YAML))
        self.assertIn(str(cm.exception.status_code), ("400", "423"))
        with self.assertRaises(Exception):
            self.main.api_network_sub(self.main.NetworkSubBody())


# ---------------------------------------------------------------- 静态检查（挂接与 r2 收紧）

class TestStaticWiring(unittest.TestCase):
    def test_seat_sh_exports_proxy_and_required(self):
        src = SEAT_SH.read_text(encoding="utf-8")
        self.assertIn("TAO_PROXY_URL", src)
        self.assertIn("TAO_PROXY_REQUIRED", src)      # r2：退出码接住，缺失＝REQUIRED
        self.assertIn("network_proxy.py", src)
        self.assertIn("route --model", src)

    def test_api_rs_reads_proxy_env_and_required(self):
        src = API_RS.read_text(encoding="utf-8")
        self.assertIn("TAO_PROXY_URL", src)
        self.assertIn("TAO_PROXY_REQUIRED", src)      # r2：REQUIRED 且无 URL＝阻止请求
        self.assertIn("Proxy::new", src)
        self.assertIn("不自动改直连", src)

    def test_frontend_settings_tab_and_calls(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('data-ui-tab="network"', html)
        self.assertIn('data-ui-pane="network"', html)
        js = APP_JS.read_text(encoding="utf-8")
        for needle in ("/api/network", "renderUiNetwork", "proxy-test", "mihomo/start"):
            self.assertIn(needle, js)
        self.assertNotIn("net-mihomo-bin", js)        # r2：内核路径输入已撤（不收任意路径）
        self.assertNotIn("本地 0600 文件", js)         # r2：明文兜底文案已撤

    def test_main_registers_endpoints(self):
        os.environ.setdefault("APP_DIR", str(ROOT))
        sys.path.insert(0, str(ROOT))
        try:
            from backend import main
        except Exception:  # noqa: BLE001
            self.skipTest("backend.main 导入不了")
        paths = {r.path for r in main.app.routes}
        for p in ("/api/network", "/api/network/sub", "/api/network/sub/refresh",
                  "/api/network/proxy-test", "/api/network/mihomo/start",
                  "/api/network/mihomo/stop"):
            self.assertIn(p, paths, p)


if __name__ == "__main__":
    unittest.main(verbosity=2)
