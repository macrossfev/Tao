#!/usr/bin/env python3
"""v0.26.0 AI 接入预设扩家单测（第 50 班；README 四十.33.2）。

U1  GET /api/llm 返回五家可直连＋两家灰卡：presets 长度 7、字段齐全、次序固定、
    presets[0] 仍为智谱（models＝PRESET_MODELS）、灰卡只有 openai／gemini 且带原因；
U2  save() 按接口地址匹配预设写 llm_auto_compact_window（未匹配清掉旧条目），
    claude_seat.sh 在非空时导出 CLAUDE_CODE_AUTO_COMPACT_WINDOW（引用走变量，
    不增 test_v0210 钉住的「vault resolve llm_」字面计数——那边钉住恰好两处）。

纪律（沿 test_v0210）：零真实保险箱（sec.resolve／ref_set／ref_delete 全打桩）、
零网络（urlopen 打桩）、不钉死版本号。
跑法（容器内或宿主）：python3 tests/test_v0260_ai_presets.py   （标准库 unittest）
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

SEAT_SH = ROOT / "scripts" / "tao_seat.sh"


def _load_module(path, name):
    """单文件加载（沿 test_v0210：显式 SourceFileLoader）."""
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_file_location(name, str(path), loader=loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_launcher():
    return _load_module(ROOT / "backend" / "llm_launcher.py", "ai_presets_launcher_under_test")


_OK_BODY = json.dumps({"content": [{"type": "text", "text": "好"}],
                       "usage": {"input_tokens": 1, "output_tokens": 1}})


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def getcode(self):
        return 200

    def read(self):
        return self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestAiPresetCatalog(unittest.TestCase):
    """预设表本体（launcher 模块直测）：五家可直连＋两灰卡、字段齐全、presets[0] 恒智谱."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_launcher()

    def test_presets_shape_and_order(self):
        ps = self.mod.PRESETS
        ids = [p["id"] for p in ps]
        self.assertEqual(ids, ["glm", "kimi", "deepseek", "minimax", "anthropic", "openai", "gemini"])
        self.assertEqual(ps[0]["base_url"], self.mod.PRESET_BASE_URL)
        self.assertEqual(ps[0]["models"], self.mod.PRESET_MODELS)
        self.assertEqual(ps[0]["auto_compact_window"], "512000")

    def test_fields_complete_and_grey_flags(self):
        need = {"id", "label", "desc", "base_url", "models", "key_url", "cn_direct",
                "pricing", "auto_compact_window", "disabled", "disabled_reason"}
        for p in self.mod.PRESETS:
            self.assertEqual(set(p.keys()), need, "字段齐全：%s" % p["id"])
            self.assertTrue(p["key_url"].startswith("https://"))
            self.assertTrue(p["base_url"].startswith("https://"))
        grey = []
        for p in self.mod.PRESETS:
            if p["disabled"]:
                grey.append(p["id"])
                self.assertIn("下一版开放", p["disabled_reason"])
        self.assertEqual(grey, ["openai", "gemini"])
        cn = []
        for p in self.mod.PRESETS:
            if p["cn_direct"]:
                cn.append(p["id"])
        self.assertEqual(cn, ["glm", "kimi", "deepseek", "minimax"])

    def test_acw_values_match_spec(self):
        got = {}
        for p in self.mod.PRESETS:
            got[p["id"]] = p["auto_compact_window"]
        want = {"glm": "512000", "kimi": "1000000", "deepseek": "786432",
                "minimax": "524288", "anthropic": "", "openai": "", "gemini": ""}
        self.assertEqual(got, want)

    def test_acw_for_base_matching(self):
        f = self.mod._acw_for_base
        self.assertEqual(f("https://open.bigmodel.cn/api/anthropic"), "512000")
        self.assertEqual(f("https://api.moonshot.cn/anthropic"), "1000000")
        self.assertEqual(f("https://api.deepseek.com/anthropic"), "786432")
        self.assertEqual(f("https://api.minimax.cn/anthropic/"), "524288")
        self.assertEqual(f("https://api.anthropic.com"), "")
        self.assertEqual(f("https://api.openai.com/v1"), "")
        self.assertEqual(f("https://my.example.com/api"), "")


try:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend import main as studio_main
    _HAS_FASTAPI = True
except Exception:
    studio_main = None
    _HAS_FASTAPI = False


class TestApiLlmPresets(unittest.TestCase):
    """U1：GET /api/llm 全量下发；presets[0] 智谱；灰卡带原因；回包不含密钥."""

    def setUp(self):
        if not _HAS_FASTAPI:
            self.skipTest("需要 fastapi（宿主跑不了属预期，容器内全跑）")
        self._orig_status = studio_main.llm_launcher.status
        self._orig_ensure = studio_main.llm_launcher.ensure_probe
        studio_main.llm_launcher.ensure_probe = lambda: None
        studio_main.llm_launcher.status = lambda: {"state": "ready", "ready": True, "source": "env",
                                                   "base_url": "https://e", "model": "auto",
                                                   "detail": "", "checked_at": ""}

    def tearDown(self):
        if not _HAS_FASTAPI:
            return
        studio_main.llm_launcher.status = self._orig_status
        studio_main.llm_launcher.ensure_probe = self._orig_ensure

    def test_presets_full_list_glm_first(self):
        st = studio_main.api_llm_status()
        ps = st["presets"]
        self.assertEqual(len(ps), 7)
        self.assertEqual(ps[0]["id"], "glm")
        self.assertEqual(ps[0]["models"], list(studio_main.llm_launcher.PRESET_MODELS))
        self.assertIn("智谱", ps[0]["label"])
        for p in ps:
            for k in ("id", "label", "desc", "base_url", "models", "key_url", "cn_direct",
                      "pricing", "auto_compact_window", "disabled", "disabled_reason"):
                self.assertIn(k, p, "字段齐全：%s 缺 %s" % (p.get("id"), k))
        grey = []
        for p in ps:
            if p["disabled"]:
                grey.append(p["id"])
        self.assertEqual(grey, ["openai", "gemini"])
        blob = json.dumps(st, ensure_ascii=False)
        # 预设带官方取密钥入口 key_url（如 …/api_keys），钝子串会误伤——断言收紧为字段级
        self.assertNotIn('"api_key":', blob)
        self.assertNotIn("sk-", blob)


class TestSaveAcw(unittest.TestCase):
    """U2 甲：save() 按接口地址匹配预设写 REF_ACW；未匹配清旧条目（resolve＋ref_delete）."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_launcher()

    def setUp(self):
        m = self.mod
        m._probe_result = None
        m._probing = False
        m._reg_cache = None
        self.ref_calls = []
        self.del_calls = []
        self._p1 = mock.patch.object(m.sec, "ref_set",
                                     side_effect=lambda name, value, note=None: self.ref_calls.append(
                                         {"name": name, "value": value, "note": note}))
        self._p2 = mock.patch.object(m.sec, "ref_delete",
                                     side_effect=lambda name: self.del_calls.append(name))
        self._p1.start()
        self._p2.start()
        self.addCleanup(self._p1.stop)
        self.addCleanup(self._p2.stop)
        self._env = mock.patch.dict(os.environ, {"ANTHROPIC_AUTH_TOKEN": "", "ANTHROPIC_BASE_URL": "",
                                                 "ANTHROPIC_MODEL": ""})
        self._env.start()
        self.addCleanup(self._env.stop)

    def _save(self, base, resolve_acw="absent"):
        def fake_resolve(name):
            if name == self.mod.REF_ACW:
                if resolve_acw == "absent":
                    raise self.mod.sec.SecretsError("not_found", "查无")
                return resolve_acw
            if name == self.mod.REF_BASE:
                return base
            if name == self.mod.REF_KEY:
                return "sk-test"
            return "auto"

        with mock.patch.object(self.mod.sec, "resolve", side_effect=fake_resolve):
            with mock.patch.object(self.mod, "urlopen",
                                   lambda req, timeout=None: _FakeResp(_OK_BODY)):
                return self.mod.save("sk-test", base, "auto")

    def test_matched_kimi_writes_acw(self):
        st = self._save("https://api.moonshot.cn/anthropic")
        names = []
        for c in self.ref_calls:
            names.append(c["name"])
        self.assertEqual(names[:3], [self.mod.REF_BASE, self.mod.REF_KEY, self.mod.REF_MODEL])
        self.assertEqual(names[3], self.mod.REF_ACW)
        self.assertEqual(self.ref_calls[-1]["value"], "1000000")
        self.assertEqual(self.ref_calls[-1]["note"], "首页启动器")
        self.assertTrue(st["ready"])

    def test_matched_glm_after_kimi(self):
        self._save("https://api.moonshot.cn/anthropic")
        del self.ref_calls[:]
        self._save("https://open.bigmodel.cn/api/anthropic")
        acw = []
        for c in self.ref_calls:
            if c["name"] == self.mod.REF_ACW:
                acw.append(c)
        self.assertEqual(len(acw), 1)
        self.assertEqual(acw[0]["value"], "512000")

    def test_unmatched_clears_old_entry(self):
        self._save("https://api.example.com", resolve_acw="786432")
        names = []
        for c in self.ref_calls:
            names.append(c["name"])
        self.assertEqual(names, [self.mod.REF_BASE, self.mod.REF_KEY, self.mod.REF_MODEL])
        self.assertEqual(self.del_calls, [self.mod.REF_ACW])

    def test_unmatched_absent_no_delete(self):
        self._save("https://api.example.com", resolve_acw="absent")
        self.assertEqual(self.del_calls, [])

    def test_disabled_preset_not_matched(self):
        self._save("https://api.openai.com/v1", resolve_acw="absent")
        names = []
        for c in self.ref_calls:
            names.append(c["name"])
        self.assertNotIn(self.mod.REF_ACW, names)

    def test_trailing_slash_still_matches(self):
        self._save("https://api.minimax.cn/anthropic/", resolve_acw="absent")
        acw = []
        for c in self.ref_calls:
            if c["name"] == self.mod.REF_ACW:
                acw.append(c)
        self.assertEqual(len(acw), 1)
        self.assertEqual(acw[0]["value"], "524288")


class TestSeatShAcwExport(unittest.TestCase):
    """U2 乙（UX20-2a 更名口径）：tao_seat.sh 非空时导出 TAO_AUTO_COMPACT_WINDOW（引用走变量）."""

    def setUp(self):
        self.src = SEAT_SH.read_text(encoding="utf-8")

    def test_acw_export_block(self):
        self.assertIn("llm_auto_compact_window", self.src)
        self.assertIn('if [ -n "$_llm_acw" ]', self.src)
        self.assertIn('export TAO_AUTO_COMPACT_WINDOW="$_llm_acw"', self.src)

    def test_vault_resolve_literal_count_unchanged(self):
        self.assertEqual(self.src.count("vault resolve llm_"), 2)
        self.assertEqual(self.src.count("vault resolve"), 3)
        i_acw = self.src.index('export TAO_AUTO_COMPACT_WINDOW="$_llm_acw"')
        i_exec = self.src.index("exec tao-agent")
        self.assertLess(i_acw, i_exec)


if __name__ == "__main__":
    unittest.main()
