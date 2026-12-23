#!/usr/bin/env python3
"""v0.25.0 单测·第 42 班：初始化向导与伙伴页用到的后端口径（README 四十.4.4～4.6、4.8、四十.10 第 6 条）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——APP_DIR 指到临时目录，直接调函数与路由函数。

跑法（容器内）：python3 tests/test_v0250_ui_onboard.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(ROOT))

from backend import ui_config as uic  # noqa: E402
from backend import main as studio_main  # noqa: E402

PACKS = [{"id": "electric-mascot"}, {"id": "ntd-default"}]


def good(**kw):
    d = {"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "electric-mascot",
         "partners": [{"role": "cap1"}, {"role": "solo1", "name": "哈罗", "face": 2}], "features": []}
    d.update(kw)
    return d


class _Req:
    def __init__(self, body):
        self._b = body

    async def body(self):
        return self._b


class _Base(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        self._packs = studio_main.pk.list_packs
        studio_main.pk.list_packs = lambda: PACKS

    def tearDown(self):
        studio_main.pk.list_packs = self._packs
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()


def _lum(hexcolor: str) -> float:
    h = hexcolor.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]

    def f(v):
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])


def _contrast(a: str, b: str) -> float:
    x, y = _lum(a), _lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


class TestAtLeastOne(_Base):
    def test_empty_list_refused(self):
        with self.assertRaises(uic.ConfigError) as cm:
            uic.validate(good(partners=[]), PACKS)
        self.assertIn("至少留一位伙伴", str(cm.exception))

    def test_api_refuses_and_writes_nothing(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_ui_config_put(_Req(json.dumps(good(partners=[])).encode())))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("至少留一位伙伴", cm.exception.detail)
        self.assertFalse(uic.path().exists())
        self.assertFalse(studio_main.api_ui_config_get()["initialized"])

    def test_file_with_no_partner_falls_back_to_wizard(self):
        # 存档里一位伙伴都没有（旧版手改过）→ 当读不懂：回默认值并标 initialized=False，由向导接手；坏文件原样留着
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text(json.dumps(good(partners=[]), ensure_ascii=False), encoding="utf-8")
        cfg = uic.load(["electric-mascot"])
        self.assertFalse(cfg["initialized"])
        self.assertIn("至少留一位伙伴", cfg.get("load_error", ""))
        self.assertEqual([p["role"] for p in cfg["partners"]], list(uic.DEFAULT_PARTNER_ROLES))
        self.assertIn('"partners": []', uic.path().read_text(encoding="utf-8"))


class TestPartnerFields(_Base):
    def test_blank_name_means_default(self):
        for blank in ("", "   ", "\t\n"):
            self.assertEqual(uic.validate(good(partners=[{"role": "cap1", "name": blank}]), PACKS)["partners"], [{"role": "cap1"}])
        self.assertEqual(uic.validate(good(partners=[{"role": " cap1 ", "name": " 小电 "}]), PACKS)["partners"],
                         [{"role": "cap1", "name": "小电"}])

    def test_name_length_40_ok_41_bad(self):
        self.assertEqual(uic.validate(good(partners=[{"role": "cap1", "name": "名" * 40}]), PACKS)["partners"][0]["name"], "名" * 40)
        with self.assertRaises(uic.ConfigError):
            uic.validate(good(partners=[{"role": "cap1", "name": "名" * 41}]), PACKS)

    def test_face_range(self):
        for ok in (0, 2, 15):
            self.assertEqual(uic.validate(good(partners=[{"role": "cap1", "face": ok}]), PACKS)["partners"][0]["face"], ok)
        for bad in (-1, 16, True, "2", 1.5):
            with self.assertRaises(uic.ConfigError):
                uic.validate(good(partners=[{"role": "cap1", "face": bad}]), PACKS)
        self.assertEqual(uic.validate(good(partners=[{"role": "cap1", "face": ""}]), PACKS)["partners"], [{"role": "cap1"}])

    def test_avatar_rules(self):
        png = "data:image/png;base64,iVBORw0KGgo="
        self.assertEqual(uic.validate(good(partners=[{"role": "cap1", "avatar": png}]), PACKS)["partners"][0]["avatar"], png)
        for bad in ("https://x/a.png", "data:text/html;base64,AAAA", "/packs/x/a.svg", 5, "data:image/" + "A" * (uic.MAX_AVATAR_CHARS - 9)):
            with self.assertRaises(uic.ConfigError):
                uic.validate(good(partners=[{"role": "cap1", "avatar": bad}]), PACKS)
        big = "data:image/png;base64," + "A" * (uic.MAX_AVATAR_CHARS - 22)
        self.assertEqual(len(uic.validate(good(partners=[{"role": "cap1", "avatar": big}]), PACKS)["partners"][0]["avatar"]), uic.MAX_AVATAR_CHARS)

    def test_upload_wins_over_face_and_roundtrips(self):
        # 同时写了上传图和头像序号两样都留着（页面上传时会清掉序号）；存盘再读回一字不差
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
        cfg = uic.validate(good(partners=[{"role": "solo1", "name": "修修", "face": 3, "avatar": png}]), PACKS)
        self.assertEqual(cfg["partners"][0], {"role": "solo1", "name": "修修", "face": 3, "avatar": png})
        self.assertEqual(uic.save(cfg, PACKS)["partners"][0], cfg["partners"][0])
        self.assertEqual(uic.load(PACKS)["partners"][0], cfg["partners"][0])
        self.assertTrue(uic.load(PACKS)["initialized"])


class TestPackContrast(unittest.TestCase):
    """产品自带的皮肤包（现为七套）的正文与次要文字，对页面三种底色（页面、面板、卡片）的对比度都要 ≥ 4.5:1（README 四十.4.8）."""

    def test_text_and_muted_contrast(self):
        packs = sorted((ROOT / "packs").glob("*/pack.json"))
        self.assertEqual([p.parent.name for p in packs],
                           ["electric-mascot", "ntd-default", "sanguo", "shanhaijing", "tao-clean", "tao-fengshen", "tao-moe"])
        for pj in packs:
            theme = json.loads(pj.read_text(encoding="utf-8"))["theme"]
            for fg in ("--text", "--muted"):
                for bg in ("--bg", "--panel", "--panel-2"):
                    ratio = _contrast(theme[fg], theme[bg])
                    self.assertGreaterEqual(round(ratio, 2), 4.5, "%s %s 对 %s＝%.2f" % (pj.parent.name, fg, bg, ratio))

    def test_default_is_mascot(self):
        ids = [json.loads(p.read_text(encoding="utf-8"))["id"] for p in sorted((ROOT / "packs").glob("*/pack.json"))]
        self.assertIn(uic.DEFAULT_THEME, ids)
        self.assertEqual(uic.default_config(ids)["theme"], "electric-mascot")


if __name__ == "__main__":
    unittest.main(verbosity=2)
