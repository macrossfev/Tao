#!/usr/bin/env python3
"""v0.14 离线单测：密钥库（vault）＋ secrets 薄封装＋向导凭据探测（README 第二十六节 5.2/5.3）.

- 全部文件操作在临时目录（绝不碰真实 /share/config，哨兵守护同 test_v013.py）；
- age-keygen／sops 用 fake 可执行脚本（行为可断言、无网络）；
- probe_credentials 用假凭据打真实飞书接口（凭据无效/网络不通都应 ok:false）。

跑法（容器内或宿主）：python3 tests/test_vault.py   （标准库 unittest）
"""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BACKEND))

# backend/secrets.py 与标准库 secrets 同名；独立模块名加载（同 test_v013.py 姿势），
# secrets 载入时经其回退分支带上 vault（studio_vault），本文件统一用 secrets.vt 访问。
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("studio_secrets", str(BACKEND / "secrets.py"))
secrets = importlib.util.module_from_spec(_spec)
sys.modules["studio_secrets"] = secrets
_spec.loader.exec_module(secrets)
vt = secrets.vt

sys.path.insert(0, str(BACKEND))
import feishu  # noqa: E402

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
FAKE_PRIV = "AGE-SECRET-KEY-1FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE"
FAKE_APP_ID = "cli_fake123"
FAKE_APP_SECRET = "fakesecret-abc-0123456789"


def _write_exec(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _fake_keygen(bin_dir: Path) -> None:
    """固定输出同一密钥对的 fake age-keygen（公钥走 stderr，同真实行为）."""
    _write_exec(bin_dir / "age-keygen",
                "#!/bin/sh\n"
                "echo 'Public key: " + FAKE_PUB + "' >&2\n"
                "echo '# public key: " + FAKE_PUB + "'\n"
                "echo '" + FAKE_PRIV + "'\n")


def _fake_sops(bin_dir: Path, state: Path) -> None:
    """fake sops：-e 收明文存 state、落 ENC[FAKE] 密文；-d 校验 SOPS_AGE_KEY 后吐明文."""
    _write_exec(bin_dir / "sops", (
        "#!/usr/bin/env python3\n"
        "import sys, os\n"
        "a = sys.argv[1:]\n"
        "st = os.environ['FAKE_SOPS_STATE']\n"
        "if a and a[0] == '-e':\n"
        "    out = a[a.index('--output') + 1]\n"
        "    src = a[-1]\n"
        "    data = open(src, 'rb').read()\n"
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


def _fake_age(bin_dir: Path, passphrase: str, key_file: Path) -> None:
    """旧格式回落用 fake age：pty stdin 读口令，对上则吐私钥（同 test_v013 姿势）."""
    _write_exec(bin_dir / "age", (
        "#!/bin/sh\n"
        "read -r PW\n"
        "if [ \"$PW\" = \"" + passphrase + "\" ]; then\n"
        "  cat \"" + str(key_file) + "\"\n"
        "  exit 0\n"
        "fi\n"
        "echo 'age: error: incorrect passphrase' >&2\n"
        "exit 1\n"))
    key_file.write_text(FAKE_PRIV + "\n")


class _RecorderFeishu:
    def __init__(self):
        self.calls: list[tuple] = []

    def init(self, app_id, app_secret):
        self.calls.append(("init", app_id, app_secret))

    def start(self):
        self.calls.append(("start",))

    def reset_credentials(self):
        self.calls.append(("reset",))


class TestVaultCore(unittest.TestCase):
    """纯函数层：建库→解锁往返、错口令／空口令／篡改拒绝、参数只认文件."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_core_"))
        self.state = self.tmp / "state"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        _fake_keygen(self.bin)
        _fake_sops(self.bin, self.state)
        self.old_keygen, self.old_sops, self.old_state = (
            vt.AGE_KEYGEN_BIN, vt.SOPS_BIN, os.environ.get("FAKE_SOPS_STATE"))
        vt.AGE_KEYGEN_BIN = str(self.bin / "age-keygen")
        vt.SOPS_BIN = str(self.bin / "sops")
        os.environ["FAKE_SOPS_STATE"] = str(self.state)

    def tearDown(self):
        vt.AGE_KEYGEN_BIN, vt.SOPS_BIN = self.old_keygen, self.old_sops
        if self.old_state is None:
            os.environ.pop("FAKE_SOPS_STATE", None)
        else:
            os.environ["FAKE_SOPS_STATE"] = self.old_state

    def _create(self, pw="pw-correct"):
        pub = vt.create(pw, base_dir=self.tmp)
        return pub

    def test_create_roundtrip_and_files(self):
        pub = self._create()
        self.assertEqual(pub, FAKE_PUB)
        kf, pf = self.tmp / "age.key.vault", self.tmp / ".age.pub"
        self.assertTrue(kf.is_file() and pf.is_file())
        self.assertEqual(oct(stat.S_IMODE(kf.stat().st_mode))[-3:], "600")
        self.assertEqual(oct(stat.S_IMODE(pf.stat().st_mode))[-3:], "600")
        doc = json.loads(kf.read_text())
        self.assertEqual(doc["v"], 1)
        self.assertEqual(doc["kdf"], "scrypt")
        self.assertEqual(doc["n"], 15)
        for f in ("salt", "nonce", "ct"):
            self.assertIn(f, doc)
        # 密文 JSON 里不允许出现私钥与口令明文
        raw = kf.read_text()
        self.assertNotIn(FAKE_PRIV, raw)
        self.assertNotIn("pw-correct", raw)
        text = vt.unlock_key("pw-correct", key_path=kf)
        self.assertIn(FAKE_PRIV, text)

    def test_wrong_and_empty_passphrase_rejected(self):
        self._create()
        kf = self.tmp / "age.key.vault"
        with self.assertRaises(vt.VaultError) as cm:
            vt.unlock_key("pw-wrong", key_path=kf)
        self.assertEqual(cm.exception.status, "bad_passphrase")
        with self.assertRaises(vt.VaultError) as cm:
            vt.unlock_key("", key_path=kf)
        self.assertEqual(cm.exception.status, "bad_passphrase")

    def test_tampered_ct_rejected(self):
        self._create()
        kf = self.tmp / "age.key.vault"
        doc = json.loads(kf.read_text())
        raw = bytearray(base64.b64decode(doc["ct"]))
        raw[0] ^= 0xFF
        doc["ct"] = base64.b64encode(bytes(raw)).decode()
        kf.write_text(json.dumps(doc))
        with self.assertRaises(vt.VaultError) as cm:
            vt.unlock_key("pw-correct", key_path=kf)
        self.assertEqual(cm.exception.status, "bad_passphrase")

    def test_tampered_salt_and_params_rejected(self):
        self._create()
        kf = self.tmp / "age.key.vault"
        doc = json.loads(kf.read_text())
        # salt 改一字节 → 派生不同 → InvalidTag
        salt = bytearray(base64.b64decode(doc["salt"]))
        salt[0] ^= 0x01
        doc["salt"] = base64.b64encode(bytes(salt)).decode()
        kf.write_text(json.dumps(doc))
        with self.assertRaises(vt.VaultError) as cm:
            vt.unlock_key("pw-correct", key_path=kf)
        self.assertEqual(cm.exception.status, "bad_passphrase")
        # n 指数改成界内别的值 → 参数只认文件记录值，派生不同 → 拒绝
        doc2 = json.loads(kf.read_text())
        doc2["n"] = 14
        kf.write_text(json.dumps(doc2))
        with self.assertRaises(vt.VaultError) as cm:
            vt.unlock_key("pw-correct", key_path=kf)
        self.assertEqual(cm.exception.status, "bad_passphrase")
        # n 指数出界 → 参数不合法
        doc2["n"] = 99
        kf.write_text(json.dumps(doc2))
        with self.assertRaises(vt.VaultError) as cm:
            vt.unlock_key("pw-correct", key_path=kf)
        self.assertEqual(cm.exception.status, "crypto")

    def test_status_and_key_format(self):
        # v0.16（第 24 班）：三态断言一律走临时路径——真实库自 v0.15 起有主人凭据，
        # 开发容器重建后回到 locked 属正常态（工单红线不碰），断言不得依赖真实库。
        self.assertEqual(vt.status(key_vault_path=self.tmp / "none.vault",
                                   age_key_path=self.tmp / "none.age",
                                   pub_path=self.tmp / "none.pub",
                                   cipher_path=self.tmp / "none.sops")["state"],
                         "unconfigured")
        self._create()
        st = vt.status(key_vault_path=self.tmp / "age.key.vault",
                       age_key_path=self.tmp / "age.key.age",
                       pub_path=self.tmp / ".age.pub",
                       cipher_path=self.tmp / "feishu.env.sops")
        self.assertEqual(st["state"], "locked")
        self.assertEqual(st["format"], "vault")
        self.assertTrue(st["has_key_vault"] and st["has_pub"])
        self.assertEqual(vt.status(unlocked=True,
                                   key_vault_path=self.tmp / "age.key.vault")["state"],
                         "unlocked")
        self.assertEqual(vt.key_format(key_vault_path=self.tmp / "age.key.vault",
                                       age_key_path=self.tmp / "age.key.age"), "vault")

    def test_seal_open_roundtrip_with_fake_sops(self):
        self._create()
        env_text = f"FEISHU_APP_ID={FAKE_APP_ID}\nFEISHU_APP_SECRET={FAKE_APP_SECRET}\n"
        cipher = self.tmp / "feishu.env.sops"
        vt.seal_secret(FAKE_PUB, env_text, out_path=cipher, sops_bin=vt.SOPS_BIN)
        self.assertTrue(cipher.is_file())
        self.assertEqual(oct(stat.S_IMODE(cipher.stat().st_mode))[-3:], "600")
        self.assertNotIn(FAKE_APP_SECRET, cipher.read_text())  # 密文零明文
        blob = vt.open_secret(FAKE_PRIV, cipher, sops_bin=vt.SOPS_BIN)
        creds = vt.parse_env(blob)
        self.assertEqual(creds["FEISHU_APP_ID"], FAKE_APP_ID)
        self.assertEqual(creds["FEISHU_APP_SECRET"], FAKE_APP_SECRET)
        self.assertEqual((self.state / "pub").read_text(), FAKE_PUB)
        # 错 key 解密 → crypto
        with self.assertRaises(vt.VaultError) as cm:
            vt.open_secret("AGE-SECRET-KEY-1WRONG", cipher, sops_bin=vt.SOPS_BIN)
        self.assertEqual(cm.exception.status, "crypto")


class TestSecretsWrapper(unittest.TestCase):
    """薄封装层：setup→unlock→lock→reset 全程（fake sops／age-keygen，临时目录）."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_wrap_"))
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
            "VAULT_SOPS_PATH": self.tmp / "vault.sops",  # v0.15：代码表路径一并隔离
            "KEY_PATH": self.tmp / "age.key.age",
            "KEY_VAULT_PATH": self.tmp / "age.key.vault",
            "PUB_PATH": self.tmp / ".age.pub",
        }
        self._saved = {k: getattr(secrets, k) for k in self.patches}
        for k, v in self.patches.items():
            setattr(secrets, k, v)
        vt.AGE_KEYGEN_BIN = str(self.bin / "age-keygen")
        os.environ["FAKE_SOPS_STATE"] = str(self.state)
        with secrets._lock:
            secrets._age_key = ""
            secrets._attempts = 0
            secrets._locked_until = 0.0
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)
        os.environ["STUDIO_LLM_LAUNCHER_FILE"] = str(self.tmp / "llm-launcher.json")

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(secrets, k, v)
        os.environ.pop("FAKE_SOPS_STATE", None)
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)
        os.environ.pop("STUDIO_LLM_LAUNCHER_FILE", None)

    def test_setup_unlock_reset_roundtrip(self):
        # 未配置
        self.assertEqual(secrets.state(), "unconfigured")
        self.assertIsNone(secrets.key_format())
        # setup（假凭据）→ unlocked，飞书收到 init＋start；v0.15 起直写代码表 vault.sops
        st = secrets.setup(FAKE_APP_ID, FAKE_APP_SECRET, "pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertEqual(st["format"], "vault")
        self.assertFalse((self.tmp / "feishu.env.sops").is_file(), "setup 不再写旧密文")
        for f in ("vault.sops", "age.key.vault", ".age.pub"):
            self.assertTrue((self.tmp / f).is_file(), f)
            self.assertEqual(oct(stat.S_IMODE((self.tmp / f).stat().st_mode))[-3:], "600")
        self.assertEqual(("init", FAKE_APP_ID, FAKE_APP_SECRET) in self.feishu.calls, True)
        self.assertIn(("start",), self.feishu.calls)
        self.assertEqual(os.environ.get("FEISHU_APP_ID"), FAKE_APP_ID)
        # 再 setup → already_configured
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.setup("cli_x", "y", "pw-other", self.feishu)
        self.assertEqual(cm.exception.status, "already_configured")
        # lock → locked；再 unlock（vault 路径）→ unlocked
        st = secrets.lock(self.feishu)
        self.assertEqual(st["state"], "locked")
        st = secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        # 再 lock 后错口令 unlock → bad_passphrase
        secrets.lock(self.feishu)
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.unlock("pw-wrong", self.feishu)
        self.assertEqual(cm.exception.status, "bad_passphrase")
        # reset 错口令 → 拒绝且文件还在
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.reset("pw-wrong", self.feishu)
        self.assertEqual(cm.exception.status, "bad_passphrase")
        self.assertTrue((self.tmp / "age.key.vault").is_file())
        # reset 对口令 → 全部（pub/vault/代码表）消失、unconfigured、飞书收到 reset
        st = secrets.reset("pw-correct", self.feishu)
        self.assertEqual(st["state"], "unconfigured")
        self.assertIsNone(st["format"])
        for f in ("vault.sops", "age.key.vault", ".age.pub"):
            self.assertFalse((self.tmp / f).is_file(), f)
        self.assertIn(("reset",), self.feishu.calls)
        self.assertEqual(os.environ.get("FEISHU_APP_ID"), None)
        # reset 后再 setup 可重来
        st = secrets.setup(FAKE_APP_ID, FAKE_APP_SECRET, "pw-again-x", self.feishu)
        self.assertEqual(st["state"], "unlocked")

    def test_setup_rejects_weak_passphrase(self):
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.setup(FAKE_APP_ID, FAKE_APP_SECRET, "abc", self.feishu)
        self.assertEqual(cm.exception.status, "bad_passphrase")
        self.assertFalse((self.tmp / "age.key.vault").is_file())

    def test_setup_one_empty_creds_rejected(self):
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.setup("", "secret-x-123", "pw-correct", self.feishu)
        self.assertEqual(cm.exception.status, "bad_params")
        self.assertFalse((self.tmp / "age.key.vault").is_file())

    # ---- v0.23：保险箱没配置时启动器三条落临时文件（STUDIO_LLM_LAUNCHER_FILE）----

    def _launcher_file_path(self) -> Path:
        return self.tmp / "llm-launcher.json"

    def _store_launcher_three(self) -> None:
        secrets.ref_set("llm_base_url", "https://launcher.example/v1")
        secrets.ref_set("llm_api_key", "test-key-1234567890")
        secrets.ref_set("llm_model", "auto")

    def test_launcher_file_store_without_vault(self):
        self.assertEqual(secrets.state(), "unconfigured")
        self._store_launcher_three()
        lf = self._launcher_file_path()
        self.assertTrue(lf.is_file())
        self.assertEqual(oct(stat.S_IMODE(lf.stat().st_mode))[-3:], "600")
        self.assertEqual(secrets.resolve("llm_base_url"), "https://launcher.example/v1")
        self.assertEqual(secrets.resolve("llm_api_key"), "test-key-1234567890")
        self.assertEqual(secrets.resolve("llm_model"), "auto")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.ref_set("some_other_name", "x")
        self.assertEqual(cm.exception.status, "unconfigured")
        lf.unlink()
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("llm_api_key")
        self.assertEqual(cm.exception.status, "unconfigured")

    def test_setup_without_feishu_moves_launcher_file_into_vault(self):
        self._store_launcher_three()
        st = secrets.setup("", "", "pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertTrue(st["launcher_imported"])
        self.assertIn(("init", "", ""), self.feishu.calls)
        self.assertIn(("start",), self.feishu.calls)
        self.assertEqual(secrets.resolve("llm_api_key"), "test-key-1234567890")
        self.assertFalse(self._launcher_file_path().is_file())
        self.assertIsNone(os.environ.get("FEISHU_APP_ID"))

    def test_setup_without_feishu_and_without_launcher_file(self):
        st = secrets.setup("", "", "pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertFalse(st["launcher_imported"])
        self.assertTrue((self.tmp / "vault.sops").is_file())
        self.assertEqual(secrets.refs_list(), [])

    def test_setup_with_feishu_also_imports_launcher_file(self):
        self._store_launcher_three()
        st = secrets.setup(FAKE_APP_ID, FAKE_APP_SECRET, "pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertIn(("init", FAKE_APP_ID, FAKE_APP_SECRET), self.feishu.calls)
        self.assertEqual(secrets.resolve("llm_base_url"), "https://launcher.example/v1")
        self.assertFalse(self._launcher_file_path().is_file())

    def test_locked_vault_ignores_launcher_file(self):
        secrets.setup(FAKE_APP_ID, FAKE_APP_SECRET, "pw-correct", self.feishu)
        secrets.lock(self.feishu)
        self._launcher_file_path().write_text(json.dumps({"llm_api_key": "x"}))
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.resolve("llm_api_key")
        self.assertEqual(cm.exception.status, "locked")

    def test_ref_delete_launcher_entry_without_vault(self):
        self._store_launcher_three()
        r = secrets.ref_delete("llm_api_key")
        self.assertEqual(r, {"ok": True, "name": "llm_api_key"})
        self.assertNotIn("llm_api_key", json.loads(self._launcher_file_path().read_text()))
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.ref_delete("llm_api_key")
        self.assertEqual(cm.exception.status, "not_found")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.ref_delete("some_other_name")
        self.assertEqual(cm.exception.status, "unconfigured")

    def test_legacy_age_key_fallback(self):
        # 旧格式：无 vault 文件、有 age.key.age（fake age pty）→ unlock 走回落、format=age
        _fake_age(self.bin, "pw-legacy", self.tmp / "age.key.age")
        (self.tmp / "feishu.env.sops").write_text("ENC[FAKE-CIPHERTEXT]\n")
        os.chmod(self.tmp / "feishu.env.sops", 0o600)
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "plain").write_text(
            f"FEISHU_APP_ID={FAKE_APP_ID}\nFEISHU_APP_SECRET={FAKE_APP_SECRET}\n")
        self.assertEqual(secrets.key_format(), "age")
        self.assertEqual(secrets.state(), "locked")
        st = secrets.unlock("pw-legacy", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertEqual(st["format"], "age")
        self.assertIn(("start",), self.feishu.calls)
        # 旧格式也能 reset（口令经 fake age 验证）
        st = secrets.reset("pw-legacy", self.feishu)
        self.assertEqual(st["state"], "unconfigured")

    def test_rate_limit_shared_by_unlock_and_reset(self):
        secrets.setup(FAKE_APP_ID, FAKE_APP_SECRET, "pw-correct", self.feishu)
        secrets.lock(self.feishu)
        with secrets._lock:
            secrets._locked_until = 0.0
            secrets._attempts = 0
        for i in range(1, 5):
            with self.assertRaises(secrets.SecretsError) as cm:
                secrets.unlock("pw-wrong", self.feishu)
            self.assertEqual(cm.exception.status, "bad_passphrase")
            self.assertEqual(secrets.status()["passphrase_wrong_attempts"], i)
        # 第 5 次 → 锁 60 秒
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.unlock("pw-wrong", self.feishu)
        self.assertEqual(cm.exception.status, "rate_limited")
        # 锁定窗口内 unlock／reset 一律 429
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(cm.exception.status, "rate_limited")
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.reset("pw-correct", self.feishu)
        self.assertEqual(cm.exception.status, "rate_limited")
        self.assertTrue((self.tmp / "age.key.vault").is_file())  # 锁定保护，文件未动


class TestProbeCredentials(unittest.TestCase):
    """向导「先测一下」：假凭据必须 ok:false（网络不通同样 ok:false，不误报通过）."""

    def test_fake_creds_rejected(self):
        r = feishu.probe_credentials("cli_definitely_not_real", "definitely-wrong-secret")
        self.assertFalse(r["ok"])
        self.assertIsInstance(r["code"], int)
        self.assertIsInstance(r["msg"], str)

    def test_empty_creds_rejected(self):
        r = feishu.probe_credentials("", "")
        self.assertFalse(r["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
