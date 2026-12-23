#!/usr/bin/env python3
"""v0.15.1 单测：密钥替换引擎（README 第二十七节 7 小节第 2 条）＋端到端（第 3 条）.

纪律（同 test_vault_refs.py）：
- 全部文件操作在临时目录（临时 wiki＋临时 git 仓库＋假密钥），绝不碰真实
  /share/llmwiki、真实保险箱、真实审计（哨兵守护）；
- REST 级直接调 FastAPI 路由函数（无 HTTP、audit 打桩、零真实审计写）；
- git 仓库用临时目录，`GIT_ROOT` 指向临时目录后跑产品路径的 commit 逻辑。

跑法（容器内或宿主）：python3 tests/test_vault_redact.py   （标准库 unittest）
"""

from __future__ import annotations

import http.server
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
# 只加仓库根（backend.main 包姿势）；不加 BACKEND 本身——否则 backend/auth.py 的
# `import secrets` 会命中 backend/secrets.py 遮蔽标准库
sys.path.insert(0, str(ROOT))
# 宿主上没有 /app（容器里 APP_DIR=/app）；指到仓库根，静态目录与数据目录都在
os.environ.setdefault("APP_DIR", str(ROOT))

# 引擎是纯函数模块：独立模块名加载（不碰包导入，避免拉起整个 web 应用）
_spec = importlib.util.spec_from_file_location("studio_vault_redact",
                                                str(BACKEND / "vault_redact.py"))
vr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vr)

# ---------------------------------------------------------------- 真实 /share 哨兵
# 本项目的 share 区（容器里就是 /share，宿主上是仓库内的 share/）——测试全程不许碰。
# 注意：宿主的 /share/llmwiki 是全队共用的活 wiki（别的 agent 一直在写），不是本
# 项目的沙箱数据，不纳入哨兵（否则会被他人写入误判为红线破口）。
_REAL_SHARE = ROOT / "share"
_REAL_WIKI = _REAL_SHARE / "llmwiki"


def _share_snapshot() -> "dict[str, str] | None":
    if not _REAL_WIKI.is_dir():
        return None
    snap: dict[str, str] = {}
    for p in sorted(_REAL_WIKI.rglob("*")):
        try:
            rel = str(p.relative_to(_REAL_WIKI))
        except ValueError:
            continue
        try:
            st = p.stat()
            snap[rel] = f"file:{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            snap[rel] = "unreadable"
    return snap


_SHARE_SNAPSHOT: "dict[str, str] | None" = None


def setUpModule() -> None:
    global _SHARE_SNAPSHOT
    _SHARE_SNAPSHOT = _share_snapshot()


def tearDownModule() -> None:
    if _SHARE_SNAPSHOT is None:
        return
    after = _share_snapshot()
    if after != _SHARE_SNAPSHOT:
        changed = sorted(set(after.items()) ^ set((_SHARE_SNAPSHOT or {}).items()))
        raise AssertionError(f"测试运行改变了真实 { _REAL_WIKI }/（红线）：{changed[:6]}")


FAKE_SECRET = "fake-secret-value-9f3a2b7c"        # ≥8 位，会被精确替换
FAKE_SECRET2 = "second-fake-secret-4d8e1a6f"
NO_FP_SAMPLES = [
    "tokenize",
    "passwordless",
    "pwd: /root/share",
    "password = getpass()",
    'token = os.environ["X"]',
    "STUDIO_ADMIN_PASSWORD=$(python3 …)",
    "secret: 请找 ZT 要",
    "这是一个 token：说明文字",
]

# ---------------------------------------------------------------- 第 22 班补做
# 队长验收打回 E1～E5 的样例集（2026-12-05 14:29，README 27.2 已按本次收紧更新）
# E1 误改：前缀类规则缺左边界——普通词里碰巧含 `sk-` 的被换掉
E1_SHOULD_NOT = [
    "desk-AAAAAAAAAAAAAAAAAAAA",
    "task-20261205133742abcdefghij",
    "risk-assessment20261205abcdefgh",
    "mask-1234567890123456789012",
    "ask-1234567890123456789012345",
]
# E2 误改：键名提示的值判据太宽——带数字的代码样例被改坏
E2_SHOULD_NOT = [
    "secret = secrets.token_hex(16)",
    "password = sha256(pw)",
    "token = base64.b64encode(x)",
    "STUDIO_ADMIN_PASSWORD=$(python3 -c 'secrets')",
    "DATABASE_PASSWORD=${DB_PASS}",
    "TOKEN_FILE=/etc/vault/token2026",
    "MY_TOKEN=",
]
# E3 漏改：带连字符的 sk- 密钥（sk-ant-…／sk-proj-…）
E3_SHOULD = [
    "sk-ant-api03-AbCdEf0123456789XYZ",
    "sk-proj-proj-1234567890abcdefghij",
]
# E4 漏改：环境变量式赋值（末段为敏感词、名字=值、等号两侧无空白）
E4_SHOULD = [
    "FEISHU_APP_SECRET=abcd1234efgh5678ijkl",
    "OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz0123456789",
    "ANTHROPIC_AUTH_TOKEN=sk-ant-api03-AbCdEf0123456789XYZ",
]

# ---------------------------------------------------------------- 第 23 班补做
# README 6.7 ①三类残余漏改面＋③引号形态（2026-12-05 第 23 班落地）：
# ① 冒号写法键名清单补 api_key|access_key|secret_key|private_key|app_key；
# ② 赋值式等号两侧允许空白、名字以敏感词结尾即可（不要求下划线分隔）、敏感词加 KEY；
# ③ 键名后允许一个收尾引号、值允许被成对引号包住（只换引号里面的值、引号保留）。
# K1 补做（2026-12-05 15:15 队长打回）：②的敏感词表收窄——去掉裸 KEY，只认
# SECRET|TOKEN|PASSWORD|PASSWD|PWD|API_KEY|ACCESS_KEY|SECRET_KEY|PRIVATE_KEY|
# APP_KEY|LICENSE_KEY；hotkey／sort_key／primary_key／monkey 这类普通赋值不是密钥。
V0152_SHOULD = [
    "api_key: Abc12345xyz",                      # ① 冒号清单补词
    "secret_key: Abc12345xyz",                   # ① 冒号清单补词
    "MY_SECRET = abcd1234efgh5678ijkl",          # ② 等号两侧空白
    "appSecret=abcd1234efgh5678ijkl",            # ② 无下划线分隔
    "XSECRET=abcd1234efgh5678ijkl",              # ② 无下划线分隔（README 6.7 原样）
    '"app_secret": "abcd1234efgh5678ijkl"',      # ③ JSON 引号形态
    '"token": "Abc12345xyz"',                    # ③ 键名收尾引号＋值成对引号
    "app_secret = 'Abc12345xyz'",                # ③ YAML 单引号形态
    "license_key=abcd1234efgh5678ijkl",          # ② K1：LICENSE_KEY 结尾（该换）
]
V0152_SHOULD_NOT = [
    "MYSECRETS=Abc12345xyz",          # 名字不是以敏感词结尾（多一个 S）
    "TOKEN_FILE=/etc/vault/token2026",           # 末段不是敏感词（22 班表回归）
    'password"s value is Abc12345xyz',           # 收尾引号后不是 :／=，不是键名写法
    "hotkey=ctrl_shift_2026",                    # K1：裸 KEY 已去词表（普通赋值）
    "sort_key=created_2026",                     # K1：同上
    "primary_key=id_2026",                       # K1：同上
    "monkey=banana1234",                         # K1：不以任何敏感词结尾
]

# ---------------------------------------------------------------- bin/vault 打桩后端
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


class TestRedactEngine(unittest.TestCase):
    """27.7-2：替换正确性（引擎纯函数，不碰磁盘）."""

    def test_registered_value_replaced_in_long_text(self):
        text = ("前面无关内容 " * 40
                + "密钥是 " + FAKE_SECRET + " 后面继续无关 " * 40
                + "再提一次 " + FAKE_SECRET + " 结束")
        out, hits = vr.redact(text, {"feishu_app_secret": FAKE_SECRET})
        self.assertNotIn(FAKE_SECRET, out)
        self.assertEqual(out.count("{{vault:feishu_app_secret}}"), 2)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["kind"], "registered")
        self.assertEqual(hits[0]["name"], "feishu_app_secret")
        self.assertGreaterEqual(hits[0]["start"], 0)
        self.assertGreaterEqual(hits[0]["line"], 1)

    def test_registered_longest_wins_on_overlap(self):
        """多段重叠时取最长的值."""
        short = "abcd1234"
        long = "abcd12345678"
        out, hits = vr.redact(f"值是 {long} 尾", {"s": short, "l": long})
        self.assertNotIn(long, out)
        self.assertIn("{{vault:l}}", out)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["name"], "l")

    def test_short_value_not_exactly_replaced(self):
        """短值（不足 8 位）不参与精确替换——否则正文里相同的词也会被换掉."""
        out, hits = vr.redact("the value is abc here", {"tiny": "abc"})
        self.assertEqual(out, "the value is abc here")
        self.assertEqual(hits, [])

    def test_patterns_each_detected(self):
        """九类高精度特征各一例被识别（README 2 小节）."""
        cases = [
            ("age_secret_key", "AGE-SECRET-KEY-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123"),
            ("openai_key", "sk-abcdefghijklmnopqrstuvwxyz0123456789"),
            ("github_token", "ghp_" + "a" * 36),
            ("slack_token", "xoxb-" + "1" * 30),
            ("private_key_block",
             "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\n-----END RSA PRIVATE KEY-----"),
            ("bearer_token", "Authorization: Bearer " + "t" * 32),
            ("url_password", "https://x.example/login?password=Sup3rSecretValue"),
            ("aws_key_id", "AKIAIOSFODNN7EXAMPLE"),
            ("aliyun_key_id", "LTAI5t" + "a" * 12),
            ("tencent_key_id", "AKID" + "b" * 16),
        ]
        for rule, sample in cases:
            with self.subTest(rule=rule):
                out, hits = vr.redact(sample)
                self.assertEqual(len(hits), 1, f"{rule} 未命中")
                self.assertEqual(hits[0]["kind"], "pattern")
                self.assertEqual(hits[0]["rule"], rule)
                self.assertIn("{{vault:auto_", out, f"{rule} 未换成代码")
                # 命中的那段真值不得留在结果里
                s, e = hits[0]["start"], hits[0]["start"] + len(sample)
                self.assertNotIn(sample[s:e].strip(), out)

    def test_private_key_block_replaced_whole(self):
        blk = ("-----BEGIN OPENSSH PRIVATE KEY-----\n"
               "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAABlwAAAAdzc2gt\n"
               "-----END OPENSSH PRIVATE KEY-----")
        out, hits = vr.redact(f"前置\n{blk}\n后置")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["rule"], "private_key_block")
        self.assertNotIn("BEGIN OPENSSH", out)
        self.assertNotIn("b3BlbnNzaC1rZXktdjEA", out)
        self.assertIn("前置", out)
        self.assertIn("后置", out)

    def test_keyname_guarded_version(self):
        """键名提示（保守版）：独立成词的键名＋:／=＋像凭据的值才换."""
        for src in ("password: Abc12345xyz", "app_secret=Abc12345xyz",
                    "TOKEN: Abc12345xyz", "pwd = Abc12345xyz"):
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(len(hits), 1, f"{src} 未命中")
                self.assertEqual(hits[0]["kind"], "keyname")
                self.assertIn("{{vault:auto_", out)
                self.assertNotIn("Abc12345xyz", out)

    def test_keyname_value_must_look_like_secret(self):
        """值不像凭据（无数字/非 ASCII 开头）就不换."""
        for src in ("password: abcdefghij", "secret: 密码密码密码密码",
                    "token: --------"):
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(hits, [], f"{src} 误伤")
                self.assertEqual(out, src)

    def test_no_false_positive_samples_untouched(self):
        """必测的不误伤样例：逐字不动."""
        for src in NO_FP_SAMPLES:
            with self.subTest(src=src):
                out, hits = vr.redact(src, {"k": "somevalue12345"})
                self.assertEqual(out, src, f"{src} 被误改")
                self.assertEqual(hits, [])

    def test_code_not_replaced_again_and_idempotent(self):
        """幂等：{{vault:…}} 本身不再被替换；第二遍结果与第一遍相同."""
        text = (f"密钥 {FAKE_SECRET} 和 sk-abcdefghijklmnopqrstuvwxyz0123456789 "
                f"还有 password: Abc12345xyz")
        out1, hits1 = vr.redact(text, {"s": FAKE_SECRET})
        self.assertTrue(hits1)
        out2, hits2 = vr.redact(out1, {"s": FAKE_SECRET})
        self.assertEqual(out2, out1, "第二遍结果变了")
        self.assertEqual(hits2, [], "第二遍不该再命中")

    def test_locked_state_only_pattern_and_keyname(self):
        """未解锁态（values=None）只跑特征与键名规则，不做已登记真值替换."""
        text = f"密钥 {FAKE_SECRET} 和 sk-abcdefghijklmnopqrstuvwxyz0123456789"
        out, hits = vr.redact(text, None)
        self.assertIn(FAKE_SECRET, out, "未解锁不该替换已登记真值")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["kind"], "pattern")

    def test_hit_carries_no_plaintext(self):
        """命中清单不记真值原文（审计与回执都不泄露）."""
        _, hits = vr.redact(f"密钥 {FAKE_SECRET}", {"s": FAKE_SECRET})
        blob = json.dumps(hits, ensure_ascii=False)
        self.assertNotIn(FAKE_SECRET, blob)


class TestRedactEngineFixes(unittest.TestCase):
    """第 22 班补做：队长验收打回的 E1～E5（README 27.2 收紧后的规则）."""

    # ---- E1 误改：前缀类规则加左边界
    def test_e1_prefix_rules_have_left_boundary(self):
        """含 `sk-` 的普通词逐字不动（队长打引擎的那组样例）."""
        for src in E1_SHOULD_NOT:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(hits, [], f"{src} 被误改")
                self.assertEqual(out, src, f"{src} 被误改")

    def test_e1_real_prefix_keys_still_replaced(self):
        """加了左边界不等于不认：真正的密钥仍要换."""
        for src in ("sk-abcdefghijklmnopqrstuvwxyz0123456789",
                    "ghp_" + "a" * 36,
                    "xoxb-" + "1" * 30,
                    "AGE-SECRET-KEY-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123",
                    "AKIAIOSFODNN7EXAMPLE",
                    "LTAI5t" + "a" * 12,
                    "AKID" + "b" * 16):
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(len(hits), 1, f"{src} 未命中")
                self.assertEqual(hits[0]["kind"], "pattern")
                self.assertIn("{{vault:auto_", out)

    # ---- E2 误改：键名提示的值判据收紧
    def test_e2_code_samples_not_broken(self):
        """带数字的代码样例逐字不动（队长打引擎的那组样例）."""
        for src in E2_SHOULD_NOT:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(hits, [], f"{src} 被误改")
                self.assertEqual(out, src, f"{src} 被误改")

    def test_e2_value_must_match_tight_criteria(self):
        """值判据：8～128 位、只含允许字符、字母或数字开头、至少 1 个数字."""
        # 太短／无数字／非 ASCII／含括号
        for src in ("password: Abc1234",       # 7 位
                    "password: abcdefghij",     # 无数字
                    "password: 密码密码密码密码",
                    "password: Abc12345(x)",
                    "password: Abc12345xyz!"):   # ! 在允许集里，但右边没有代码续接
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                if src.endswith("!"):
                    # 允许字符里的 `!` 属于值，仍应被换（值本身像凭据）
                    self.assertEqual(len(hits), 1, f"{src} 未命中")
                    self.assertNotIn("Abc12345xyz", out)
                else:
                    self.assertEqual(hits, [], f"{src} 误伤")
                    self.assertEqual(out, src)

    def test_e2_keyname_still_works(self):
        """收紧后，真正的「键名=像凭据的值」仍要换（写法①）."""
        for src in ("password: Abc12345xyz", "app_secret=Abc12345xyz",
                    "TOKEN: Abc12345xyz", "pwd = Abc12345xyz"):
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(len(hits), 1, f"{src} 未命中")
                self.assertEqual(hits[0]["kind"], "keyname")
                self.assertEqual(hits[0]["rule"], "keyname_hint")
                self.assertNotIn("Abc12345xyz", out)

    # ---- E3 漏改：sk- 尾部允许连字符与下划线
    def test_e3_sk_tail_allows_hyphen(self):
        """sk-ant-…／sk-proj-… 要被识别（队长打引擎的那组样例）."""
        for src in E3_SHOULD:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(len(hits), 1, f"{src} 未命中")
                self.assertEqual(hits[0]["kind"], "pattern")
                self.assertEqual(hits[0]["rule"], "openai_key")
                self.assertNotIn(src, out)
                self.assertIn("{{vault:auto_", out)

    # ---- E4 漏改：环境变量式赋值
    def test_e4_env_assignment_replaced(self):
        """写法②：名字=值（等号两侧无空白、末段敏感）要被识别."""
        src = "FEISHU_APP_SECRET=abcd1234efgh5678ijkl"
        out, hits = vr.redact(src)
        self.assertEqual(len(hits), 1, "环境变量式赋值未命中")
        self.assertEqual(hits[0]["kind"], "keyname")
        self.assertEqual(hits[0]["rule"], "env_assignment")
        self.assertIn("环境变量式赋值", hits[0]["note"])
        self.assertNotIn("abcd1234efgh5678ijkl", out)
        self.assertIn("FEISHU_APP_SECRET=", out)
        self.assertIn("{{vault:auto_", out)

    def test_e4_env_assignment_with_sk_value(self):
        """变量名＋sk- 值：特征规则优先（README 2 小节规则顺序），
        sk- 值被换成代码，变量名留在原处."""
        for src in ("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwxyz0123456789",
                    "ANTHROPIC_AUTH_TOKEN=sk-ant-api03-AbCdEf0123456789XYZ"):
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(len(hits), 1, f"{src} 未命中")
                self.assertEqual(hits[0]["kind"], "pattern")
                self.assertEqual(hits[0]["rule"], "openai_key")
                self.assertNotIn("sk-", out)
                self.assertIn(src.split("=")[0] + "=", out)
                self.assertIn("{{vault:auto_", out)

    def test_e4_env_name_needs_underscore_and_sensitive_tail(self):
        """写法②的边界：名字必须以敏感词结尾（第 23 班起不要求下划线分隔）."""
        for src in ("TOKEN_FILE=/etc/vault/token2026",
                    "MY_TOKEN=",
                    "DATABASE_PASSWORD=${DB_PASS}",
                    "FEISHU_APP_SECRET=short",
                    "STUDIO_ADMIN_PASSWORD=$(python3 -c 'secrets')"):
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(hits, [], f"{src} 误伤")
                self.assertEqual(out, src, f"{src} 误伤")

    # ---- E5 边界：只有 BEGIN 没有 END 的私钥块
    def test_e5_private_key_block_without_end(self):
        """只有 BEGIN 没有 END：正文整块换到空行为止，空行本身留着."""
        src = ("-----BEGIN RSA PRIVATE KEY-----\n"
               "MIIEabcDEF0123456789\n"
               "\n"
               "后面一行")
        out, hits = vr.redact(src)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["rule"], "private_key_block")
        self.assertNotIn("BEGIN RSA PRIVATE KEY", out)
        self.assertNotIn("MIIEabcDEF0123456789", out)
        self.assertIn("{{vault:auto_", out)
        self.assertTrue(out.endswith("\n\n后面一行"), repr(out))

    def test_e5_private_key_block_with_end_still_whole(self):
        """有 END 的正常块：整块换（回归）."""
        src = ("-----BEGIN RSA PRIVATE KEY-----\n"
               "MIIEabcDEF0123456789\n"
               "-----END RSA PRIVATE KEY-----\n"
               "后面一行")
        out, hits = vr.redact(src)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["rule"], "private_key_block")
        self.assertNotIn("BEGIN RSA PRIVATE KEY", out)
        self.assertNotIn("MIIEabcDEF0123456789", out)
        self.assertNotIn("END RSA PRIVATE KEY", out)
        self.assertIn("后面一行", out)

    def test_e5_private_key_block_to_text_end(self):
        """既没有 END 也没有空行：换到文本末尾."""
        src = "-----BEGIN RSA PRIVATE KEY-----\nMIIEabcDEF0123456789"
        out, hits = vr.redact(src)
        self.assertEqual(len(hits), 1)
        self.assertNotIn("MIIEabcDEF0123456789", out)
        self.assertNotIn("BEGIN RSA PRIVATE KEY", out)

    # ---- 队长打引擎的那组样例：逐条进用例（一条龙回归）
    def test_captain_sample_set_end_to_end(self):
        """队长打引擎的「该换／不该动」样例集：逐条断言."""
        for src in E1_SHOULD_NOT + E2_SHOULD_NOT:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(out, src, f"{src} 被误改")
                self.assertEqual(hits, [], f"{src} 被误改")
        for src in E3_SHOULD + E4_SHOULD:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertTrue(hits, f"{src} 未命中")
                self.assertIn("{{vault:auto_", out)
                self.assertNotIn(src.split("=")[-1], out)

    def test_idempotent_after_fixes(self):
        """收紧后幂等仍成立：第二遍结果不变、不再命中."""
        text = ("FEISHU_APP_SECRET=abcd1234efgh5678ijkl "
                "sk-ant-api03-AbCdEf0123456789XYZ "
                "password: Abc12345xyz "
                "desk-AAAAAAAAAAAAAAAAAAAA "
                "secret = secrets.token_hex(16)")
        out1, hits1 = vr.redact(text)
        self.assertTrue(hits1)
        out2, hits2 = vr.redact(out1)
        self.assertEqual(out2, out1, "第二遍结果变了")
        self.assertEqual(hits2, [], "第二遍不该再命中")
        self.assertIn("secret = secrets.token_hex(16)", out1)
        self.assertIn("desk-AAAAAAAAAAAAAAAAAAAA", out1)


class TestRedactEngineV0152(unittest.TestCase):
    """第 23 班补做：键名清单补词＋赋值式放宽＋引号形态（README 6.7 ①、27.2）."""

    def test_v0152_new_forms_replaced(self):
        """该换：api_key／secret_key（冒号清单）、MY_SECRET（空白赋值式）、
        appSecret／XSECRET（无下划线分隔）、JSON／YAML 引号形态."""
        for src in V0152_SHOULD:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(len(hits), 1, f"{src} 未命中")
                self.assertEqual(hits[0]["kind"], "keyname")
                self.assertIn("{{vault:auto_", out, f"{src} 未换成代码")
                self.assertNotIn("Abc12345xyz", out)
                self.assertNotIn("abcd1234efgh5678ijkl", out)

    def test_v0152_quotes_preserved_exactly(self):
        """③ 只换引号里面的值、引号保留：替换结果逐字可预期."""
        cases = [
            ('"app_secret": "abcd1234efgh5678ijkl"',
             '"app_secret": "{{vault:%s}}"'),
            ('"token": "Abc12345xyz"', '"token": "{{vault:%s}}"'),
            ("app_secret = 'Abc12345xyz'", "app_secret = '{{vault:%s}}'"),
        ]
        for src, tpl in cases:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                val = "abcd1234efgh5678ijkl" if "abcd1234" in src else "Abc12345xyz"
                self.assertEqual(out, tpl % vr.auto_name(val))
                self.assertEqual(len(hits), 1)

    def test_v0152_notouch_table_stays_untouched(self):
        """第 22 班「不该动」样例表＋第 23 班新增边界：逐字不动."""
        for src in E1_SHOULD_NOT + E2_SHOULD_NOT + NO_FP_SAMPLES + V0152_SHOULD_NOT:
            with self.subTest(src=src):
                out, hits = vr.redact(src, {"k": "somevalue12345"})
                self.assertEqual(out, src, f"{src} 被误改")
                self.assertEqual(hits, [], f"{src} 被误改")

    def test_k1_bare_key_removed_from_env_sensitive(self):
        """K1（23 班补做）：赋值式敏感词表去掉裸 KEY——hotkey／sort_key／
        primary_key／monkey 四条普通赋值逐字不动，license_key=… 仍该换."""
        for src in ["hotkey=ctrl_shift_2026", "sort_key=created_2026",
                    "primary_key=id_2026", "monkey=banana1234"]:
            with self.subTest(src=src):
                out, hits = vr.redact(src)
                self.assertEqual(out, src, f"{src} 被误改")
                self.assertEqual(hits, [], f"{src} 被误改")
        out, hits = vr.redact("license_key=abcd1234efgh5678ijkl")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["kind"], "keyname")
        self.assertEqual(out, "license_key={{vault:%s}}"
                         % vr.auto_name("abcd1234efgh5678ijkl"))

    def test_v0152_idempotent_with_quotes(self):
        """引号形态幂等：替换后的代码第二遍不再被动."""
        text = ('api_key: Abc12345xyz "app_secret": "abcd1234efgh5678ijkl" '
                "MY_SECRET = abcd1234efgh5678ijkl "
                "secret = secrets.token_hex(16)")
        out1, hits1 = vr.redact(text)
        self.assertEqual(len(hits1), 3)
        out2, hits2 = vr.redact(out1)
        self.assertEqual(out2, out1, "第二遍结果变了")
        self.assertEqual(hits2, [], "第二遍不该再命中")


class TestRedactRoutes(unittest.TestCase):
    """接口级断言：直接调路由函数（无 HTTP、audit 打桩）."""

    def setUp(self):
        from backend import main as studio_main   # noqa: PLC0415
        self.m = studio_main
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_redact_"))
        self.saved = (studio_main.gs.GIT_ROOT, studio_main.audit,
                      studio_main._redact_values)
        studio_main.gs.GIT_ROOT = self.tmp
        studio_main.audit = lambda *a, **k: None
        studio_main._redact_values = lambda: {
            "feishu_app_secret": FAKE_SECRET, "other_secret": FAKE_SECRET2}
        # 旧的分享根缓存要清掉（_share_root 走 gs.GIT_ROOT，实时取值）
        self.addCleanup(self._restore)

    def _restore(self):
        (self.m.gs.GIT_ROOT, self.m.audit, self.m._redact_values) = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_redact_endpoint_returns_text_and_hits(self):
        body = self.m.VaultRedactBody(text=f"x {FAKE_SECRET} y")
        r = self.m.api_vault_redact(body)
        self.assertNotIn(FAKE_SECRET, r["text"])
        self.assertEqual(len(r["hits"]), 1)
        self.assertIn("text", r)

    def test_redact_file_in_place_and_out_of_bounds(self):
        f = self.tmp / "note.md"
        f.write_text(f"内容 {FAKE_SECRET}\n", encoding="utf-8")
        r = self.m.api_vault_redact_file(self.m.VaultRedactFileBody(path=str(f)))
        self.assertTrue(r["changed"])
        self.assertNotIn(FAKE_SECRET, f.read_text(encoding="utf-8"))
        # 越界 → 400
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_redact_file(
                self.m.VaultRedactFileBody(path="/etc/passwd"))
        self.assertEqual(cm.exception.status_code, 400)

    def test_redact_file_rejects_config_dir(self):
        d = self.tmp / "config"
        d.mkdir()
        f = d / "x.txt"
        f.write_text(f"a {FAKE_SECRET}", encoding="utf-8")
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_redact_file(self.m.VaultRedactFileBody(path=str(f)))
        self.assertEqual(cm.exception.status_code, 400)

    def test_redact_file_too_large_rejected(self):
        f = self.tmp / "big.md"
        f.write_text("x" * (2 * 1024 * 1024 + 10), encoding="utf-8")
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_redact_file(self.m.VaultRedactFileBody(path=str(f)))
        self.assertEqual(cm.exception.status_code, 400)

    def test_redact_file_binary_rejected(self):
        f = self.tmp / "bin.dat"
        f.write_bytes(b"\x00\x01\x02binary")
        with self.assertRaises(self.m.HTTPException) as cm:
            self.m.api_vault_redact_file(self.m.VaultRedactFileBody(path=str(f)))
        self.assertEqual(cm.exception.status_code, 400)

    def test_redact_changed_and_scan_wiki(self):
        wiki = self.tmp / "llmwiki"
        (wiki / "raw").mkdir(parents=True)
        (wiki / "notes").mkdir(parents=True)
        (wiki / "raw" / "a.md").write_text(f"A {FAKE_SECRET}\n", encoding="utf-8")
        (wiki / "notes" / "b.md").write_text(f"B {FAKE_SECRET2}\n", encoding="utf-8")
        # redact-changed（显式 paths）
        r = self.m.api_vault_redact_changed(
            self.m.VaultRedactChangedBody(paths=[str(wiki / "raw" / "a.md")]))
        self.assertEqual(r["total"], 1)
        self.assertNotIn(FAKE_SECRET, (wiki / "raw" / "a.md").read_text(encoding="utf-8"))
        # scan-wiki（默认只读）
        s = self.m.api_vault_scan_wiki(self.m.VaultScanBody(apply=False))
        self.assertGreaterEqual(s["total"], 1)
        self.assertFalse(s["applied"])
        self.assertIn(FAKE_SECRET2, (wiki / "notes" / "b.md").read_text(encoding="utf-8"))

    def test_error_code_map_explicit_and_no_401(self):
        """新校验的错误码要在映射表里显式写全；401 只留给登录门禁."""
        want = {"bad_path": 400, "not_found": 404, "too_large": 400,
                "not_text": 400, "locked": 423, "unconfigured": 409,
                "bad_params": 400, "crypto": 500}
        for status, code in want.items():
            self.assertIn(status, self.m._REDACT_ERR_CODE)
            self.assertEqual(self.m._REDACT_ERR_CODE[status], code)
        self.assertNotIn(401, self.m._REDACT_ERR_CODE.values())


class TestEndToEnd(unittest.TestCase):
    """27.7-3 端到端：临时 wiki＋临时 git 仓库——条目里只剩代码，git log -p 搜不到明文."""

    def setUp(self):
        from backend import main as studio_main   # noqa: PLC0415
        self.m = studio_main
        self.tmp = Path(tempfile.mkdtemp(prefix="vault_e2e_"))
        self.repo = self.tmp / "repo"
        (self.repo / "llmwiki" / "raw").mkdir(parents=True)
        self.saved = (studio_main.gs.GIT_ROOT, studio_main.audit,
                      studio_main._redact_values)
        studio_main.gs.GIT_ROOT = self.repo
        studio_main.audit = lambda *a, **k: None
        studio_main._redact_values = lambda: {
            "feishu_app_secret": FAKE_SECRET, "other_secret": FAKE_SECRET2}
        self.addCleanup(self._restore)

    def _restore(self):
        (self.m.gs.GIT_ROOT, self.m.audit, self.m._redact_values) = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _git(self, *args: str) -> str:
        p = subprocess.run(["git", "-C", str(self.repo), *args],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        return p.stdout

    def test_e2e_commit_leaves_only_codes(self):
        from backend import git_store as gs   # noqa: PLC0415
        # 临时 git 仓库（产品路径：ensure_repo）
        self.assertTrue(gs.ensure_repo())
        entry = self.repo / "llmwiki" / "raw" / "entry.md"
        entry.write_text(f"# 条目\n\n飞书密钥是 {FAKE_SECRET}，请查代码表。\n",
                         encoding="utf-8")
        # 走与 commit.sh 相同的函数（提交前强制替换闸）
        r = self.m._redact_before_commit()
        self.assertGreaterEqual(r["total"], 1)
        text = entry.read_text(encoding="utf-8")
        self.assertNotIn(FAKE_SECRET, text)
        self.assertIn("{{vault:feishu_app_secret}}", text)
        # 提交后 git log -p 全库搜不到假密钥明文
        self._git("add", "llmwiki")
        self._git("-c", "core.hooksPath=/dev/null", "commit", "--quiet",
                  "-m", "wiki: 收录 1 条 raw")
        log = self._git("log", "-p", "--all")
        self.assertNotIn(FAKE_SECRET, log)

    def test_e2e_commit_keeps_code_sample_line_intact(self):
        """第 22 班补做：条目里的代码样例行保持原样，两处假密钥换成代码，
        git log -p 搜不到明文."""
        from backend import git_store as gs   # noqa: PLC0415
        self.assertTrue(gs.ensure_repo())
        entry = self.repo / "llmwiki" / "raw" / "entry2.md"
        entry.write_text(
            "# 条目\n\n"
            f"飞书密钥是 {FAKE_SECRET}，请查代码表。\n"
            "取值写法：secret = secrets.token_hex(16)\n"
            f"另一个 sk 密钥 sk-ant-api03-AbCdEf0123456789XYZ\n",
            encoding="utf-8")
        r = self.m._redact_before_commit()
        self.assertGreaterEqual(r["total"], 2)
        text = entry.read_text(encoding="utf-8")
        # 代码样例行逐字保留（E2）
        self.assertIn("secret = secrets.token_hex(16)", text)
        # 两处假密钥都被换成代码
        self.assertNotIn(FAKE_SECRET, text)
        self.assertNotIn("sk-ant-api03-AbCdEf0123456789XYZ", text)
        self.assertEqual(text.count("{{vault:auto_"), 1)
        self.assertIn("{{vault:feishu_app_secret}}", text)
        self._git("add", "llmwiki")
        self._git("-c", "core.hooksPath=/dev/null", "commit", "--quiet",
                  "-m", "wiki: 收录 1 条 raw")
        log = self._git("log", "-p", "--all")
        self.assertNotIn(FAKE_SECRET, log)
        self.assertNotIn("sk-ant-api03-AbCdEf0123456789XYZ", log)

    def test_scan_wiki_apply_creates_rollback_commit(self):
        from backend import git_store as gs   # noqa: PLC0415
        self.assertTrue(gs.ensure_repo())
        entry = self.repo / "llmwiki" / "raw" / "s.md"
        entry.write_text(f"值 {FAKE_SECRET2}\n", encoding="utf-8")
        # 先有基线提交（可回滚的起点）
        self._git("add", "llmwiki")
        self._git("-c", "core.hooksPath=/dev/null", "commit", "--quiet",
                  "-m", "基线")
        # 改一处（让 apply 前的自动提交有东西可提交）
        entry.write_text(f"值 {FAKE_SECRET2}\n再补一行\n", encoding="utf-8")
        # 只读扫描：命中但不落盘
        s = self.m.api_vault_scan_wiki(self.m.VaultScanBody(apply=False))
        self.assertGreaterEqual(s["total"], 1)
        self.assertFalse(s["applied"])
        self.assertIn(FAKE_SECRET2, entry.read_text(encoding="utf-8"))
        # apply：先自动提交一次（可回滚）再落盘
        s2 = self.m.api_vault_scan_wiki(self.m.VaultScanBody(apply=True))
        self.assertTrue(s2["applied"])
        self.assertNotIn(FAKE_SECRET2, entry.read_text(encoding="utf-8"))
        self.assertIn("{{vault:", entry.read_text(encoding="utf-8"))
        log = self._git("log", "--oneline")
        self.assertIn("vault: 全库替换前自动提交", log)
        # 回滚点存在：那笔自动提交里还有替换前的原文
        rollback = self._git("show", "HEAD~1:llmwiki/raw/s.md")
        self.assertIn(FAKE_SECRET2, rollback)


class TestBinVaultRedact(unittest.TestCase):
    """席位命令 `vault redact <文件>`：原地替换、回执打印命中清单、退出码 0/1/2."""

    def _serve(self, routes: dict):
        _STUB_ROUTES.clear()
        _STUB_ROUTES.update(routes)
        _STUB_CAPTURED.clear()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubApiHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        def _stop():
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)

        self.addCleanup(_stop)
        return srv.server_address[1]

    def _run(self, port: int, args: list[str]):
        env = dict(os.environ)
        env["STUDIO_PORT"] = str(port)
        return subprocess.run(
            [sys.executable, str(_BIN_VAULT), *args],
            capture_output=True, text=True, env=env, timeout=30)

    def test_redact_prints_hits_and_exit_0(self):
        port = self._serve({("POST", "/api/vault/redact-file"):
                            (200, {"path": "/share/llmwiki/raw/a.md",
                                   "hits": [{"kind": "registered",
                                             "name": "feishu_app_secret",
                                             "start": 10, "line": 3}],
                                   "changed": True})})
        r = self._run(port, ["redact", "/share/llmwiki/raw/a.md"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("第 3 行", r.stdout)
        self.assertIn("{{vault:feishu_app_secret}}", r.stdout)
        self.assertNotIn(FAKE_SECRET, r.stdout)
        self.assertEqual(_STUB_CAPTURED[0][1], "/api/vault/redact-file")

    def test_redact_no_hits_exit_0(self):
        port = self._serve({("POST", "/api/vault/redact-file"):
                            (200, {"path": "/share/x.md", "hits": [], "changed": False})})
        r = self._run(port, ["redact", "/share/x.md"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("未发现密钥原文", r.stdout)

    def test_redact_usage_error_exit_2(self):
        port = self._serve({})
        r = self._run(port, ["redact"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("用法错误", r.stderr)

    def test_redact_failure_exit_1(self):
        port = self._serve({("POST", "/api/vault/redact-file"):
                            (400, {"detail": "路径越界：只允许 /share 下的文件"})})
        r = self._run(port, ["redact", "/etc/passwd"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("路径越界", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
