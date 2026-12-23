#!/usr/bin/env python3
"""v0.13 离线单测：sops 状态机（fake sops/age 可执行）、内置 git 提交/恢复（临时目录仓库）、
WebDAV 隐藏项（README 第二十四节 8 小节，机器可独立实测部分）。

跑法（容器内或宿主）：python3 tests/test_v013.py   （标准库 unittest，零新增依赖）
"""

from __future__ import annotations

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
sys.path.insert(0, str(ROOT))

try:  # webdav 依赖 fastapi（容器内有）；宿主上跑不到就跳过该组用例。
    # 先于 BACKEND 入栈导入，避免 backend.auth 的 `import secrets` 吃到我们的同名模块
    from backend import webdav  # noqa: E402
    WEBDAV_OK = True
except Exception:  # noqa: BLE001
    WEBDAV_OK = False

sys.path.insert(0, str(BACKEND))
import git_store  # noqa: E402
import feishu  # noqa: E402

# --------------------------------------------------------------- 真实 /share/config 哨兵
# v0.13.1 红线回归：任何用例不得在真实 /share/config/ 下建文件、改文件。
# 模块级快照（顶层名字集合＋普通文件大小/mtime），tearDownModule 比对，变了即报错。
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

# backend/secrets.py 与标准库 secrets 同名；以独立模块名加载，避开 sys.modules 缓存冲突
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("studio_secrets", str(BACKEND / "secrets.py"))
secrets = importlib.util.module_from_spec(_spec)
sys.modules["studio_secrets"] = secrets
_spec.loader.exec_module(secrets)


class _FakeTools:
    """在临时目录写 fake sops／age 可执行脚本（记录调用、行为可断言）。"""

    def __init__(self, tmp: Path, passphrase: str, secret_key: str, plain: str):
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir(exist_ok=True)
        self.passphrase = passphrase
        self.secret_key = secret_key
        self.plain = plain
        self._write_age()
        self._write_sops()

    def _write_age(self) -> None:
        p = self.bin / "age"
        # fake age：从 stdin 读一行口令（pty 里 stdin 是终端），对上则输出 KEY 文件内容
        script = (
            "#!/bin/sh\n"
            f"read -r PW\n"
            f'if [ "$PW" = "{self.passphrase}" ]; then\n'
            f'  cat "{self.tmp}/age.key"\n'
            "  exit 0\n"
            "fi\n"
            "echo 'age: error: incorrect passphrase' >&2\n"
            "exit 1\n"
        )
        p.write_text(script)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        (self.tmp / "age.key").write_text(self.secret_key + "\n")

    def _write_sops(self) -> None:
        p = self.bin / "sops"
        script = (
            "#!/bin/sh\n"
            'if [ "$1" != "-d" ]; then echo "usage" >&2; exit 2; fi\n'
            f'if [ "$SOPS_AGE_KEY" = "{self.secret_key}" ]; then\n'
            f'  cat "{self.tmp}/feishu.env"\n'
            "  exit 0\n"
            "fi\n"
            "echo 'sops: decryption failed' >&2\n"
            "exit 128\n"
        )
        p.write_text(script)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        (self.tmp / "feishu.env").write_text(
            "FEISHU_APP_ID=cli_fake123\nFEISHU_APP_SECRET=fakesecret-abc\n"
        )


class _RecorderFeishu:
    """替身 feishu 模块：记录 init/start/reset 调用，不碰真连接。"""

    def __init__(self):
        self.calls: list[tuple] = []

    def init(self, app_id: str, app_secret: str) -> None:
        self.calls.append(("init", app_id, app_secret))

    def start(self) -> None:
        self.calls.append(("start",))

    def reset_credentials(self) -> None:
        self.calls.append(("reset",))


class TestSecretsStateMachine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="secrets_test_"))
        self.feishu = _RecorderFeishu()
        self.tools = _FakeTools(
            self.tmp, passphrase="pw-correct",
            secret_key="AGE-SECRET-KEY-1FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE",
            plain="FEISHU_APP_ID=cli_fake123\nFEISHU_APP_SECRET=fakesecret-abc\n",
        )
        secrets.SOPS_BIN = str(self.tools.bin / "sops")
        secrets.AGE_BIN = str(self.tools.bin / "age")
        secrets.SECRETS_DIR = self.tmp
        secrets.CIPHER_PATH = self.tmp / "feishu.env.sops"
        secrets.KEY_PATH = self.tmp / "age.key.age"
        secrets.KEY_VAULT_PATH = self.tmp / "age.key.vault"  # v0.14：新格式路径一并隔离
        secrets.VAULT_SOPS_PATH = self.tmp / "vault.sops"    # v0.15：代码表路径一并隔离
        secrets.PUB_PATH = self.tmp / ".age.pub"
        with secrets._lock:
            secrets._age_key = ""
            secrets._attempts = 0
            secrets._locked_until = 0.0
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)

    def tearDown(self):
        os.environ.pop("FEISHU_APP_ID", None)
        os.environ.pop("FEISHU_APP_SECRET", None)

    def _mk_ciphertext(self):
        # 模拟管理员已入库：密文＋加密私钥落盘（0600）
        (self.tmp / "feishu.env.sops").write_text("FEISHU_APP_ID:ENC[AES256_GCM,...]\n")
        (self.tmp / "age.key.age").write_text("-----AGE FAKE CIPHERTEXT-----\n")
        for f in ("feishu.env.sops", "age.key.age"):
            os.chmod(self.tmp / f, 0o600)

    def test_unconfigured_state(self):
        st = secrets.status()
        self.assertFalse(st["sops_ready"])
        self.assertEqual(secrets.state(), "unconfigured")
        self.assertFalse(st["feishu_loaded"])

    def test_locked_state_before_unlock(self):
        self._mk_ciphertext()
        st = secrets.status()
        self.assertTrue(st["sops_ready"])
        self.assertTrue(st["locked"])
        self.assertEqual(secrets.state(), "locked")

    def test_unlock_wrong_passphrase_then_lockout(self):
        self._mk_ciphertext()
        for i in range(1, 5):
            with self.assertRaises(secrets.SecretsError) as cm:
                secrets.unlock("pw-wrong", self.feishu)
            self.assertEqual(cm.exception.status, "bad_passphrase")
            self.assertEqual(secrets.status()["passphrase_wrong_attempts"], i)
        # 第 5 次 → 锁 60 秒
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.unlock("pw-wrong", self.feishu)
        self.assertEqual(cm.exception.status, "rate_limited")
        st = secrets.status()
        self.assertGreaterEqual(st["lock_remaining_s"], 58)  # 刚锁上（允许 1 秒取整抖动）
        self.assertLessEqual(st["lock_remaining_s"], 60)
        self.assertEqual(st["passphrase_wrong_attempts"], 5)
        self.assertEqual(secrets.state(), "locked")
        self.assertEqual(self.feishu.calls, [])  # 没碰过 feishu

    def test_unlock_success_hot_loads_feishu(self):
        self._mk_ciphertext()
        st = secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(st["state"], "unlocked")
        self.assertTrue(st["feishu_loaded"])
        self.assertEqual(self.feishu.calls, [("init", "cli_fake123", "fakesecret-abc"), ("start",)])
        # README 24.3：凭据写入本进程 os.environ（进程内存）
        self.assertEqual(os.environ.get("FEISHU_APP_ID"), "cli_fake123")
        # 口令计数已清零
        self.assertEqual(secrets.status()["passphrase_wrong_attempts"], 0)
        # 已解锁时再 unlock → already_unlocked
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.unlock("pw-correct", self.feishu)
        self.assertEqual(cm.exception.status, "already_unlocked")

    def test_lock_clears_memory_and_stops_feishu(self):
        self._mk_ciphertext()
        secrets.unlock("pw-correct", self.feishu)
        st = secrets.lock(self.feishu)
        self.assertEqual(st["state"], "locked")  # 密文还在 → 回待解锁
        self.assertFalse(st["feishu_loaded"])
        self.assertEqual(os.environ.get("FEISHU_APP_ID"), None)
        self.assertEqual(os.environ.get("FEISHU_APP_SECRET"), None)
        self.assertEqual(self.feishu.calls[-1], ("reset",))

    def test_unlock_empty_passphrase_rejected(self):
        self._mk_ciphertext()
        with self.assertRaises(secrets.SecretsError) as cm:
            secrets.unlock("", self.feishu)
        self.assertEqual(cm.exception.status, "bad_passphrase")


GITIGNORE_FACTORY = """# v0.13 内置 git 版本库（/share 即仓库，纯本地无远端）
# 保险箱与密钥一律不入库（凭据永不进版本历史；config/ 下任意层级、任意命名都兜住）
config/sops/
config/feishu.json
config/.age.pub
config/age.key.age
*.age
*.sops
# 席位说明与运行时垃圾不入库（UX20-1：正式名 Tao.md；两种旧名为迁移期兼容条目）
**/Tao.md
**/CLAUDE.md
**/claude.md
**/.claude/
.stfolder/
.stignore
__pycache__/
*.pyc
~$*
*.tmp
*.log
"""


class TestGitStore(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="git_test_"))
        git_store.GIT_ROOT = self.tmp
        (self.tmp / ".gitignore").write_text(GITIGNORE_FACTORY, encoding="utf-8")
        self.assertTrue(git_store.ensure_repo(), "ensure_repo 失败")
        self.assertTrue(git_store.ensure_commit_sh())

    def _w(self, rel: str, content: str) -> Path:
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_repo_local_no_remote(self):
        self.assertTrue((self.tmp / ".git").is_dir())
        r = subprocess.run(["git", "remote", "-v"], cwd=self.tmp,
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "")

    def test_commit_and_log(self):
        self._w("download/自检.txt", "你好")
        info = git_store.commit("手动提交 测试1", author=git_store.AUTHOR)
        self.assertIsNotNone(info)
        entries = git_store.log(limit=10)
        self.assertGreaterEqual(len(entries), 1)
        self.assertEqual(entries[0]["message"], "手动提交 测试1")
        # 本提交含 自检.txt（tmp 仓库里另有 commit.sh，属正常出厂文件）
        paths = [f["path"] for f in entries[0]["files"]]
        self.assertIn("download/自检.txt", paths)
        self.assertEqual(entries[0]["files"][0]["action"], "A")
        # 无变更 → None
        self.assertIsNone(git_store.commit("空提交"))

    def test_gitignore_excludes_secrets_and_tao_md(self):
        self._w("config/sops/feishu.env.sops", "FAKE-CIPHER-CONTENT-999")
        self._w("config/feishu.json", '{"bound": "FAKE-BINDING-888"}')
        self._w("config/.age.pub", "FAKE-PUB-777")
        self._w("config/age.key.age", "FAKE-KEYCIPHER-666")
        self._w("config/nested/keep.age", "FAKE-AGE-555")
        self._w("config/nested/vault.sops", "FAKE-SOPS-444")
        self._w("cap1/Tao.md", "# seat doc")
        self._w("cap1/产出.md", "正文")
        self._w("config/说明.txt", "普通文件照常入库")
        git_store.commit("快照")
        st = subprocess.run(["git", "status", "--porcelain"], cwd=self.tmp,
                            capture_output=True, text=True).stdout
        self.assertNotIn("config/sops/", st)
        self.assertNotIn("config/feishu.json", st)
        self.assertNotIn("config/.age.pub", st)
        self.assertNotIn("config/age.key.age", st)
        self.assertNotIn("keep.age", st)
        self.assertNotIn("vault.sops", st)
        self.assertNotIn("Tao.md", st)
        # UX20-1 迁移期兼容：两种旧名同样不入库
        self.assertNotIn("CLAUDE.md", st)
        self.assertNotIn("claude.md", st)
        # git 历史里搜不到密钥内容（.gitignore 规则文本出现属正常，不算泄密）
        hist = subprocess.run(["git", "log", "-p", "--all"], cwd=self.tmp,
                              capture_output=True, text=True).stdout
        for fake in ("FAKE-CIPHER-CONTENT-999", "FAKE-BINDING-888", "FAKE-PUB-777",
                     "FAKE-KEYCIPHER-666", "FAKE-AGE-555", "FAKE-SOPS-444"):
            self.assertNotIn(fake, hist)
        tracked = subprocess.run(["git", "ls-files"], cwd=self.tmp,
                                 capture_output=True, text=True).stdout
        self.assertNotIn("CLAUDE.md", tracked)
        self.assertNotIn("config/sops", tracked)
        self.assertNotIn("config/feishu.json", tracked)
        self.assertNotIn("config/.age.pub", tracked)
        self.assertNotIn("config/age.key.age", tracked)
        self.assertNotIn("keep.age", tracked)
        self.assertNotIn("vault.sops", tracked)
        # config/ 本身不整体忽略：普通文件照常入库
        self.assertIn("config/说明.txt", tracked)

    def test_restore_with_auto_save(self):
        f = self._w("solo1/修复.md", "第一版")
        git_store.commit("基线")
        first = git_store.log(limit=1)[0]["hash"]
        first_short = git_store.commit_info(first)["short"]
        f.write_text("第二版（改坏）", encoding="utf-8")
        git_store.commit("改动")
        # 再造一个「未提交」的脏状态 → 恢复时应触发 auto 提交把它保住
        f.write_text("第三版（未提交）", encoding="utf-8")
        r = git_store.restore(first)
        self.assertEqual(f.read_text(encoding="utf-8"), "第一版")
        self.assertEqual(r["restored_to"], first_short)
        self.assertNotEqual(r["auto_save_commit"], "")
        # HEAD 是 restore 提交；目标提交仍可回溯
        head = git_store.log(limit=1)[0]
        self.assertTrue(head["message"].startswith("restore:"))
        # 恢复前状态有独立提交可回（log 里能找到 auto 提交）
        msgs = [c["message"] for c in git_store.log(limit=10)]
        self.assertIn("改动", msgs)
        self.assertTrue(any(m.startswith("auto: 恢复前保存当前状态") for m in msgs))
        self.assertTrue(any(m.startswith("restore:") for m in msgs))
        # auto 提交里保住了第三版内容
        auto_hash = [c["hash"] for c in git_store.log(limit=10)
                     if c["message"].startswith("auto: 恢复前保存当前状态")][0]
        content = subprocess.run(["git", "show", f"{auto_hash}:solo1/修复.md"],
                                 cwd=self.tmp, capture_output=True, text=True).stdout
        self.assertEqual(content, "第三版（未提交）")

    def test_snapshot_commit_only_when_dirty(self):
        self.assertEqual(git_store.snapshot_if_dirty(), "")
        self._w("cap1/日程.md", "今天没事")
        h = git_store.snapshot_if_dirty()
        self.assertTrue(h)
        msgs = [c["message"] for c in git_store.log(limit=5)]
        self.assertTrue(any(m.startswith("snapshot: ") for m in msgs))
        # 快照不收 llmwiki 之外目录的无关变更？—— llmwiki 由 commit.sh 收，快照只看四工作目录
        self._w("llmwiki/raw/x.md", "条目")
        self.assertEqual(git_store.dirty_count(), 0)

    def test_commit_sh_script_runs(self):
        """v0.15.1：commit.sh 提交前必须过替换闸（后端不可达 → 不提交、非 0 退出）.

        本用例起一个本地打桩后端（只回 /api/vault/redact-changed），跑通完整提交；
        再把后端地址指向不通的端口 → 必须不提交且非 0 退出（强制替换不失效）。
        """
        import http.server
        import threading

        captured: list = []

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: N802 — 静音
                pass

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else None
                captured.append((self.path, body))
                data = json.dumps({"files": [], "total": 0}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        api = f"http://127.0.0.1:{srv.server_address[1]}"
        self.addCleanup(srv.shutdown)

        self._w("resident/便签.md", "wiki 条目")
        sh = git_store.commit_sh_path()
        self.assertEqual(sh.parent.parent.parent, self.tmp)  # 落点随 GIT_ROOT，不碰宿主 /share
        env = {**os.environ, "STUDIO_API_BASE": api}
        p = subprocess.run(["bash", str(sh), "wiki: 收录 1 条 raw"],
                           cwd=self.tmp, capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("密钥替换闸", p.stdout)
        self.assertTrue(captured, "commit.sh 没调替换闸接口")
        self.assertTrue(captured[0][0].endswith("/api/vault/redact-changed"))
        msgs = [c["message"] for c in git_store.log(limit=5)]
        self.assertIn("wiki: 收录 1 条 raw", msgs)
        # 幂等：无变更再跑 → 不产生提交
        p2 = subprocess.run(["bash", str(sh), "空"],
                            cwd=self.tmp, capture_output=True, text=True, env=env)
        self.assertEqual(p2.returncode, 0)
        self.assertIn("无变更", p2.stdout)
        # 后端不可达 → 不提交、非 0 退出、有人话提示
        before = len(git_store.log(limit=20))
        p3 = subprocess.run(["bash", str(sh), "不该提交"],
                            cwd=self.tmp, capture_output=True, text=True,
                            env={**os.environ, "STUDIO_API_BASE":
                                 "http://127.0.0.1:9"})
        self.assertNotEqual(p3.returncode, 0, "后端不可达时必须非 0 退出")
        self.assertIn("不提交", p3.stderr)
        self.assertEqual(len(git_store.log(limit=20)), before, "后端不可达时不该产生提交")

    def test_broken_repo_degrades(self):
        git_store.GIT_ROOT = Path(tempfile.mkdtemp(prefix="git_norepo_"))
        with self.assertRaises(git_store.GitStoreError):
            git_store.log(5)
        self.assertFalse(git_store.repo_available())


@unittest.skipUnless(WEBDAV_OK, "fastapi 不可用（宿主上跳过，容器内照跑）")
class TestWebdavHidden(unittest.TestCase):
    def test_hidden_names_contains_vault(self):
        for name in ("sops", ".age.pub", "age.key.age", "feishu.json",
                     # UX20-1：Tao.md 正式隐藏；两种旧名为迁移期兼容隐藏
                     "Tao.md", "CLAUDE.md", "claude.md"):
            self.assertIn(name, webdav.HIDDEN_NAMES)

    def test_direct_access_404(self):
        for rel in ("config/sops/feishu.env.sops", "config/sops",
                    "config/feishu.json", "config/.age.pub", "config/age.key.age",
                    # v0.13.1：config/ 下任意层级、模式命名的密钥文件也 404
                    "config/a/b/creds.age", "config/x/deep/vault.sops",
                    "config/keys/feishu.key.age"):
            target, code = webdav.resolve_dav_path(rel)
            self.assertEqual(code, 404, f"{rel} 应 404")

    def test_normal_path_still_resolves(self):
        target, code = webdav.resolve_dav_path("download")
        self.assertIsNone(code)
        self.assertEqual(target.name, "download")
        # config/ 下普通文件照常可访问；config/ 之外 .age/.sops 不属保险箱模式（边界锁定）
        target, code = webdav.resolve_dav_path("config/notes.txt")
        self.assertIsNone(code)
        target, code = webdav.resolve_dav_path("download/tool.age")
        self.assertIsNone(code)

    def test_is_hidden(self):
        self.assertTrue(webdav._is_hidden(Path("/share/config/feishu.json")))
        self.assertFalse(webdav._is_hidden(Path("/share/download/说明.txt")))


class TestFeishuConfigDecoupled(unittest.TestCase):
    """v0.13.1 回归：未解锁（init/unlock 未调、enabled()==False）时
    绑定关系与设置照常从盘上读出、照常可写（预配置/解绑不依赖凭据）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="feishu_cfg_test_"))
        self._orig_path = feishu.CONFIG_PATH
        self._orig_audit = feishu.AUDIT_PATH
        with feishu._lock:
            self._orig_cfg = dict(feishu._config)
            self._orig_app_id, self._orig_app_secret = feishu._app_id, feishu._app_secret
            feishu._app_id = ""
            feishu._app_secret = ""
        feishu.CONFIG_PATH = self.tmp / "feishu.json"
        # 审计同样隔离到临时目录：unbind 等测试事件不得写进真实 data/audit.jsonl
        feishu.AUDIT_PATH = self.tmp / "audit.jsonl"
        feishu.CONFIG_PATH.write_text(json.dumps({
            "bound_open_id": "ou_fixture", "bound_name": "主人",
            "bound_at": "2026-12-05T04:44:01+0800",
            "duty_ws": "cap1", "duty_label": "cap1",
            "public_base_url": "", "notify_blocked": True,
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        feishu.CONFIG_PATH = self._orig_path
        feishu.AUDIT_PATH = self._orig_audit
        with feishu._lock:
            feishu._config = self._orig_cfg
            feishu._app_id, feishu._app_secret = self._orig_app_id, self._orig_app_secret

    def test_unbound_unlock_state_reads_binding_and_duty(self):
        feishu.load_config()          # 模块导入/启动时走的就是这一条，不经 init()
        self.assertFalse(feishu.enabled())            # 凭据未解锁
        st = feishu.status_snapshot()
        self.assertTrue(st["bound"])
        self.assertEqual(st["bound_at"], "2026-12-05T04:44:01+0800")
        self.assertEqual(st["duty"], {"ws": "cap1", "label": "cap1"})

    def test_set_config_and_unbind_work_without_credentials(self):
        feishu.load_config()
        self.assertFalse(feishu.enabled())
        cfg = feishu.set_config({"duty_ws": "solo1", "notify_blocked": False})
        self.assertEqual(cfg["duty_ws"], "solo1")
        self.assertFalse(cfg["notify_blocked"])
        feishu.load_config()          # 重读盘 → 改动确已落盘
        self.assertEqual(feishu.config_snapshot()["duty_ws"], "solo1")
        feishu.unbind()
        self.assertFalse(feishu.status_snapshot()["bound"])
        self.assertFalse(feishu.enabled())            # 全程未碰凭据


if __name__ == "__main__":
    unittest.main(verbosity=2)
