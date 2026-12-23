#!/usr/bin/env python3
"""v0.15 真 sops 集成测试：刁钻值逐字节往返＋换行值／保留名写入口拦截＋bin/vault 多行 stdin
（第 21 班补做：fake sops 单测测不出真 sops 对 dotenv 的行为）.

- 宿主没有真 `sops`／`age-keygen` 时整类跳过（容器内有 /usr/local/bin/sops，照跑）；
- 其余纪律同 test_vault_refs.py：全部文件操作在临时目录（哨兵守护真实 /share/config），
  建库用真 age-keygen＋真 sops（走 vt.create／save_refs 产品路径，不手拼密文）；
  REST 级用 secrets.ref_set／resolve／refs_list 直接调（无 HTTP、零真实审计写）；
  bin/vault 对本地打桩 HTTP 服务跑子进程（多行值应在本地拒绝，不发请求）。
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# backend/secrets.py 与标准库 secrets 同名；独立模块名加载（同 test_vault_refs.py 姿势）
import importlib.util  # noqa: E402

BACKEND = ROOT / "backend"
_spec = importlib.util.spec_from_file_location("studio_secrets", str(BACKEND / "secrets.py"))
secrets = importlib.util.module_from_spec(_spec)
sys.modules["studio_secrets"] = secrets
_spec.loader.exec_module(secrets)
vt = secrets.vt

# --------------------------------------------------------------- 真实 /share/config 哨兵
_REAL_CFG = Path("/share/config")
_CFG_SNAPSHOT: "dict[str, str] | None" = None


def _cfg_snapshot() -> "dict[str, str] | None":
    if not _REAL_CFG.is_dir():
        return None
    snap: dict[str, str] = {}
    for p in sorted(_REAL_CFG.iterdir()):
        try:
            if p.is_dir():
                snap[p.name] = "dir"
            else:
                st = p.stat()
                snap[p.name] = f"file:{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            snap[p.name] = "unreadable"
    return snap


def setUpModule() -> None:
    global _CFG_SNAPSHOT
    _CFG_SNAPSHOT = _cfg_snapshot()


def tearDownModule() -> None:
    if _CFG_SNAPSHOT is None:
        return
    after = _cfg_snapshot()
    if after != _CFG_SNAPSHOT:
        raise AssertionError(
            "测试运行改变了真实 /share/config/（红线）；before=%r after=%r"
            % (_CFG_SNAPSHOT, after))


FAKE_APP_ID = "cli_fake_integration_21"
FAKE_APP_SECRET = "fake-integration-secret-21"
PASSPHRASE = "pw-correct-21"

# 八个刁钻值（补做工单顺序 4 第 1 条）
TRICKY_VALUES = {
    "lead_trail": "  lead-and-trail  ",
    "dq": '"double-quoted"',
    "sq": "'single-quoted'",
    "tab_in": "tab\tinside",
    "eq_in": "a=b=c",
    "hash_start": "#hash-start",
    "uni": "ünicode-密码-🔑",
    "long_3000": "x" * 3000,
}

_MODE = lambda p: oct(stat.S_IMODE(p.stat().st_mode))[-3:]  # noqa: E731


class _RecorderFeishu:
    def __init__(self):
        self.calls: list[tuple] = []

    def init(self, app_id, app_secret):
        self.calls.append(("init", app_id, app_secret))

    def start(self):
        self.calls.append(("start",))

    def reset_credentials(self):
        self.calls.append(("reset",))


@unittest.skipUnless(shutil.which("sops") and shutil.which("age-keygen"),
                     "宿主没有真 sops／age-keygen，整类跳过（容器内跑）")
class TestRealSopsIntegration(unittest.TestCase):
    """真 sops＋真 age-keygen 的集成测试（临时目录）."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_int_"))
        self.feishu = _RecorderFeishu()
        # 只隔离路径模块属性；sops／age-keygen 用真工具（PATH 解析），不覆盖
        self.patches = {
            "SECRETS_DIR": self.tmp,
            "CIPHER_PATH": self.tmp / "feishu.env.sops",
            "VAULT_SOPS_PATH": self.tmp / "vault.sops",
            "KEY_PATH": self.tmp / "age.key.age",
            "KEY_VAULT_PATH": self.tmp / "age.key.vault",
            "PUB_PATH": self.tmp / ".age.pub",
        }
        self._saved = {k: getattr(secrets, k) for k in self.patches}
        for k, v in self.patches.items():
            setattr(secrets, k, v)
        self._saved_vt = {k: getattr(vt, k) for k in
                          ("SECRETS_DIR", "PUB_PATH", "VAULT_SOPS_PATH", "CIPHER_PATH")}
        vt.SECRETS_DIR = self.tmp
        vt.PUB_PATH = self.tmp / ".age.pub"
        vt.VAULT_SOPS_PATH = self.tmp / "vault.sops"
        vt.CIPHER_PATH = self.tmp / "feishu.env.sops"
        with secrets._lock:
            secrets._age_key = ""
            secrets._attempts = 0
            secrets._locked_until = 0.0
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(secrets, k, v)
        for k, v in self._saved_vt.items():
            setattr(vt, k, v)
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)
        for p in sorted(self.tmp.rglob("*"), reverse=True):
            try:
                if p.is_file():
                    p.chmod(0o700)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _setup_unlocked(self) -> None:
        """真工具建库→写两条内置→真口令解锁（全程产品路径）."""
        vt.create(PASSPHRASE, base_dir=self.tmp)
        pub = (self.tmp / ".age.pub").read_text(encoding="utf-8").strip()
        now = vt._now_iso()
        values = {vt.BUILTIN_REFS[0]: FAKE_APP_ID, vt.BUILTIN_REFS[1]: FAKE_APP_SECRET}
        meta = {n: {"builtin": True, "note": n, "added_at": now} for n in values}
        vt.save_refs(pub, values, meta)
        st = secrets.unlock(PASSPHRASE, self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertTrue((self.tmp / "vault.sops").is_file())
        self.assertEqual(_MODE(self.tmp / "vault.sops"), "600")

    def test_tricky_values_roundtrip_verbatim(self):
        """八个刁钻值经 ref_set→resolve 逐字节相同（首尾空格／引号／tab／＝／＃／unicode／长值）."""
        self._setup_unlocked()
        for name, value in TRICKY_VALUES.items():
            r = secrets.ref_set(name, value)
            self.assertTrue(r["ok"], name)
        for name, value in TRICKY_VALUES.items():
            got = secrets.resolve(name)
            self.assertEqual(got, value, f"值不保真: {name}")
            self.assertGreater(len(got), 0)
        self.assertEqual(secrets.resolve("feishu_app_secret"), FAKE_APP_SECRET)
        # refs 列表照旧不含任何真值
        blob = json.dumps(secrets.refs_list(), ensure_ascii=False)
        for v in TRICKY_VALUES.values():
            self.assertNotIn(v, blob)

    def test_newline_value_rejected_table_safe(self):
        """换行值（注入行／PEM 多行）ref_set 拒 400；表不受影响，上锁→原口令解锁照常."""
        self._setup_unlocked()
        for bad in ("x\nfeishu_app_secret=evil",
                    "-----BEGIN PRIVATE KEY-----\nMIIfake\n-----END PRIVATE KEY-----"):
            with self.assertRaises(secrets.SecretsError) as cm:
                secrets.ref_set("ml_test", bad)
            self.assertEqual(cm.exception.status, "bad_params")
            self.assertIn("换行", cm.exception.detail)
        # 表不受影响：ml_test 没写进去、内置原值仍在、列表可出
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("ml_test")
        self.assertEqual(cm.exception.status, "not_found")
        self.assertEqual(secrets.resolve("feishu_app_secret"), FAKE_APP_SECRET)
        names = [x["name"] for x in secrets.refs_list()]
        self.assertNotIn("ml_test", names)
        secrets.lock(self.feishu)
        st = secrets.unlock(PASSPHRASE, self.feishu)
        self.assertEqual(st["state"], "unlocked")

    def test_reserved_names_rejected_table_safe(self):
        """保留名（__meta__／__x／sops_mac／sops）ref_set 拒 400；之后仍能解锁."""
        self._setup_unlocked()
        for name in ("__meta__", "__x", "sops_mac", "sops"):
            with self.assertRaises(secrets.SecretsError) as cm:
                secrets.ref_set(name, "v")
            self.assertEqual(cm.exception.status, "bad_params")
            self.assertIn("保留名", cm.exception.detail)
        self.assertEqual(secrets.resolve("feishu_app_secret"), FAKE_APP_SECRET)
        secrets.lock(self.feishu)
        st = secrets.unlock(PASSPHRASE, self.feishu)
        self.assertEqual(st["state"], "unlocked")
        names = [x["name"] for x in secrets.refs_list()]
        for bad in ("__meta__", "__x", "sops_mac", "sops"):
            self.assertNotIn(bad, names)


# ---------------------------------------------------------------- bin/vault 多行 stdin

_BIN_VAULT = ROOT / "bin" / "vault"
_STUB_ROUTES: dict = {}
_STUB_CAPTURED: list = []


class _StubApiHandler(http.server.BaseHTTPRequestHandler):

    def log_message(self, *a):  # noqa: N802 — 静音
        pass

    def do_POST(self):  # noqa: N802
        _STUB_CAPTURED.append(("POST", self.path))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("sops") and shutil.which("age-keygen"),
                     "宿主没有真 sops／age-keygen，整类跳过（容器内跑）")
class TestBinVaultMultiline(unittest.TestCase):
    """M2：bin/vault set 多行 stdin 退出码 1、不发请求（与真 sops 无关，同哨兵纪律）."""

    def test_multiline_stdin_exit_1_no_request(self):
        _STUB_ROUTES.clear()
        _STUB_CAPTURED.clear()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubApiHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        def _stop():
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)

        self.addCleanup(_stop)
        env = dict(os.environ)
        env["STUDIO_PORT"] = str(srv.server_address[1])
        r = subprocess.run(
            [sys.executable, str(_BIN_VAULT), "set", "ml_test"],
            input="line1\nfeishu_app_secret=evil\n",
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 1, f"多行 stdin 应退出 1，实得 {r.returncode}")
        self.assertIn("换行", r.stderr)
        self.assertEqual(_STUB_CAPTURED, [], "多行值必须在本地拒绝、不发出请求")


if __name__ == "__main__":
    unittest.main(verbosity=2)
