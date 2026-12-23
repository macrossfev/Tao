#!/usr/bin/env python3
"""v0.21 系列单测：四处版本真源动态比对＋首页启动器（状态机／探测／保存／脱敏／
有效模型／亮灯重启空闲席位）＋claude_seat.sh 注入段静态检查＋前端静态检查＋
遥测回退（README 三十四.5；工单第 29 班线 A 2026-12-06）.

纪律（沿 test_v0180/v0190/v0200）：
- 零真实保险箱：sec.resolve／ref_set 全打桩，不 setup、不 reset、不解锁；
- 零网络：urlopen 全打桩（urllib.error.HTTPError／URLError 人工构造）；
- 本文件不钉死版本号（版本每班前进，钉死就每班必挂）；
- backend.main 相关用例需 fastapi，宿主缺 fastapi 时自动跳过（同 test_v014_api 预期）。

跑法（容器内或宿主）：python3 tests/test_v0210.py   （标准库 unittest）
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import threading
import unittest
import urllib.error
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

SEAT_SH = ROOT / "scripts" / "tao_seat.sh"
INDEX_HTML = ROOT / "frontend" / "index.html"
APP_JS = ROOT / "frontend" / "app.js"
TELEMETRY = ROOT / "backend" / "telemetry.py"


def _load_module(path: Path, name: str):
    # 无 .py 扩展名的启动器 spec_from_file_location 推不出 loader，显式给
    # SourceFileLoader（test_v0180 实测教训）。
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, str(path), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- 四处版本相等

class TestV0210VersionSources(unittest.TestCase):
    """① VERSION＝FastAPI version＝app_version＝徽章：四处相等，不钉死数字."""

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
        badge = INDEX_HTML.read_text(encoding="utf-8")
        m3 = re.search(r"v(\d+\.\d+\.\d+)", badge)
        self.assertIsNotNone(m3, "index.html 徽章里找不到 vX.Y.Z")
        self.assertEqual(m3.group(1), ver, "徽章版本应与 VERSION 一致")

    def test_this_file_has_no_hardcoded_version(self):
        ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        src = Path(__file__).read_text(encoding="utf-8")
        self.assertNotIn(ver, src, "本文件不得钉死版本号（版本每班前进，钉死就每班必挂）")
        self.assertNotRegex(src, r"v\d+\.\d+\.\d+", "本文件不得出现 vX.Y.Z 字面量")


# ---------------------------------------------------------------- 启动器模块（单文件加载，打桩）

def _load_launcher():
    return _load_module(ROOT / "backend" / "llm_launcher.py", "llm_launcher_under_test")


class _LlmCase(unittest.TestCase):
    """公共 setUp：载模块、清内存态、压掉环境凭据（保证判定路径可控）."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_launcher()
        cls.SE = cls.mod.sec.SecretsError

    def setUp(self):
        m = self.mod
        m._probe_result = None
        m._probing = False
        m._reg_cache = None
        self._env = mock.patch.dict(os.environ, {
            "ANTHROPIC_AUTH_TOKEN": "", "ANTHROPIC_BASE_URL": "", "ANTHROPIC_MODEL": ""})
        self._env.start()
        self.addCleanup(self._env.stop)


class TestLlmLauncherStates(_LlmCase):
    """状态机五种状态判定（resolve 打桩：locked／not_found／unconfigured／回假值）＋环境分支."""

    def _stub(self, side_effect):
        return mock.patch.object(self.mod.sec, "resolve", side_effect=side_effect)

    def test_locked_vault_state_locked(self):
        with self._stub(self.SE("locked", "保险箱未解锁")):
            st = self.mod.status()
        self.assertEqual(st["state"], "locked")
        self.assertFalse(st["ready"])

    def test_ref_missing_state_unconfigured(self):
        with self._stub(self.SE("not_found", "查无此条目")):
            st = self.mod.status()
        self.assertEqual(st["state"], "unconfigured")

    def test_vault_unconfigured_state_unconfigured(self):
        with self._stub(self.SE("unconfigured", "保险箱未配置")):
            st = self.mod.status()
        self.assertEqual(st["state"], "unconfigured")

    def test_registered_no_result_checking(self):
        with self._stub(["https://x.example/", "sk-test", "auto"]):
            st = self.mod.status()
        self.assertEqual(st["state"], "checking")
        self.mod._probing = True
        with self._stub(["https://x.example/", "sk-test", "auto"]):
            st = self.mod.status()
        self.assertEqual(st["state"], "checking")

    def test_registered_probe_ok_ready_launcher(self):
        self.mod._probe_result = {"ok": True, "reason": "", "http_status": 200,
                                  "base_url": "https://x.example", "model": "glm-5.4[1m]",
                                  "checked_at": "2026-12-06T03:00:00+0800"}
        with self._stub(["https://x.example/", "sk-test", "glm-5.4[1m]"]):
            st = self.mod.status()
        self.assertTrue(st["ready"])
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["source"], "launcher")
        self.assertTrue(st["checked_at"])

    def test_registered_probe_fail_error_with_reason(self):
        self.mod._probe_result = {"ok": False, "reason": "密钥不对", "http_status": 401,
                                  "base_url": "https://x.example", "model": "auto",
                                  "checked_at": "t"}
        with self._stub(["https://x.example/", "sk-test", "auto"]):
            st = self.mod.status()
        self.assertEqual(st["state"], "error")
        self.assertEqual(st["detail"], "密钥不对")

    def test_env_branch_ready_when_no_registration(self):
        with self._stub(self.SE("not_found", "查无此条目")):
            with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "envtok",
                                              "ANTHROPIC_BASE_URL": "https://env.example/"}):
                st = self.mod.status()
        self.assertTrue(st["ready"])
        self.assertEqual(st["source"], "env")
        self.assertEqual(st["base_url"], "https://env.example")

    def test_env_branch_ready_when_vault_locked(self):
        # 开发容器同款：保险箱上锁（登记态未知）＋环境凭据在 → 照旧就绪
        with self._stub(self.SE("locked", "保险箱未解锁")):
            with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "envtok"}):
                st = self.mod.status()
        self.assertTrue(st["ready"])
        self.assertEqual(st["source"], "env")

    def test_env_branch_skipped_when_launcher_registered(self):
        # 启动器已登记：环境凭据不再顶状态（换密钥要重新亮灯）
        self.mod._probe_result = {"ok": False, "reason": "密钥不对", "http_status": 401,
                                  "base_url": "https://x.example", "model": "auto",
                                  "checked_at": "t"}
        with self._stub(["https://x.example/", "sk-test", "auto"]):
            with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "envtok"}):
                st = self.mod.status()
        self.assertEqual(st["state"], "error")
        self.assertEqual(st["source"], "launcher")

    def test_status_shape_no_key_material(self):
        self.mod._probe_result = {"ok": True, "reason": "", "http_status": 200,
                                  "base_url": "https://x.example", "model": "auto",
                                  "checked_at": "t"}
        with self._stub(["https://x.example/", "sk-secret-value", "auto"]):
            st = self.mod.status()
        self.assertEqual(set(st), {"state", "ready", "source", "base_url", "model",
                                   "detail", "checked_at"})
        self.assertNotIn("sk-secret-value", json.dumps(st, ensure_ascii=False))
        self.assertNotIn("key", json.dumps(st, ensure_ascii=False))


class _FakeResp:
    def __init__(self, body, code=200):
        self._b = body.encode("utf-8")
        self._c = code

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._b

    def getcode(self):
        return self._c


_OK_BODY = json.dumps({"content": [{"type": "text", "text": "好"}], "role": "assistant"})


class TestLlmLauncherProbe(_LlmCase):
    """探测（urlopen 打桩）：判定分支＋请求断言＋脱敏断言."""

    def _run(self, urlopen_impl, resolve_side):
        calls = []

        def recorder(req, timeout=None):
            calls.append({"url": req.full_url, "headers": dict(req.header_items()),
                          "body": req.data.decode("utf-8")})
            return urlopen_impl(req, timeout) if urlopen_impl is not None else None

        with mock.patch.object(self.mod.sec, "resolve", side_effect=resolve_side):
            with mock.patch.object(self.mod, "urlopen", recorder):
                r = self.mod.probe()
        return r, calls

    def test_probe_ok_single_model(self):
        r, calls = self._run(lambda req, t: _FakeResp(_OK_BODY),
                             ["https://api.example.com/", "sk-test", "glm-5.4[1m]"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["http_status"], 200)
        self.assertEqual(len(r["models_ok"]), 1)
        self.assertEqual(len(calls), 1)
        c = calls[0]
        self.assertTrue(c["url"].endswith("/v1/messages"), c["url"])
        self.assertEqual(c["url"].rsplit("/v1/messages", 1)[0], "https://api.example.com")
        self.assertIn("sk-test", c["headers"].get("Authorization", ""))
        self.assertIn("Bearer", c["headers"].get("Authorization", ""))
        self.assertIn("sk-test", c["headers"].get("X-api-key", ""))
        self.assertEqual(json.loads(c["body"])["max_tokens"], 8)
        self.assertEqual(json.loads(c["body"])["messages"][0]["role"], "user")
        # 内存结果落了，状态 ready
        self.assertTrue(self.mod._probe_result["ok"])

    def test_probe_401_wrong_key(self):
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(req.full_url, 401, "unauthorized", None,
                                       io.BytesIO(b'{"error":"bad key"}'))),
            ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "密钥不对")
        self.assertEqual(r["http_status"], 401)

    def test_probe_403_wrong_key(self):
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(req.full_url, 403, "forbidden", None, io.BytesIO(b"x"))),
            ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertEqual(r["reason"], "密钥不对")

    def test_probe_url_error(self):
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.URLError("connection refused")),
            ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertFalse(r["ok"])
        self.assertIn("连不上接口地址", r["reason"])

    def test_probe_404_wrong_base(self):
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(req.full_url, 404, "nope", None, io.BytesIO(b"x"))),
            ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertEqual(r["reason"], "接口地址不对")

    def test_probe_400_model_name(self):
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(req.full_url, 400, "bad", None,
                                       io.BytesIO(b'{"error":{"type":"invalid_request_error",'
                                                  b'"message":"Model not exist"}}'))),
            ["https://api.example.com", "sk-test", "glm-9.9[1m]"])
        self.assertEqual(r["reason"], "模型名不对")

    def test_probe_400_other(self):
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(req.full_url, 400, "bad", None,
                                       io.BytesIO(b'{"error":"oversized"}'))),
            ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertTrue(r["reason"].startswith("接口返回 400"))

    def test_probe_200_empty_content(self):
        r, _ = self._run(lambda req, t: _FakeResp(json.dumps({"content": []})),
                         ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertFalse(r["ok"])
        self.assertIn("没有内容", r["reason"])

    def test_probe_auto_both_models(self):
        r, calls = self._run(lambda req, t: _FakeResp(_OK_BODY),
                             ["https://api.example.com", "sk-test", "auto"])
        self.assertTrue(r["ok"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(r["models_ok"]), 2)
        # 请求体发裸名（第 30 班裁定：探测剥尾部 [1m]，服务端不收带后缀的 ID）
        sent = [json.loads(c["body"])["model"] for c in calls]
        self.assertEqual(sent, ["glm-5.4", "glm-5.3-flash"])
        # models_ok 里的名字仍等于 PRESET_MODELS（带 [1m] 原名，不剥）
        self.assertEqual([m["model"] for m in r["models_ok"]],
                         list(self.mod.PRESET_MODELS))

    def test_probe_auto_second_model_fail(self):
        state = {"n": 0}

        def impl(req, timeout=None):
            state["n"] += 1
            if state["n"] == 2:
                raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", None,
                                             io.BytesIO(b"x"))
            return _FakeResp(_OK_BODY)

        r, calls = self._run(impl, ["https://api.example.com", "sk-test", "auto"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "密钥不对")
        self.assertEqual(len(calls), 2)

    def test_probe_single_fail_short_circuit(self):
        def impl(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", None, io.BytesIO(b"x"))

        r, calls = self._run(impl, ["https://api.example.com", "sk-test", "glm-5.4[1m]"])
        self.assertFalse(r["ok"])
        self.assertEqual(len(calls), 1)

    def test_probe_reason_redacted(self):
        key = "sk-leaky-key-value"
        body = ("upstream auth failed with credential " + key).encode("utf-8")
        r, _ = self._run(
            lambda req, t: (_ for _ in ()).throw(
                urllib.error.HTTPError(req.full_url, 500, "boom", None, io.BytesIO(body))),
            ["https://api.example.com", key, "glm-5.4[1m]"])
        self.assertFalse(r["ok"])
        self.assertNotIn(key, r["reason"])
        self.assertIn("***", r["reason"])

    def test_probe_resolve_locked_not_stored(self):
        r, _ = self._run(None, self.SE("locked", "保险箱未解锁"))
        self.assertFalse(r["ok"])
        self.assertIsNone(self.mod._probe_result, "resolve 失败不得落内存结果")

    def test_trailing_slash_stripped(self):
        r, calls = self._run(lambda req, t: _FakeResp(_OK_BODY),
                             ["https://api.example.com///", "sk-test", "glm-5.4[1m]"])
        self.assertTrue(r["ok"])
        self.assertTrue(calls[0]["url"].startswith("https://api.example.com/v1/messages"))


class TestWireModelNames(_LlmCase):
    """第 30 班裁定：探测请求体剥尾部 [1m]（服务端不收带后缀的 ID），
    但登记／models_ok／effective_model() 仍用带 [1m] 的原名——席位靠它拿 1M 窗口.
    """

    def test_preset_models_pinned_with_1m_suffix(self):
        """PRESET_MODELS 字面值钉死带 [1m]：无 [1m] 时 harness 对第三方裸 ID 按 200k
        算窗，席位拿不到 1M 上下文——不许改成裸名。"""
        self.assertEqual(self.mod.PRESET_MODELS, ("glm-5.4[1m]", "glm-5.3-flash[1m]"))

    def _sent_models(self, model_ref):
        calls = []

        def recorder(req, timeout=None):
            calls.append({"url": req.full_url, "body": req.data.decode("utf-8")})
            return _FakeResp(_OK_BODY)

        with mock.patch.object(self.mod.sec, "resolve",
                               side_effect=["https://api.example.com", "sk-test", model_ref]):
            with mock.patch.object(self.mod, "urlopen", recorder):
                r = self.mod.probe()
        return r, [json.loads(c["body"])["model"] for c in calls]

    def test_single_model_bracket_sent_bare(self):
        r, sent = self._sent_models("glm-5.3-flash[1m]")
        self.assertTrue(r["ok"])
        self.assertEqual(sent, ["glm-5.3-flash"])
        self.assertEqual([m["model"] for m in r["models_ok"]], ["glm-5.3-flash[1m]"])

    def test_bare_model_sent_asis(self):
        r, sent = self._sent_models("glm-4.7")
        self.assertTrue(r["ok"])
        self.assertEqual(sent, ["glm-4.7"])

    def test_space_before_bracket_stripped(self):
        r, sent = self._sent_models("glm-5.4 [1m]")
        self.assertTrue(r["ok"])
        self.assertEqual(sent, ["glm-5.4"])

    def test_only_bracket_sent_asis(self):
        r, sent = self._sent_models("[1m]")
        self.assertTrue(r["ok"])
        self.assertEqual(sent, ["[1m]"], "剥完为空须原样返回")

    def test_non_1m_names_sent_asis(self):
        for name in ("kimi-x-1m", "x[2m]", "x[1M]"):
            with self.subTest(model=name):
                r, sent = self._sent_models(name)
                self.assertTrue(r["ok"])
                self.assertEqual(sent, [name],
                                 "只认尾部字面 [1m]（大小写敏感），其余不碰")

    def test_bracket_inside_name_not_touched(self):
        r, sent = self._sent_models("glm[1m]-x[1m]")
        self.assertTrue(r["ok"])
        self.assertEqual(sent, ["glm[1m]-x"], "只剥尾部一处")

    def test_single_ready_effective_model_keeps_bracket(self):
        """单一模型亮灯后 effective_model() 回的仍是带 [1m] 的原名（席位拿 1M 窗口）。"""
        r, _ = self._sent_models("glm-5.3-flash[1m]")
        self.assertTrue(r["ok"])
        self.assertEqual(self.mod.effective_model("glm-5.3-flash[1m]"),
                         "glm-5.3-flash[1m]")


class TestLlmLauncherSave(_LlmCase):
    """保存校验：非法拒绝；合法恰好写三条（备注「首页启动器」）→ 立即探测 → 回 status."""

    def setUp(self):
        super().setUp()
        self.ref_calls = []
        self._ref_patch = mock.patch.object(
            self.mod.sec, "ref_set",
            side_effect=lambda name, value, note=None: self.ref_calls.append(
                {"name": name, "value": value, "note": note}))
        self._ref_patch.start()
        self.addCleanup(self._ref_patch.stop)

    def _save(self, key="sk-test", base="https://api.example.com", model="auto"):
        def fake_resolve(name):
            return {self.mod.REF_BASE: base, self.mod.REF_KEY: key,
                    self.mod.REF_MODEL: model}[name]

        with mock.patch.object(self.mod.sec, "resolve", side_effect=fake_resolve):
            with mock.patch.object(self.mod, "urlopen",
                                   lambda req, timeout=None: _FakeResp(_OK_BODY)):
                return self.mod.save(key, base, model)

    def test_empty_key_rejected(self):
        with self.assertRaises(ValueError):
            self._save(key="  ")

    def test_whitespace_key_rejected(self):
        with self.assertRaises(ValueError):
            self._save(key="sk has space")

    def test_long_key_rejected(self):
        with self.assertRaises(ValueError):
            self._save(key="k" * (self.mod.KEY_MAX_LEN + 1))

    def test_non_http_base_rejected(self):
        with self.assertRaises(ValueError):
            self._save(base="ftp://api.example.com")
        with self.assertRaises(ValueError):
            self._save(base="api.example.com")

    def test_too_long_model_rejected(self):
        with self.assertRaises(ValueError):
            self._save(model="m" * (self.mod.MODEL_MAX_LEN + 1))

    def test_empty_single_model_rejected(self):
        with self.assertRaises(ValueError):
            self._save(model="  ")

    def test_valid_save_three_refs_then_probe(self):
        st = self._save()
        self.assertEqual(len(self.ref_calls), 3, "ref_set 恰好三次")
        self.assertEqual([c["name"] for c in self.ref_calls],
                         [self.mod.REF_BASE, self.mod.REF_KEY, self.mod.REF_MODEL])
        for c in self.ref_calls:
            self.assertEqual(c["note"], "首页启动器")
        self.assertEqual(self.ref_calls[1]["value"], "sk-test")   # 密钥只进保险箱
        self.assertTrue(st["ready"])
        self.assertNotIn("sk-test", json.dumps(st, ensure_ascii=False))
        self.assertTrue(self.mod._probe_result["ok"])


class TestEffectiveModel(_LlmCase):
    """effective_model 四种情形：单一就绪→启动器模型；auto／未就绪／无结果→原样."""

    def _set(self, ok, model):
        self.mod._probe_result = {"ok": ok, "reason": "" if ok else "x", "http_status": 200,
                                  "base_url": "https://x", "model": model, "checked_at": "t"}

    def test_single_ready_returns_launcher_model(self):
        self._set(True, "glm-5.4[1m]")
        self.assertEqual(self.mod.effective_model("glm-5.3-flash[1m]"), "glm-5.4[1m]")

    def test_auto_ready_passthrough(self):
        self._set(True, "auto")
        self.assertEqual(self.mod.effective_model("glm-5.3-flash[1m]"), "glm-5.3-flash[1m]")

    def test_not_ready_passthrough(self):
        self._set(False, "glm-5.4[1m]")
        self.assertEqual(self.mod.effective_model("glm-5.3-flash[1m]"), "glm-5.3-flash[1m]")

    def test_no_result_passthrough(self):
        self.mod._probe_result = None
        self.assertEqual(self.mod.effective_model("glm-5.3-flash[1m]"), "glm-5.3-flash[1m]")


class TestCurrentCreds(_LlmCase):
    """current_creds：先容器环境，再启动器；未就绪回两个空串."""

    def test_env_wins(self):
        self.mod._probe_result = {"ok": True, "reason": "", "http_status": 200,
                                  "base_url": "https://x", "model": "auto", "checked_at": "t"}
        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "envtok",
                                          "ANTHROPIC_BASE_URL": "https://env.example/"}):
            base, tok = self.mod.current_creds()
        self.assertEqual((base, tok), ("https://env.example", "envtok"))

    def test_launcher_fallback(self):
        self.mod._probe_result = {"ok": True, "reason": "", "http_status": 200,
                                  "base_url": "https://x", "model": "auto", "checked_at": "t"}
        with mock.patch.object(self.mod.sec, "resolve",
                               side_effect=["https://api.example.com/", "sk-test"]):
            base, tok = self.mod.current_creds()
        self.assertEqual((base, tok), ("https://api.example.com", "sk-test"))

    def test_not_ready_empty(self):
        self.mod._probe_result = None
        base, tok = self.mod.current_creds()
        self.assertEqual((base, tok), ("", ""))


class TestOnVaultStateChange(_LlmCase):
    """保险箱状态变化：解锁→后台探测就绪回调 on_lit；上锁／重置→内存结果作废."""

    def test_locked_clears_result_no_probe(self):
        self.mod._probe_result = {"ok": True, "reason": "", "http_status": 200,
                                  "base_url": "https://x", "model": "auto", "checked_at": "t"}
        lit = []
        self.mod.set_on_lit(lambda: lit.append(1))
        with mock.patch.object(self.mod.sec, "state", return_value="locked"):
            self.mod.on_vault_state_change()
        self.assertIsNone(self.mod._probe_result)
        self.assertEqual(lit, [])

    def test_unlock_probes_and_calls_on_lit(self):
        lit = []
        ev = threading.Event()
        self.mod.set_on_lit(lambda: (lit.append(1), ev.set()))
        # 后台线程要活到用例结束：桩用 start＋addCleanup，不用 with（线程跑完前 patch 不能撤）
        for target, kwargs in (
                (self.mod.sec, {"attribute": "state", "return_value": "unlocked"}),
                (self.mod.sec, {"attribute": "resolve",
                                "side_effect": ["https://api.example.com", "sk-test", "auto"]}),
                (self.mod, {"attribute": "urlopen",
                            "new": lambda req, timeout=None: _FakeResp(_OK_BODY)})):
            p = mock.patch.object(target, kwargs.pop("attribute"), **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.mod.on_vault_state_change()
        self.assertTrue(ev.wait(5), "后台探测未在 5 秒内完成")
        self.assertEqual(lit, [1])
        self.assertTrue(self.mod._probe_result["ok"])

    def test_unlock_fail_does_not_call_on_lit(self):
        lit = []
        self.mod.set_on_lit(lambda: lit.append(1))
        with mock.patch.object(self.mod.sec, "resolve", side_effect=self.SE("not_found", "查无")):
            self.mod.on_vault_state_change()
        self.assertEqual(lit, [])


# ---------------------------------------------------------------- tao_seat.sh 静态检查

class TestTaoSeatShStatic(unittest.TestCase):
    """注入段静态检查（UX20-2a）：两个 vault resolve、TAO_* 导出、模型不走 vault、
    位置正确、原生唯一 exec（无默认/回退 exec claude）。"""

    def setUp(self):
        self.src = SEAT_SH.read_text(encoding="utf-8")

    def test_has_two_vault_resolves(self):
        self.assertIn("vault resolve llm_base_url", self.src)
        self.assertIn("vault resolve llm_api_key", self.src)
        self.assertEqual(self.src.count("vault resolve llm_"), 2)

    def test_exports_tao_auth_vars(self):
        self.assertIn('export TAO_BASE_URL="$_llm_base"', self.src)
        self.assertIn('TAO_API_KEY="$_llm_key"', self.src)
        self.assertNotIn("ANTHROPIC_", self.src,
                         "拉起器只导出 Tao 原生名（旧名仅引擎内兼容回退）")

    def test_model_not_from_vault(self):
        self.assertNotRegex(self.src, r'TAO_MODEL="\$\(vault')
        self.assertIn('export TAO_MODEL="$MODEL"', self.src)

    def test_order_model_then_vault_then_exec(self):
        i_model = self.src.index('export TAO_MODEL="$MODEL"')
        i_vault = self.src.index("vault resolve llm_base_url")
        i_exec = self.src.index("exec tao-agent")
        self.assertLess(i_model, i_vault, "注入段应在 export TAO_MODEL 之后")
        self.assertLess(i_vault, i_exec, "注入段应在 exec tao-agent 之前")
        self.assertIn('exec tao-agent --effort "$EFFORT" --permission-mode acceptEdits', self.src)
        self.assertNotIn("exec claude", self.src, "原生唯一拉起器：无默认/回退 exec claude")

    def test_silent_skip_comment(self):
        self.assertIn("静默跳过", self.src)


# ---------------------------------------------------------------- 前端静态检查

class TestFrontendStatic(unittest.TestCase):
    """index.html／app.js 静态检查：胶囊存在、密钥框密码型、api_key 不进 storage."""

    def test_capsule_present(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        self.assertIn('id="llm-capsule"', src)
        self.assertIn("启动器", src)
        self.assertIn('id="llm-panel"', src)
        self.assertIn('id="llm-notify"', src)

    def test_key_input_is_password(self):
        src = INDEX_HTML.read_text(encoding="utf-8")
        m = re.search(r'<input id="llm-key"[^>]*>', src)
        self.assertIsNotNone(m, "找不到密钥输入框 #llm-key")
        self.assertIn('type="password"', m.group(0))
        self.assertIn('autocomplete="off"', m.group(0))

    def test_appjs_no_api_key_in_storage(self):
        src = APP_JS.read_text(encoding="utf-8")
        bad = re.findall(r"(?:localStorage|sessionStorage)\.(?:setItem|getItem)[^;\n]*api_key",
                         src) + re.findall(r"api_key[^;\n]*(?:localStorage|sessionStorage)", src)
        self.assertEqual(bad, [], "api_key 不得进 localStorage／sessionStorage")
        self.assertIn("loadLlm()", src)
        self.assertIn("llm-capsule", src)

    def test_appjs_wiring(self):
        src = APP_JS.read_text(encoding="utf-8")
        self.assertIn("'/api/llm'", src)
        self.assertIn("'/api/llm/test'", src)
        self.assertIn("$('llm-key').value = ''", src, "提交后必须清空密钥输入框")


# ---------------------------------------------------------------- backend.main 相关（需 fastapi）

try:
    sys_fastapi = True
    BACKEND = Path(__file__).resolve().parent.parent / "backend"
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend import main as studio_main  # noqa: E402
except Exception:  # noqa: BLE001 — 宿主缺 fastapi 等依赖时跳过（同 test_v014_api 预期）
    sys_fastapi = False


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestMainLlmRoutes(unittest.TestCase):
    """启动器三接口：路由函数直调（无 HTTP）；audit 打桩；保险箱打桩."""

    def setUp(self):
        self._orig_audit = studio_main.audit
        self.audit_calls = []
        studio_main.audit = lambda *a, **k: self.audit_calls.append((a, k))
        self._orig_state = studio_main.sec.state
        self._orig_save = studio_main.llm_launcher.save
        self._orig_status = studio_main.llm_launcher.status
        self._orig_probe = studio_main.llm_launcher.probe
        self._orig_ensure = studio_main.llm_launcher.ensure_probe
        self._orig_restart = studio_main.restart_idle_engine_seats
        studio_main.llm_launcher.ensure_probe = lambda: None

    def tearDown(self):
        studio_main.audit = self._orig_audit
        studio_main.sec.state = self._orig_state
        studio_main.llm_launcher.save = self._orig_save
        studio_main.llm_launcher.status = self._orig_status
        studio_main.llm_launcher.probe = self._orig_probe
        studio_main.llm_launcher.ensure_probe = self._orig_ensure
        studio_main.restart_idle_engine_seats = self._orig_restart

    def test_get_llm_no_key_and_presets(self):
        studio_main.llm_launcher.status = lambda: {"state": "ready", "ready": True,
                                                   "source": "env", "base_url": "https://e",
                                                   "model": "auto", "detail": "", "checked_at": ""}
        st = studio_main.api_llm_status()
        blob = json.dumps(st, ensure_ascii=False)
        self.assertEqual(st["presets"][0]["id"], "glm")
        self.assertEqual(st["presets"][0]["models"], list(studio_main.llm_launcher.PRESET_MODELS))
        self.assertIn("智谱", st["presets"][0]["label"])
        # 第 50 班（四十.33.1）旧→新：预设带官方取密钥入口 key_url（如 deepseek 的 …/api_keys），
        # 整串含 "api_key" 子串会误伤——收紧为字段级：回包不得出现 "api_key": 这样的密钥字段
        self.assertNotIn('"api_key":', blob)
        self.assertNotIn("sk-", blob)

    def test_post_llm_locked_423(self):
        studio_main.sec.state = lambda: "locked"
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main.api_llm_save(studio_main.LlmLauncherBody(
                api_key="sk-x", base_url="https://x", model="auto"))
        self.assertEqual(cm.exception.status_code, 423)
        self.assertEqual(cm.exception.detail["reason"], "locked")

    def test_post_llm_unconfigured_saves_without_vault(self):
        # v0.23：保险箱没配置也放行——三条登记由 secrets.ref_set 落到启动器临时文件
        studio_main.sec.state = lambda: "unconfigured"
        save_calls = []
        studio_main.llm_launcher.save = lambda k, b, m: save_calls.append((k, b, m))
        studio_main.llm_launcher.status = lambda: {"state": "checking", "ready": False,
                                                   "source": "", "base_url": "", "model": "",
                                                   "detail": "", "checked_at": ""}
        st = studio_main.api_llm_save(studio_main.LlmLauncherBody(
            api_key="sk-x", base_url="https://x", model="auto"))
        self.assertEqual(len(save_calls), 1)
        self.assertEqual(st["state"], "checking")

    def test_post_llm_bad_params_400(self):
        studio_main.sec.state = lambda: "unlocked"

        def boom(key, base, model):
            raise ValueError("API 密钥不能为空")

        studio_main.llm_launcher.save = boom
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main.api_llm_save(studio_main.LlmLauncherBody(
                api_key="", base_url="https://x", model="auto"))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("密钥", str(cm.exception.detail))

    def test_post_llm_ok_audits_key_len_only(self):
        studio_main.sec.state = lambda: "unlocked"
        key = "sk-super-secret-value"
        studio_main.llm_launcher.save = lambda k, b, m: None
        studio_main.llm_launcher.status = lambda: {"state": "ready", "ready": True,
                                                   "source": "launcher", "base_url": "https://x",
                                                   "model": "auto", "detail": "", "checked_at": "t"}
        studio_main.restart_idle_engine_seats = lambda: (3, 1)
        st = studio_main.api_llm_save(studio_main.LlmLauncherBody(
            api_key=key, base_url="https://x/", model="auto"))
        self.assertEqual(st["restarted"], 3)
        self.assertEqual(st["busy"], 1)
        ok_audits = [(a, k) for a, k in self.audit_calls if a and a[0] == "llm.save_ok"]
        self.assertEqual(len(ok_audits), 1)
        d = ok_audits[0][1]["detail"]
        self.assertEqual(set(d), {"model", "base_url", "key_len", "ok"})
        self.assertEqual(d["key_len"], len(key))
        self.assertNotIn(key, json.dumps(self.audit_calls, ensure_ascii=False, default=str))

    def test_post_llm_not_ready_no_restart(self):
        studio_main.sec.state = lambda: "unlocked"
        studio_main.llm_launcher.save = lambda k, b, m: None
        studio_main.llm_launcher.status = lambda: {"state": "error", "ready": False,
                                                   "source": "launcher", "base_url": "https://x",
                                                   "model": "auto", "detail": "密钥不对",
                                                   "checked_at": "t"}
        restarted = []
        studio_main.restart_idle_engine_seats = lambda: restarted.append(1) or (0, 0)
        st = studio_main.api_llm_save(studio_main.LlmLauncherBody(
            api_key="sk-x", base_url="https://x", model="auto"))
        self.assertEqual(st["restarted"], 0)
        self.assertEqual(restarted, [], "未亮灯不得重启席位")

    def test_post_llm_env_source_no_restart(self):
        studio_main.sec.state = lambda: "unlocked"
        studio_main.llm_launcher.save = lambda k, b, m: None
        studio_main.llm_launcher.status = lambda: {"state": "ready", "ready": True,
                                                   "source": "env", "base_url": "https://x",
                                                   "model": "auto", "detail": "", "checked_at": ""}
        restarted = []
        studio_main.restart_idle_engine_seats = lambda: restarted.append(1) or (0, 0)
        st = studio_main.api_llm_save(studio_main.LlmLauncherBody(
            api_key="sk-x", base_url="https://x", model="auto"))
        self.assertEqual(st["restarted"], 0)
        self.assertEqual(restarted, [], "环境来源不触发重启")

    def test_post_llm_test_returns_probe_plus_status(self):
        studio_main.llm_launcher.probe = lambda: {"ok": True, "reason": "",
                                                  "http_status": 200, "models_ok": []}
        studio_main.llm_launcher.status = lambda: {"state": "ready", "ready": True,
                                                   "source": "launcher", "base_url": "https://x",
                                                   "model": "auto", "detail": "", "checked_at": "t"}
        r = studio_main.api_llm_test()
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"]["state"], "ready")


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestTaoEngineReady(unittest.TestCase):
    """tao_engine_ready（UX20-2b1 改名）两分支：引擎可执行 且 llm_ready."""

    def setUp(self):
        self._orig_status = studio_main.llm_launcher.status
        self.addCleanup(setattr, studio_main.llm_launcher, "status", self._orig_status)

    def _run(self, ready, executable):
        studio_main.llm_launcher.status = lambda: {
            "state": "ready" if ready else "unconfigured", "ready": ready,
            "source": "launcher", "base_url": "", "model": "", "detail": "", "checked_at": ""}
        with mock.patch("os.access", return_value=executable):
            return studio_main.tao_engine_ready()

    def test_ready_and_executable(self):
        self.assertTrue(self._run(True, True))

    def test_not_ready(self):
        self.assertFalse(self._run(False, True))

    def test_engine_missing(self):
        self.assertFalse(self._run(True, False))


@unittest.skipUnless(sys_fastapi, "需要 fastapi（宿主跑不了属预期，容器内全跑）")
class TestRestartIdleClaudeSeats(unittest.TestCase):
    """亮灯重启空闲席位：只动 claude＋idle；忙碌的与纯终端席跳过；回数正确."""

    def _run(self, panes):
        launched = []

        async def fake_launch(pane_id, force_engine=None):
            launched.append(pane_id)
            return {"ok": True}

        patches = [
            mock.patch.object(studio_main, "get_snapshot", return_value={}),
            mock.patch.object(studio_main, "norm_snapshot", return_value={
                "panes": panes, "workspaces": [], "tabs": []}),
            mock.patch.object(studio_main, "_launch", fake_launch),
            mock.patch.object(studio_main, "audit", lambda *a, **k: None),
            mock.patch.object(studio_main, "_agent_panes", lambda: {p["pane_id"] for p in panes}),
            # UX20-2b1 口径：重启后的回席核对只认实时前台 tao——桩给 P1/P4 明确 tao，
            # 第一轮就算回来（否则无 herdr 的宿主环境会白等超时、再重启一遍）
            mock.patch.object(studio_main, "pane_fg_engine",
                              lambda pid: "tao" if pid in ("P1", "P4") else ""),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        restarted, busy, _failed = studio_main.restart_idle_engine_seats()
        return restarted, busy, launched

    def test_only_claude_idle_relaunched(self):
        panes = [
            {"pane_id": "P1", "engine": "claude", "agent_status": "idle"},
            {"pane_id": "P2", "engine": "claude", "agent_status": "working"},
            {"pane_id": "P3", "engine": "stopped", "agent_status": "idle"},   # 纯终端席
            {"pane_id": "P4", "engine": "claude", "agent_status": "idle"},
            {"pane_id": "P5", "engine": "", "agent_status": "idle"},
        ]
        restarted, busy, launched = self._run(panes)
        self.assertEqual((restarted, busy), (2, 1))
        self.assertEqual(sorted(launched), ["P1", "P4"])

    def test_all_busy(self):
        panes = [{"pane_id": f"P{i}", "engine": "claude", "agent_status": "working"}
                 for i in range(3)]
        restarted, busy, launched = self._run(panes)
        self.assertEqual((restarted, busy), (0, 3))
        self.assertEqual(launched, [])

    def test_empty_snapshot(self):
        restarted, busy, launched = self._run([])
        self.assertEqual((restarted, busy, launched), (0, 0, []))


# ---------------------------------------------------------------- 遥测回退（顺手项）

class TestTelemetryFallback(unittest.TestCase):
    """telemetry._credentials：环境里没有时回退 llm_launcher.current_creds()."""

    @classmethod
    def setUpClass(cls):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from backend import telemetry
        cls.tm = telemetry

    def test_env_present_wins(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "envtok",
                                          "ANTHROPIC_BASE_URL": "https://env.example/"}):
            with mock.patch.object(self.tm.llm_launcher, "current_creds",
                                   side_effect=self.fail):  # 环境在就不得问启动器
                base, tok = self.tm._credentials()
        self.assertEqual((base, tok), ("https://env.example", "envtok"))

    def test_env_absent_falls_back(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "",
                                          "ANTHROPIC_BASE_URL": ""}):
            with mock.patch.object(self.tm.llm_launcher, "current_creds",
                                   return_value=("https://api.example.com", "sk-launcher")):
                base, tok = self.tm._credentials()
        self.assertEqual((base, tok), ("https://api.example.com", "sk-launcher"))

    def test_both_absent_empty(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "",
                                          "ANTHROPIC_BASE_URL": ""}):
            with mock.patch.object(self.tm.llm_launcher, "current_creds",
                                   return_value=("", "")):
                base, tok = self.tm._credentials()
        self.assertEqual((base, tok), ("", ""))


if __name__ == "__main__":
    unittest.main()
