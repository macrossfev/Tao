#!/usr/bin/env python3
"""v0.15 单测：密钥代码表（vault.sops）＋旧文件迁移＋取用接口＋席位命令 bin/vault
（README 第二十七节 7 小节第 1、4、5 条）.

- 全部文件操作在临时目录（绝不碰真实 /share/config，哨兵守护同 test_v013.py）；
- age-keygen／sops 用 fake 可执行脚本（行为可断言、无网络）；
- 旧 `feishu.env.sops` 迁移样本由第 20 班的既有落盘机制（vt.seal_secret，即 v0.14
  setup 的写库路径）在临时目录用假凭据生成，不手工拼密文；
- REST 取用接口直接调 FastAPI 路由函数（无 HTTP、audit 打桩，零真实审计写）；
- bin/vault 对本地打桩 HTTP 服务跑子进程（STUDIO_PORT 指过去，零真实控制面依赖）。

跑法（容器内或宿主）：python3 tests/test_vault_refs.py   （标准库 unittest）
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
ROOT = Path(__file__).resolve().parent.parent
# 只加仓库根（backend.main 包姿势）；不加 BACKEND 本身——否则 backend/auth.py 的
# `import secrets` 会命中 backend/secrets.py 遮蔽标准库（test_v014_api 同坑规避）
sys.path.insert(0, str(ROOT))

# backend/secrets.py 与标准库 secrets 同名；独立模块名加载（同 test_v013.py 姿势）
import importlib.util  # noqa: E402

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


FAKE_PUB = "age1fakepubkeyaaaaaaaaaaaaaaaaaaaaaa"
FAKE_PRIV = "AGE-SECRET-KEY-1FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE"
FAKE_APP_ID = "cli_fake123"
FAKE_APP_SECRET = "fakesecret-abc-0123456789"
FAKE_CUSTOM = "custom-value-xyz-9876"


def _write_exec(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _fake_keygen(bin_dir: Path) -> None:
    _write_exec(bin_dir / "age-keygen",
                "#!/bin/sh\n"
                "echo 'Public key: " + FAKE_PUB + "' >&2\n"
                "echo '# public key: " + FAKE_PUB + "'\n"
                "echo '" + FAKE_PRIV + "'\n")


def _fake_sops(bin_dir: Path, state: Path) -> None:
    _write_exec(bin_dir / "sops", (
        "#!/usr/bin/env python3\n"
        "import sys, os\n"
        "a = sys.argv[1:]\n"
        "st = os.environ['FAKE_SOPS_STATE']\n"
        "if a and a[0] == '-e':\n"
        "    out = a[a.index('--output') + 1]\n"
        "    data = open(a[-1], 'rb').read()\n"
        "    open(out, 'wb').write(b'ENC[FAKE-CIPHERTEXT]\\n')\n"
        "    open(st + '/plain', 'wb').write(data)\n"
        "    open(st + '/pub', 'w').write(a[a.index('--age') + 1])\n"
        "elif a and a[0] == '-d':\n"
        "    key = os.environ.get('SOPS_AGE_KEY', '')\n"
        "    want = open(st + '/want_key').read().strip()\n"
        "    pf = st + '/plain'\n"
        "    if key == want and os.path.exists(pf):\n"
        "        sys.stdout.write(open(pf).read())\n"
        "    else:\n"
        "        sys.stderr.write('sops: decryption failed\\n')\n"
        "        sys.exit(128)\n"
        "else:\n"
        "    sys.stderr.write('usage\\n')\n"
        "    sys.exit(2)\n"))
    state.mkdir(parents=True, exist_ok=True)
    (state / "want_key").write_text(FAKE_PRIV)


def _mode(path: Path) -> str:
    return oct(stat.S_IMODE(path.stat().st_mode))[-3:]


class _RecorderFeishu:
    def __init__(self):
        self.calls: list[tuple] = []

    def init(self, app_id, app_secret):
        self.calls.append(("init", app_id, app_secret))

    def start(self):
        self.calls.append(("start",))

    def reset_credentials(self):
        self.calls.append(("reset",))


class _RefsTestCase(unittest.TestCase):
    """公共底座：临时目录＋fake 工具＋secrets/vt 路径全部隔离."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_refs_"))
        self.state = self.tmp / "state"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        _fake_keygen(self.bin)
        _fake_sops(self.bin, self.state)
        self.feishu = _RecorderFeishu()
        self.patches = {
            "SOPS_BIN": str(self.bin / "sops"),
            "AGE_BIN": str(self.bin / "age"),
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
                          ("AGE_KEYGEN_BIN", "SOPS_BIN", "SECRETS_DIR",
                           "PUB_PATH", "VAULT_SOPS_PATH", "CIPHER_PATH")}
        vt.AGE_KEYGEN_BIN = str(self.bin / "age-keygen")
        vt.SOPS_BIN = str(self.bin / "sops")
        vt.SECRETS_DIR = self.tmp
        vt.PUB_PATH = self.tmp / ".age.pub"
        vt.VAULT_SOPS_PATH = self.tmp / "vault.sops"
        vt.CIPHER_PATH = self.tmp / "feishu.env.sops"
        os.environ["FAKE_SOPS_STATE"] = str(self.state)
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
        os.environ.pop("FAKE_SOPS_STATE", None)
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)

    def _legacy_state(self, pw="pw-correct") -> None:
        """旧 v0.14 状态样本：建库＋用 v0.14 的写库路径（seal_secret）落旧密文."""
        vt.create(pw, base_dir=self.tmp)
        pub = (self.tmp / ".age.pub").read_text(encoding="utf-8").strip()
        env_text = f"FEISHU_APP_ID={FAKE_APP_ID}\nFEISHU_APP_SECRET={FAKE_APP_SECRET}\n"
        vt.seal_secret(pub, env_text, out_path=self.tmp / "feishu.env.sops",
                       sops_bin=vt.SOPS_BIN)

    def _legacy_state_raw(self, app_secret: str, pw="pw-correct") -> None:
        """旧 v0.14 状态样本（病态真值版）：app_secret 原样写入旧密文，不做任何规整."""
        vt.create(pw, base_dir=self.tmp)
        pub = (self.tmp / ".age.pub").read_text(encoding="utf-8").strip()
        env_text = f"FEISHU_APP_ID={FAKE_APP_ID}\nFEISHU_APP_SECRET={app_secret}\n"
        vt.seal_secret(pub, env_text, out_path=self.tmp / "feishu.env.sops",
                       sops_bin=vt.SOPS_BIN)


class TestRefsTable(_RefsTestCase):
    """27.7-1 前半：代码表建库／读写往返（fake sops，临时目录）."""

    def test_save_load_roundtrip_and_perms(self):
        pub = vt.create("pw-correct", base_dir=self.tmp)
        values = {"feishu_app_id": FAKE_APP_ID, "feishu_app_secret": FAKE_APP_SECRET,
                  "zotero_password": FAKE_CUSTOM}
        meta = {"feishu_app_id": {"builtin": True, "note": "飞书 App ID",
                                  "added_at": "2026-12-05T12:00:00+0800"}}
        vt.save_refs(pub, values, meta)
        f = self.tmp / "vault.sops"
        self.assertTrue(f.is_file())
        self.assertEqual(_mode(f), "600")
        raw = f.read_text()
        for secret in (FAKE_APP_SECRET, FAKE_CUSTOM, FAKE_APP_ID):
            self.assertNotIn(secret, raw)          # 密文零明文（键名明文属 sops 正常格式）
        got, got_meta = vt.load_refs(FAKE_PRIV, f)
        self.assertEqual(got, values)
        self.assertEqual(got_meta, meta)

    def test_duplicate_names_rejected(self):
        pub = vt.create("pw-correct", base_dir=self.tmp)
        text = "aaa=1\nbbb=2\naaa=3\n"
        cipher = self.tmp / "vault.sops"
        vt.seal_secret(pub, text, out_path=cipher, sops_bin=vt.SOPS_BIN)
        with self.assertRaises(vt.VaultError) as cm:
            vt.load_refs(FAKE_PRIV, cipher)
        self.assertEqual(cm.exception.status, "crypto")
        self.assertIn("重名", cm.exception.detail)

    def test_bad_meta_tolerated(self):
        """坏 __meta__ 行不致命：值照常读出、meta 置空、stderr 有告警."""
        pub = vt.create("pw-correct", base_dir=self.tmp)
        text = 'aaa=1\n__meta__=not-json\n'
        cipher = self.tmp / "vault.sops"
        vt.seal_secret(pub, text, out_path=cipher, sops_bin=vt.SOPS_BIN)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got, got_meta = vt.load_refs(FAKE_PRIV, cipher)
        self.assertEqual(got, {"aaa": "1"})
        self.assertEqual(got_meta, {})
        self.assertIn("__meta__", err.getvalue())

    def test_name_rules(self):
        for good in ("a", "feishu_app_id", "z0_9", "x" * 40):
            self.assertEqual(vt.validate_ref_name(good), good)
        for bad in ("", "A", "With-Upper", "has space", "x" * 41, "中文", "a.b",
                    "__meta__", "__x", "__dup", "sops_mac", "sops"):
            with self.assertRaises(vt.VaultError) as cm:
                vt.validate_ref_name(bad)
            self.assertEqual(cm.exception.status, "bad_params")
            if bad in ("__meta__", "__x", "__dup", "sops_mac", "sops"):
                self.assertIn("保留名", cm.exception.detail)

    def test_value_rules(self):
        """值校验：非空、不含换行（\\n／\\r）、长度 ≤ 4096；其余字符原样合法."""
        with self.assertRaises(vt.VaultError) as cm:
            vt.validate_ref_value("")
        self.assertEqual(cm.exception.status, "bad_params")
        for bad in ("a\nb", "a\rb", "x\nfeishu_app_secret=evil"):
            with self.assertRaises(vt.VaultError) as cm:
                vt.validate_ref_value(bad)
            self.assertEqual(cm.exception.status, "bad_params")
            self.assertIn("换行", cm.exception.detail)
        with self.assertRaises(vt.VaultError) as cm:
            vt.validate_ref_value("x" * (vt.REF_VALUE_MAX_LEN + 1))
        self.assertEqual(cm.exception.status, "bad_params")
        long_ok = "x" * vt.REF_VALUE_MAX_LEN
        self.assertEqual(vt.validate_ref_value(long_ok), long_ok)

    def test_values_stored_verbatim(self):
        """M1 保真：首尾空格／引号／制表符／＝／＃／unicode 经存→解逐字节相同."""
        pub = vt.create("pw-correct", base_dir=self.tmp)
        values = {
            "lead_trail": "  lead-and-trail  ",
            "dq": '"double-quoted"',
            "sq": "'single-quoted'",
            "tab_in": "tab\tinside",
            "eq_in": "a=b=c",
            "hash_start": "#hash-start",
            "uni": "ünicode-密码-🔑",
        }
        vt.save_refs(pub, values)
        got, _meta = vt.load_refs(FAKE_PRIV, self.tmp / "vault.sops")
        self.assertEqual(got, values)


class TestLegacyMigration(_RefsTestCase):
    """27.7-1 后半：旧 feishu.env.sops 自动迁移（改名归档、幂等）＋取用闸（27.7-4）."""

    def test_migration_on_unlock(self):
        self._legacy_state()
        self.assertFalse((self.tmp / "vault.sops").is_file())
        st = secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        # 迁移产物：代码表在、旧密文改名归档（0600）
        self.assertTrue((self.tmp / "vault.sops").is_file())
        self.assertFalse((self.tmp / "feishu.env.sops").is_file())
        arc = self.tmp / "feishu.env.sops.migrated"
        self.assertTrue(arc.is_file())
        self.assertEqual(_mode(arc), "600")
        # 代码表两条内置、值与旧密文一致
        got, meta = vt.load_refs(secrets._age_key, self.tmp / "vault.sops")
        self.assertEqual(got["feishu_app_id"], FAKE_APP_ID)
        self.assertEqual(got["feishu_app_secret"], FAKE_APP_SECRET)
        self.assertTrue(meta["feishu_app_id"].get("builtin"))
        # 凭据照常注入环境＋飞书启动
        self.assertEqual(os.environ.get("FEISHU_APP_ID"), FAKE_APP_ID)
        self.assertIn(("start",), self.feishu.calls)

    def test_migration_raw_value_consistent(self):
        """v0.15.1 一致性收尾：旧文件病态值（首尾空格／引号）首次解锁传给飞书的值
        ＝迁入代码表后 resolve 出来的值（两边都走原样解析，不 strip／不去引号）。"""
        for raw in ('  spaced-secret  ', '"quoted-secret"', "'single-quoted-secret'"):
            with self.subTest(raw=raw):
                self.setUp()          # 每个 case 一套干净的临时目录
                try:
                    self._legacy_state_raw(raw)
                    secrets.unlock("pw-correct", self.feishu)
                    init_args = [c for c in self.feishu.calls if c[0] == "init"][0]
                    got_init = init_args[2]                  # init 收到的 app_secret
                    got_resolve = secrets.resolve("feishu_app_secret")
                    self.assertEqual(got_init, raw, "首次解锁传给飞书的值应原样")
                    self.assertEqual(got_resolve, raw, "resolve 应与首次解锁一致")
                    self.assertEqual(got_init, got_resolve)
                finally:
                    self.tearDown()

    def test_migration_idempotent(self):
        self._legacy_state()
        secrets.unlock("pw-correct", self.feishu)
        table = self.tmp / "vault.sops"
        first = table.read_bytes()
        # ① 已迁移后再次解锁（lock→unlock）：不重写表、归档仍在
        secrets.lock(self.feishu)
        secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(table.read_bytes(), first)
        self.assertTrue((self.tmp / "feishu.env.sops.migrated").is_file())
        # ② 归档残留场景：旧文件又出现而表已在 → 只归档、不动表
        (self.tmp / "feishu.env.sops").write_text("ENC[FAKE-STALE]\n")
        os.chmod(self.tmp / "feishu.env.sops", 0o600)
        secrets.lock(self.feishu)
        secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(table.read_bytes(), first)
        self.assertFalse((self.tmp / "feishu.env.sops").is_file())
        self.assertTrue((self.tmp / "feishu.env.sops.migrated").is_file())
        got, _ = vt.load_refs(secrets._age_key, table)
        self.assertEqual(got["feishu_app_secret"], FAKE_APP_SECRET)

    def test_migration_failure_keeps_old_file(self):
        self._legacy_state()
        # 只废 -e（重加密）的 fake sops：-d 委托给正常 fake，解锁读旧文件不受影响
        broken = self.bin / "sops-broken"
        _write_exec(broken,
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"-e\" ]; then echo 'seal boom' >&2; exit 3; fi\n"
                    f"exec '{self.bin / 'sops'}' \"$@\"\n")
        old_sops = vt.SOPS_BIN
        vt.SOPS_BIN = str(broken)
        secrets.SOPS_BIN = str(broken)
        try:
            st = secrets.unlock("pw-correct", self.feishu)   # 迁移失败不挡解锁
        finally:
            vt.SOPS_BIN = old_sops
            secrets.SOPS_BIN = self.patches["SOPS_BIN"]
        self.assertEqual(st["state"], "unlocked")
        self.assertFalse((self.tmp / "vault.sops").is_file(), "失败半程不得留坏表")
        self.assertTrue((self.tmp / "feishu.env.sops").is_file(), "旧文件必须保留")
        self.assertFalse((self.tmp / "feishu.env.sops.migrated").is_file())
        self.assertEqual(os.environ.get("FEISHU_APP_ID"), FAKE_APP_ID)

    def test_migration_skipped_without_pub(self):
        # 旧 age 后门库（无 .age.pub）：解锁照常，迁移跳过、旧文件保留
        _legacy_age = self.bin / "age"
        _write_exec(_legacy_age,
                    "#!/bin/sh\nread -r PW\n"
                    "if [ \"$PW\" = \"pw-legacy\" ]; then\n"
                    f"  echo '{FAKE_PRIV}'\n  exit 0\nfi\n"
                    "echo 'age: error: incorrect passphrase' >&2\nexit 1\n")
        (self.tmp / "age.key.age").write_text("FAKE-AGE-CIPHERTEXT\n")
        os.chmod(self.tmp / "age.key.age", 0o600)
        (self.tmp / "feishu.env.sops").write_text("ENC[FAKE-CIPHERTEXT]\n")
        os.chmod(self.tmp / "feishu.env.sops", 0o600)
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "plain").write_text(
            f"FEISHU_APP_ID={FAKE_APP_ID}\nFEISHU_APP_SECRET={FAKE_APP_SECRET}\n")
        st = secrets.unlock("pw-legacy", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertEqual(st["format"], "age")
        self.assertFalse((self.tmp / "vault.sops").is_file())
        self.assertTrue((self.tmp / "feishu.env.sops").is_file())

    def test_refs_list_serialization_has_no_values(self):
        """27.7-4：refs 列表序列化后不含任何真值字段."""
        self._legacy_state()
        secrets.unlock("pw-correct", self.feishu)
        r = secrets.ref_set("zotero_password", FAKE_CUSTOM, note="Zotero")
        self.assertTrue(r["ok"])
        refs = secrets.refs_list()
        blob = json.dumps(refs, ensure_ascii=False)
        for secret in (FAKE_APP_SECRET, FAKE_CUSTOM, FAKE_APP_ID):
            self.assertNotIn(secret, blob)
        self.assertNotIn('"value"', blob)
        names = [x["name"] for x in refs]
        self.assertEqual(names[:2], ["feishu_app_id", "feishu_app_secret"])  # 内置在前
        by_name = {x["name"]: x for x in refs}
        self.assertTrue(by_name["feishu_app_id"]["builtin"])
        self.assertFalse(by_name["zotero_password"]["builtin"])
        self.assertTrue(by_name["feishu_app_id"]["has_value"])
        self.assertEqual(by_name["zotero_password"]["note"], "Zotero")

    def test_resolve_and_delete_rules(self):
        """27.7-4：解锁后 resolve 回真值；内置删除 403（builtin_protected）；删自定义成功."""
        self._legacy_state()
        secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(secrets.resolve("feishu_app_secret"), FAKE_APP_SECRET)
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("no_such_name")
        self.assertEqual(cm.exception.status, "not_found")
        secrets.ref_set("tmp_entry", "v-1")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.ref_delete("feishu_app_id")
        self.assertEqual(cm.exception.status, "builtin_protected")
        r = secrets.ref_delete("tmp_entry")
        self.assertEqual(r["name"], "tmp_entry")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("tmp_entry")
        self.assertEqual(cm.exception.status, "not_found")

    def test_ref_set_rejects_newline_and_reserved(self):
        """M2/M3 写入口拦截（解锁态）：换行值与保留名 bad_params；表不受影响、可再解锁."""
        self._legacy_state()
        secrets.unlock("pw-correct", self.feishu)
        for bad_value in ("x\nfeishu_app_secret=evil",
                          "-----BEGIN CERT-----\nabc\n-----END CERT-----"):
            with self.assertRaises(secrets.SecretsError) as cm:
                secrets.ref_set("ml_test", bad_value)
            self.assertEqual(cm.exception.status, "bad_params")
            self.assertIn("换行", cm.exception.detail)
        for bad_name in ("__meta__", "__x", "sops_mac", "sops"):
            with self.assertRaises(secrets.SecretsError) as cm:
                secrets.ref_set(bad_name, "v")
            self.assertEqual(cm.exception.status, "bad_params")
            self.assertIn("保留名", cm.exception.detail)
        # 表不受影响：原内置值仍在；上锁 → 原口令再解锁照常
        self.assertEqual(secrets.resolve("feishu_app_secret"), FAKE_APP_SECRET)
        secrets.lock(self.feishu)
        st = secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")

    def test_locked_and_unconfigured_gates(self):
        """27.7-4：未解锁 resolve／refs／set 一律 'locked'；未配置 'unconfigured'."""
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("feishu_app_id")
        self.assertEqual(cm.exception.status, "unconfigured")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.refs_list()
        self.assertEqual(cm.exception.status, "unconfigured")
        self._legacy_state()
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("feishu_app_id")
        self.assertEqual(cm.exception.status, "locked")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.ref_set("abc", "v")
        self.assertEqual(cm.exception.status, "locked")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.ref_delete("abc")
        self.assertEqual(cm.exception.status, "locked")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.refs_list()
        self.assertEqual(cm.exception.status, "locked")

    def test_reset_clears_table_and_archive(self):
        self._legacy_state()
        secrets.unlock("pw-correct", self.feishu)
        secrets.ref_set("tmp_entry", "v-1")
        st = secrets.reset("pw-correct", self.feishu)
        self.assertEqual(st["state"], "unconfigured")
        for f in ("vault.sops", "feishu.env.sops", "feishu.env.sops.migrated",
                  "age.key.vault", ".age.pub"):
            self.assertFalse((self.tmp / f).is_file(), f)


class TestRefsRoutes(unittest.TestCase):
    """27.7-4 接口级：四个取用接口状态码（直接调路由函数；sec 打桩、audit 打桩）."""

    @classmethod
    def setUpClass(cls):
        try:
            import fastapi  # noqa: F401
            sys.path.insert(0, str(BACKEND.parent))
            from backend import main as studio_main
            cls.m = studio_main
        except Exception as e:  # noqa: BLE001 — 宿主无 fastapi／无 /app 挂载：容器内跑
            raise unittest.SkipTest(
                f"接口级断言容器内跑（宿主缺依赖或 /app 挂载，属预期）: {type(e).__name__}")

    def setUp(self):
        self._orig = (self.m.sec.refs_list, self.m.sec.ref_set,
                      self.m.sec.ref_delete, self.m.sec.resolve, self.m.audit)
        self.m.audit = lambda *a, **k: None

    def tearDown(self):
        (self.m.sec.refs_list, self.m.sec.ref_set,
         self.m.sec.ref_delete, self.m.sec.resolve, self.m.audit) = self._orig

    def _err(self, status: str):
        return self.m.sec.SecretsError(status, status)

    def test_refs_list_codes(self):
        self.m.sec.refs_list = lambda: (_ for _ in ()).throw(self._err("locked"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_refs_list()
        self.assertEqual(cm.exception.status_code, 423)
        self.assertEqual(cm.exception.detail.get("reason"), "locked")
        self.m.sec.refs_list = lambda: (_ for _ in ()).throw(self._err("unconfigured"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_refs_list()
        self.assertEqual(cm.exception.status_code, 409)

    def test_resolve_codes(self):
        body = self.m.VaultResolveBody(name="feishu_app_secret")
        self.m.sec.resolve = lambda n: (_ for _ in ()).throw(self._err("locked"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_resolve(body)
        self.assertEqual(cm.exception.status_code, 423)
        self.m.sec.resolve = lambda n: (_ for _ in ()).throw(self._err("unconfigured"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_resolve(body)
        self.assertEqual(cm.exception.status_code, 409)
        self.m.sec.resolve = lambda n: (_ for _ in ()).throw(self._err("not_found"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_resolve(body)
        self.assertEqual(cm.exception.status_code, 404)
        self.m.sec.resolve = lambda n: (_ for _ in ()).throw(self._err("bad_params"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_resolve(body)
        self.assertEqual(cm.exception.status_code, 400)
        self.m.sec.resolve = lambda n: "fake-secret-value"
        r = self.m.api_vault_resolve(body)
        self.assertEqual(r["value"], "fake-secret-value")
        self.assertEqual(r["name"], "feishu_app_secret")

    def test_ref_set_codes(self):
        body = self.m.VaultRefBody(name="x", value="v")
        self.m.sec.ref_set = lambda n, v, note=None: (_ for _ in ()).throw(self._err("locked"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_ref_set(body)
        self.assertEqual(cm.exception.status_code, 423)
        self.m.sec.ref_set = lambda n, v, note=None: (_ for _ in ()).throw(self._err("bad_params"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_ref_set(body)
        self.assertEqual(cm.exception.status_code, 400)
        self.m.sec.ref_set = lambda n, v, note=None: {"ok": True, "name": n}
        self.assertEqual(self.m.api_vault_ref_set(body)["ok"], True)

    def test_ref_delete_codes(self):
        self.m.sec.ref_delete = lambda n: (_ for _ in ()).throw(self._err("builtin_protected"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_ref_delete("feishu_app_id")
        self.assertEqual(cm.exception.status_code, 403)
        self.m.sec.ref_delete = lambda n: (_ for _ in ()).throw(self._err("not_found"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_ref_delete("nope")
        self.assertEqual(cm.exception.status_code, 404)
        self.m.sec.ref_delete = lambda n: (_ for _ in ()).throw(self._err("locked"))
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_ref_delete("nope")
        self.assertEqual(cm.exception.status_code, 423)

    def test_no_401_in_map(self):
        """错误码纪律：401 只留给登录门禁——代码表错误映射里不得出现 401."""
        self.assertNotIn(401, self.m._VAULT_REFS_ERR_CODE.values())


# ---------------------------------------------------------------- bin/vault 席位命令

_BIN_VAULT = ROOT / "bin" / "vault"
_STUB_ROUTES: dict = {}
_STUB_CAPTURED: list = []


class _StubApiHandler(http.server.BaseHTTPRequestHandler):

    def log_message(self, *a):  # noqa: N802 — 静音
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else None

    def _send(self, code, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        _STUB_CAPTURED.append(("GET", self.path, None))
        code, obj = _STUB_ROUTES.get(("GET", self.path.split("?")[0]), (404, {"detail": "no"}))
        self._send(code, obj)

    def do_POST(self):  # noqa: N802
        body = self._body()
        _STUB_CAPTURED.append(("POST", self.path, body))
        code, obj = _STUB_ROUTES.get(("POST", self.path.split("?")[0]), (404, {"detail": "no"}))
        self._send(code, obj)


class TestBinVault(unittest.TestCase):
    """27.7-5：vault resolve 未解锁退出 23／解锁后输出真值；vault set 从 stdin 读值."""

    def _serve(self, routes: dict):
        _STUB_ROUTES.clear()
        _STUB_ROUTES.update(routes)
        _STUB_CAPTURED.clear()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubApiHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        def _stop():
            srv.shutdown()      # 先停 serve_forever 循环，join 才能返回
            srv.server_close()
            th.join(timeout=2)

        self.addCleanup(_stop)
        return srv.server_address[1]

    def _run(self, port: int, args: list[str], stdin: str | None = None):
        env = dict(os.environ)
        env["STUDIO_PORT"] = str(port)
        return subprocess.run(
            [sys.executable, str(_BIN_VAULT), *args],
            input=stdin, capture_output=True, text=True, env=env, timeout=30)

    def test_resolve_unlocked_prints_value(self):
        port = self._serve({("POST", "/api/vault/resolve"):
                            (200, {"ok": True, "name": "feishu_app_secret",
                                   "value": "fake-secret-value"})})
        r = self._run(port, ["resolve", "feishu_app_secret"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "fake-secret-value\n")
        self.assertNotIn("fake-secret-value", r.stderr)
        self.assertEqual(_STUB_CAPTURED[0][2], {"name": "feishu_app_secret"})

    def test_resolve_locked_exit_23(self):
        port = self._serve({("POST", "/api/vault/resolve"):
                            (423, {"detail": {"reason": "locked",
                                              "hint": "请主人在网页解锁保险箱"}})})
        r = self._run(port, ["resolve", "feishu_app_secret"])
        self.assertEqual(r.returncode, 23, f"未解锁应退出 23，实得 {r.returncode}")
        self.assertIn("请主人在网页解锁", r.stderr)
        self.assertEqual(r.stdout, "", "未解锁不得在 stdout 输出任何值")

    def test_resolve_unknown_exit_1(self):
        port = self._serve({("POST", "/api/vault/resolve"):
                            (404, {"detail": "查无此条目: nope"})})
        r = self._run(port, ["resolve", "nope"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("查无此条目", r.stderr)

    def test_set_reads_value_from_stdin(self):
        port = self._serve({("POST", "/api/vault/refs"):
                            (200, {"ok": True, "name": "zotero_password",
                                   "builtin": False})})
        r = self._run(port, ["set", "zotero_password"], stdin="zotero-pwd-123\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(_STUB_CAPTURED[0][2],
                         {"name": "zotero_password", "value": "zotero-pwd-123"})
        # 值走 stdin＋请求体，不进 argv
        self.assertNotIn("zotero-pwd-123", " ".join(["set", "zotero_password"]))
        self.assertNotIn("zotero-pwd-123", r.stdout)

    def test_set_empty_stdin_rejected(self):
        port = self._serve({("POST", "/api/vault/refs"): (200, {"ok": True})})
        r = self._run(port, ["set", "abc"], stdin="  \n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("stdin", r.stderr)

    def test_set_multiline_stdin_rejected(self):
        """M2：vault set 多行 stdin 退出码 1，本地拒绝、不发请求."""
        port = self._serve({("POST", "/api/vault/refs"): (200, {"ok": True})})
        r = self._run(port, ["set", "ml_test"], stdin="line1\nfeishu_app_secret=evil\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("换行", r.stderr)
        self.assertEqual(_STUB_CAPTURED, [], "多行值必须在本地拒绝、不发出请求")

    def test_refs_prints_names(self):
        port = self._serve({("GET", "/api/vault/refs"): (200, {"refs": [
            {"name": "feishu_app_id", "has_value": True, "added_at": "",
             "note": "", "builtin": True},
            {"name": "zotero_password", "has_value": True, "added_at": "",
             "note": "Zotero", "builtin": False}]})})
        r = self._run(port, ["refs"])
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [x for x in r.stdout.splitlines() if x]
        self.assertEqual(lines, ["feishu_app_id [内置]", "zotero_password"])

    def test_usage_errors(self):
        port = self._serve({})
        self.assertEqual(self._run(port, []).returncode, 2)
        self.assertEqual(self._run(port, ["nope"]).returncode, 2)
        self.assertEqual(self._run(port, ["resolve"]).returncode, 2)
        self.assertEqual(self._run(port, ["set"]).returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
