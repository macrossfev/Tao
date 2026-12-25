#!/usr/bin/env python3
"""v0.25.0 单测·第 41 班：界面配置的存取、校验与两个接口（README 四十.5）.

纪律（同 test_v014_api）：不发 HTTP、不碰真实数据目录——APP_DIR 指到临时目录，直接调函数与路由函数。

跑法（容器内）：python3 tests/test_v0250_ui_config.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import ui_config as uic  # noqa: E402
from backend import main as studio_main  # noqa: E402

PACKS = [{"id": "electric-mascot"}, {"id": "ntd-default"}]
IDS = [p["id"] for p in PACKS]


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


def good():
    return {"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "electric-mascot",
            "partners": [{"role": "cap1"}, {"role": "solo1", "name": "哈罗", "face": 2}], "features": ["mount", "nope"]}


class TestDefault(_Base):
    def test_default_shape(self):
        cfg = uic.load(IDS)
        self.assertFalse(cfg["initialized"])
        self.assertEqual(cfg["mode"], "simple")
        self.assertEqual(cfg["theme"], "electric-mascot")
        self.assertEqual([p["role"] for p in cfg["partners"]], list(uic.DEFAULT_PARTNER_ROLES))
        self.assertEqual(cfg["features"], [])

    def test_default_theme_falls_back(self):
        self.assertEqual(uic.default_config(["ntd-default"])["theme"], "ntd-default")
        self.assertEqual(uic.default_config([])["theme"], "")

    def test_thirteen_features(self):
        # 第 47 班甲后半（README 四十.20 B1）：撤「发送前清屏」「快捷指令按钮」两个开关，13 项 → 11 项
        self.assertEqual(len(uic.FEATURES), 11)
        self.assertEqual(sorted(g for _, g in uic.FEATURES.values()), ["团队与进阶"] * 6 + ["对话"] * 3 + ["文件与电脑"] * 2)


class TestSaveLoad(_Base):
    def test_roundtrip_and_perms(self):
        uic.save(good(), IDS)
        p = uic.path()
        self.assertTrue(p.exists())
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        cfg = uic.load(IDS)
        self.assertTrue(cfg["initialized"])
        self.assertEqual(cfg["features"], ["mount"])          # 不认识的功能项丢掉
        self.assertEqual(cfg["partners"][1], {"role": "solo1", "name": "哈罗", "face": 2})
        text = p.read_text(encoding="utf-8")
        for word in ("api_key", "base_url", "passphrase", "password"):
            self.assertNotIn(word, text)

    def test_legacy_role_keys_map_on_load(self):
        # 读兼容（README 四十四.3；补做班）：老配置文件里的旧角色键，读档认成对应新键
        old_partners = [{"role": k} for k in uic.LEGACY_ROLE_KEYS]
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text(json.dumps(dict(good(), partners=old_partners), ensure_ascii=False),
                              encoding="utf-8")
        got = uic.load(IDS)
        self.assertTrue(got["initialized"])
        self.assertEqual([p["role"] for p in got["partners"]], list(uic.LEGACY_ROLE_KEYS.values()))

    def test_legacy_role_keys_map_on_save(self):
        # 读兼容（README 四十四.3；补做班）：带旧角色键的配置走保存，落盘只剩新键
        old_partners = [{"role": k} for k in uic.LEGACY_ROLE_KEYS]
        uic.save(dict(good(), partners=old_partners), IDS)
        text = uic.path().read_text(encoding="utf-8")
        got = json.loads(text)
        self.assertEqual([p["role"] for p in got["partners"]], list(uic.LEGACY_ROLE_KEYS.values()))
        for k in uic.LEGACY_ROLE_KEYS:
            self.assertNotIn('"%s"' % k, text)

    def test_no_secret_keys_accepted(self):
        cfg = dict(good(), api_key="sk-x", base_url="https://x", passphrase="p")
        uic.save(cfg, IDS)
        text = uic.path().read_text(encoding="utf-8")
        self.assertNotIn("sk-x", text)
        self.assertNotIn("https://x", text)

    def test_corrupt_file_kept_and_reported(self):
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text("{not json", encoding="utf-8")
        cfg = uic.load(IDS)
        self.assertFalse(cfg["initialized"])
        self.assertTrue(cfg.get("load_error"))
        self.assertEqual(uic.path().read_text(encoding="utf-8"), "{not json")

    def test_no_temp_left(self):
        uic.save(good(), IDS)
        self.assertEqual([x.name for x in uic.path().parent.iterdir()], ["ui-config.json"])


class TestValidate(_Base):
    def _bad(self, data, word):
        with self.assertRaises(uic.ConfigError) as cm:
            uic.validate(data, IDS)
        self.assertIn(word, str(cm.exception))

    def test_errors(self):
        k = uic.KIND
        self._bad(None, "不是这个工作台的配置文件")
        self._bad({"kind": "x", "schema": 1}, "不是这个工作台的配置文件")
        self._bad({"kind": k, "schema": 2}, "版本（2）")
        self._bad(dict(good(), theme="neon"), "主题「neon」")
        self._bad(dict(good(), theme=5), "主题")
        self._bad(dict(good(), mode="x"), "简洁」或「专业")
        self._bad(dict(good(), partners="all"), "伙伴清单读不懂")
        self._bad(dict(good(), partners=[{"id": "cap1"}]), "伙伴清单读不懂")
        self._bad(dict(good(), partners=[{"role": "cap1", "avatar": "https://x/a.png"}]), "伙伴清单读不懂")
        self._bad(dict(good(), partners=[{"role": "cap1", "face": 99}]), "伙伴清单读不懂")
        self._bad(dict(good(), partners=[{"role": "cap1", "name": "很" * 41}]), "伙伴清单读不懂")
        self._bad(dict(good(), features="mount"), "功能清单读不懂")

    def test_dedup_and_empty_name(self):
        cfg = uic.validate(dict(good(), partners=[{"role": "cap1", "name": ""}, {"role": "cap1"}]), PACKS)
        self.assertEqual(cfg["partners"], [{"role": "cap1"}])


class TestApi(_Base):
    def test_get_then_put(self):
        self.assertFalse(studio_main.api_ui_config_get()["initialized"])
        out = asyncio.run(studio_main.api_ui_config_put(_Req(json.dumps(good()).encode())))
        self.assertEqual(out["features"], ["mount"])
        self.assertTrue(studio_main.api_ui_config_get()["initialized"])

    def test_put_bad_json_400(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_ui_config_put(_Req(b"{nope")))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("JSON", cm.exception.detail)
        self.assertFalse(uic.path().exists())

    def test_put_invalid_400_with_reason(self):
        body = json.dumps({"kind": "x", "schema": 1}).encode()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_ui_config_put(_Req(body)))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("配置文件", cm.exception.detail)

    def test_put_too_big_413(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_ui_config_put(_Req(b"x" * (uic.MAX_BYTES + 1))))
        self.assertEqual(cm.exception.status_code, 413)


class TestFrontendSource(unittest.TestCase):
    """前端：简洁模式的挂钩都在（行为另由 e2e_ui_simple.py 在开发实例上量）."""

    def test_markup(self):
        html = (BACKEND.parent / "frontend" / "index.html").read_text(encoding="utf-8")
        for i in ("ui-ai-pill", "ui-tools-btn", "ui-settings-btn", "ui-tools-menu", "ui-more-btn", "ui-more-menu",
                  "ui-settings", "ui-ai-slot", "ui-feature-list"):
            self.assertIn('id="%s"' % i, html)
        self.assertEqual(html.count("data-ui-tab="), 5)   # 第 42 班加了「伙伴」页

    def test_app_js_hooks(self):
        js = (BACKEND.parent / "frontend" / "app.js").read_text(encoding="utf-8")
        for s in ("function applyUi()", "function renderRail()", "function uiBind()", "function uiPickPack(saved)",
                  "'/api/ui-config'", "data-feat-", "return uiReady().then(function () {", "      applyUi();"):
            self.assertIn(s, js)
        # 旧写法退役：挑皮肤包不再写死 ntd-default，改由 uiPickPack 按「配置里的主题」挑
        self.assertNotIn("p.id === saved; }) ||\n        S.packs.find", js)

    def test_extra_css_hook_and_new_packs(self):
        """装观感包班（README 四十.27）：applyPack 挂随包增强样式；三国、山海经两套包目录齐、pack.json 过后端校验."""
        js = (BACKEND.parent / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("pack.extra_css", js)
        self.assertIn("pack-extra-css", js)
        from backend import packs as pk
        for pid in ("sanguo", "shanhaijing"):
            d = BACKEND.parent / "packs" / pid
            data = json.loads((d / "pack.json").read_text(encoding="utf-8"))
            self.assertEqual(data["id"], pid)
            self.assertEqual(pk._validate(data, d / "pack.json"), [])
            self.assertEqual(data["extra_css"], "/packs/%s/extra.css" % pid)
            self.assertTrue((d / "extra.css").is_file())
            self.assertEqual(sorted(p.name for p in (d / "assets").glob("*.png")),
                             ["captain.png", "footman.png", "resident.png", "solo.png", "vnc.png", "wiki.png"])
            self.assertFalse((d / "theme.json").exists())
            self.assertFalse((d / "身份卡.md").exists())

    def test_css_modes(self):
        css = (BACKEND.parent / "frontend" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('body[data-mode="simple"]:not([data-feat-terminal]) > header #view-switch', css)
        self.assertIn('body[data-mode="pro"] > header #ui-ai-pill', css)
        self.assertEqual(css.count(":not([data-feat-"), 9)   # 第 47 班 B1：撤两个开关，11 → 9


class TestShift42FrontendSource(unittest.TestCase):
    """前端静态断言·第 42 班：向导、伙伴页与头像的标记与要害写法都在（行为另由 e2e_ui_onboard.py、e2e_ui_floor.py 在开发实例上量）."""

    def _read(self, name):
        return (BACKEND.parent / "frontend" / name).read_text(encoding="utf-8")

    def test_markup(self):
        html = self._read("index.html")
        for i in ("ui-wizard", "ui-wz-title", "ui-wz-body", "ui-wizard-again", "ui-avatar-file", "ui-partner-list"):
            self.assertIn('id="%s"' % i, html)
        self.assertIn('data-ui-tab="partners"', html)
        self.assertIn('data-ui-pane="partners"', html)
        self.assertEqual(html.count("data-wz-dst="), 4)                 # 四步
        self.assertIn('id="ui-avatar-file" accept="image/*"', html)     # 上传只收图片
        self.assertIn('id="ui-settings-title" tabindex="-1"', html)
        # 「重新走一遍新手引导」：按钮文字在页面里、绑定在 app.js 里（走完向导后从设置里的「伙伴」页重走）
        self.assertIn('<button id="ui-wizard-again" type="button" class="ui-btn sec">重新走一遍新手引导</button>', html)

        # 旧向导（v0.14 的 vault-setup-modal）在页面里还在，只是不再自动弹：入口只剩顶栏那一个按钮

    def test_old_wizard_has_one_entry(self):
        js = self._read("app.js")
        self.assertEqual(js.count("openVaultSetup"), 2)                 # 定义一处、顶栏按钮绑定一处；没有别处自动打开它
        self.assertIn("$('vault-setup-btn').onclick = openVaultSetup;", js)
        self.assertEqual(js.count("$('vault-setup-modal').hidden = false;"), 1)

    def test_app_js(self):
        js = self._read("app.js")
        for s in ("function openWizard(", "function wzShow(", "function wzFinish(", "function wzTestAi(", "function renderUiPartners(",
                  "function uiAvatarUrl(", "function uiTrapTab(", "function uiCopy(", "function uiTone(", "function uiLoadPackDetails(",
                  "256 / Math.max(", "data:image/", "toDataURL(", "至少留一位伙伴", "这张图片读不出来", "这不是图片文件", "密钥太短了",
                  "先随便逛逛", "稍后再说", "开始和第一位伙伴说第一句", "$('ui-wizard-again').onclick = function () { openWizard(true); };", "S.uiFresh", "data-ui-light",
                  "if (S.uiFresh) openWizard();", "type=\"password\"", "autocomplete=\"off\""):
            self.assertIn(s, js)
        # 密钥只在请求里走一次：发出前就清空输入框，配置里不出现密钥字段
        cut = js[js.index("function wzTestAi("):js.index("function wzTestAi(") + 2600]
        self.assertLess(cut.index("var keyEl = $('ui-wz-key'), key = keyEl.value.trim();"), cut.index("keyEl.value = '';"))   # 清的就是密钥输入框
        self.assertLess(cut.index("keyEl.value = '';"), cut.index("api('/api/llm'"))
        self.assertNotIn("api_key: S.ui", js)

    def test_css(self):
        css = self._read("styles.css")
        for s in ("body[data-ui-light]", ".ui-wz-art", "#ui-wizard", "var(--ui-ink)", "var(--ui-err)", ":focus-visible",
                  ".ui-pstrip", 'body[data-mode="simple"] #send-btn'):
            self.assertIn(s, css)


class TestShift44SimpleModeHidesDispatch(unittest.TestCase):
    """前端静态断言·第 44 班合班乙：简洁模式不出「📤 派给 footman」派单钮（队长席每条 AI
    回话下面那个，字号／可点目标／对比度都不过可用性底线——README 四十.4.1 定稿简洁模式
    不摆工单板那套，派单是专业功能；全量底线量尺在「队长席有了 AI 回话」的首页抓到）.
    行为由 e2e_ui_asks.py 的 D12 在一次性产品实例上量（简洁 0 个、专业 ≥1 个）."""

    def _read(self, name):
        return (BACKEND.parent / "frontend" / name).read_text(encoding="utf-8")

    def test_simple_mode_hides_dispatch_btn(self):
        css = self._read("styles.css")
        rule = 'body[data-mode="simple"] .dispatch-btn { display: none !important; }'
        self.assertEqual(css.count(rule), 1)   # 恰好一条，别处不再有第二份
        lines = [ln for ln in css.splitlines() if rule in ln]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].lstrip().startswith('body[data-mode="simple"] .dispatch-btn'),
                        "规则行必须生效（行首就是选择器），不是注释")   # 反向验证抓过：注释掉后子串仍在，count 抓不到

    def test_pro_mode_keeps_dispatch_and_control_intact(self):
        css = self._read("styles.css")
        bad = [ln for ln in css.splitlines()
               if ln.lstrip().startswith('body[data-mode="pro"]') and ".dispatch-btn" in ln]
        self.assertEqual(bad, [])   # 专业模式一条不藏（派单钮照旧出）
        js = self._read("app.js")
        self.assertIn('class="dispatch-btn" type="button">从回复新建工单', js)
        self.assertIn('!canOpenOrder() || S.woWeb.pane_id !== p.pane_id', js)
        self.assertIn('body[data-desk=multi] #chat-stream .dispatch-btn { display:inline-flex !important;', css)


class TestShift45InputRowNotWidenedByBox(unittest.TestCase):
    """前端静态断言·第 45 班合班乙：输入框不把自己自带的内容宽算进整行的最小宽度。回形针占了 54px 之后，
    390 宽开着「发送前清屏」时输入行把整页撑宽 27px（底线量尺「简洁首页·五个功能全开·390·不横向溢出」
    抓到，两套皮肤包都红）。行为由 e2e_ui_floor.py 在 390 宽上量（20 项全符合）。"""

    def _read(self, name):
        return (BACKEND.parent / "frontend" / name).read_text(encoding="utf-8")

    def test_prompt_input_width_zero_rule(self):
        css = self._read("styles.css")
        rule = "#prompt-input { width: 0; }"
        lines = [ln for ln in css.splitlines() if ln.lstrip().startswith(rule)]
        self.assertEqual(len(lines), 1, "恰好一行、行首就是选择器（规则生效，不是注释）")

    def test_no_other_width_on_prompt_input(self):
        css = self._read("styles.css")
        bad = [ln for ln in css.splitlines()
               if ln.lstrip().startswith("#prompt-input") and "width" in ln
               and not ln.lstrip().startswith("#prompt-input { width: 0; }")]
        self.assertEqual(bad, [], "别处不许再给 #prompt-input 写 width，免得把上面那条盖掉")


class TestShift45AttachSendKeepsAiGuard(unittest.TestCase):
    """前端静态断言·第 45 班合班乙（续做）：带附件的发送不许绕过「简洁模式下还没接入 AI 就拦下」那道闸。
    来由：线 U 新写的 sendInput 在打了字时自己直接调 sendPrompt，跳过了第 42 班那道闸——全量九把里向导量尺 W6
    「还没接入 AI 就发消息：拦下」没拦住，那句测试话真发了出去，对话量尺四项跟着红（README 四十.16.10 订正 9）。"""

    def _read(self, name):
        return (BACKEND.parent / "frontend" / name).read_text(encoding="utf-8")

    def test_typed_send_goes_through_guarded_send(self):
        js = self._read("app.js")
        self.assertEqual(js.count("S.uiAiNotReady = function () {"), 1, "那道闸要做成共用的一个函数（恰有一处定义）")
        block = js[js.index("var _ui45SendPrompt = sendPrompt"):]      # 第 45 班带附件的那一段
        send = block[block.index("sendInput = function () {"):]
        send = send[:send.index("\n  };")]                              # 只看这一个函数
        self.assertIn("var sent = _ui45SendInput();", send, "打了字的发送要照旧走原来的 sendInput（那道闸在里面）")
        self.assertNotIn("sendPrompt(text, $('clear-first').checked, ids);", send.split("if (S.uiAiNotReady")[0],
                         "打了字的分支里不许自己直接调 sendPrompt（那样就绕过了闸）")

    def test_only_attachments_send_is_guarded_too(self):
        js = self._read("app.js")
        self.assertEqual(js.count("if (S.uiAiNotReady && S.uiAiNotReady()) return;"), 1, "只有附件没打字的那条路也要过同一道闸")
        self.assertEqual(js.count("var hand = S.attachSending;"), 1, "附件号经 S.attachSending 递给 sendPrompt（恰一处接）")


class TestSource(unittest.TestCase):
    def test_main_wires(self):
        txt = (BACKEND / "main.py").read_text(encoding="utf-8")
        self.assertIn("from . import ui_config as uic", txt)
        self.assertIn('@app.get("/api/ui-config")', txt)
        self.assertIn('@app.put("/api/ui-config")', txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
