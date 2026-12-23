#!/usr/bin/env python3
"""第 47 班甲后半单测：简洁模式不列帮手席（README 四十.20）.

后端：validate() 丢帮手角色键的伙伴条目（footman／Footman／带空格都认）、只剩帮手的读档
回默认四位且不算坏档、只剩帮手的保存照旧报「至少留一位伙伴」、老配置的 quick／clearFirst
读出来被丢、partner_seats() 配置带 footman 与回落两条路都不含帮手、帮手的对话不列进「我的对话」。

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——APP_DIR 指临时目录、
会话根目录（transcript.PROJECTS）指临时目录、快照用假数据替身，直接调函数与路由函数。

跑法（容器内）：python3 tests/test_v0260_helper_partners.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversations as cv  # noqa: E402
from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402
from backend import ui_config as uic  # noqa: E402

PACKS = [{"id": "electric-mascot"}, {"id": "ntd-default"}]
IDS = [p["id"] for p in PACKS]

S1, S_FT = (  # 会话号（假 uuid）：S1＝队长席的、S_FT＝帮手席的
    "11111111-1111-1111-1111-111111111111",
    "33333333-3333-3333-3333-333333333333",
)
TS = "2026-12-10T03:00:00Z"

SEATS = {
    "cap1/cap1": {"role_type": "captain", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "cap1/footman1": {"role_type": "footman", "engine": "claude", "model": "m", "effort": "max",
                        "permission_mode": "acceptEdits", "cwd": "/share/cap1"},
    "solo1/solo1": {"role_type": "solo", "engine": "claude", "model": "m", "effort": "high",
                  "permission_mode": "acceptEdits", "cwd": "/share/solo1"},
    "Resident/wiki": {"role_type": "resident", "engine": "claude", "model": "m", "effort": "high",
                      "permission_mode": "acceptEdits", "cwd": "/share/resident"},
    "Resident/vnc": {"role_type": "resident", "engine": "claude", "model": "m", "effort": "high",
                     "permission_mode": "acceptEdits", "cwd": "/share/resident"},
}

PANES = [
    {"pane_id": "w1:p2", "seat_key": "cap1/cap1", "label": "cap1", "ws_label": "cap1",
     "agent_session_value": "", "agent_status": "idle", "role_type": "captain", "cwd": ""},
    {"pane_id": "w1:p3", "seat_key": "cap1/footman1", "label": "footman1", "ws_label": "cap1",
     "agent_session_value": "", "agent_status": "idle", "role_type": "footman", "cwd": ""},
    {"pane_id": "w2:p2", "seat_key": "solo1/solo1", "label": "solo1", "ws_label": "solo1",
     "agent_session_value": "", "agent_status": "idle", "role_type": "solo", "cwd": ""},
    {"pane_id": "w3:p2", "seat_key": "Resident/wiki", "label": "wiki", "ws_label": "Resident",
     "agent_session_value": "", "agent_status": "idle", "role_type": "resident", "cwd": ""},
    {"pane_id": "w3:p3", "seat_key": "Resident/vnc", "label": "vnc", "ws_label": "Resident",
     "agent_session_value": "", "agent_status": "idle", "role_type": "resident", "cwd": ""},
]


def good():
    return {"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "electric-mascot",
            "partners": [{"role": "cap1"}, {"role": "solo1", "name": "哈罗", "face": 2}], "features": []}


def _req(body):
    class _R:
        async def body(self):
            return body
    return _R()


class _Base(unittest.TestCase):
    """ui_config 用的底座：APP_DIR 指临时目录、皮肤包替身。"""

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

    def write_old_file(self, partners, features=None, mode="simple"):
        """直接写一份配置文件（绕过 save 的校验＝模拟旧版本写下的存档）。"""
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text(json.dumps(
            {"kind": uic.KIND, "schema": 1, "mode": mode, "theme": "electric-mascot",
             "partners": partners, "features": features or []}, ensure_ascii=False), encoding="utf-8")


class TestValidateDropsHelpers(_Base):
    """validate()：帮手角色键的条目直接丢（A7；A0 的前缀判法）。"""

    def test_helper_role_writings_dropped(self):
        # 三种写法：小写原样、大写开头、带首尾空格＋尾缀——都按「去空格、小写、footman 开头」认
        cfg = uic.validate(dict(good(), partners=[
            {"role": "cap1"}, {"role": "footman"}, {"role": "Footman"}, {"role": "  footman1  "},
        ]), IDS)
        self.assertEqual([p["role"] for p in cfg["partners"]], ["cap1"])

    def test_non_helper_with_footman_inside_kept(self):
        # 不是以 footman 开头的角色键不丢（前缀判法，不是包含判法）
        cfg = uic.validate(dict(good(), partners=[{"role": "cap1"}, {"role": "footband"}]), IDS)
        self.assertEqual([p["role"] for p in cfg["partners"]], ["cap1", "footband"])

    def test_dedup_after_drop(self):
        # 丢完再照旧去重
        cfg = uic.validate(dict(good(), partners=[{"role": "cap1", "name": "改过"}, {"role": "cap1"},
                                                  {"role": "footman"}, {"role": "Footman"}]), IDS)
        self.assertEqual(cfg["partners"], [{"role": "cap1", "name": "改过"}])

    def test_broken_entry_still_raises(self):
        # 结构坏的照旧报错——不因为「要丢帮手」就把读不懂的条目也吞掉
        with self.assertRaises(uic.ConfigError):
            uic.validate(dict(good(), partners=[{"role": "cap1", "face": 99}]), IDS)


class TestHelpersOnlyLoadAndSave(_Base):
    """只剩帮手：读档回默认四位、initialized=True、无 load_error（A7）；保存与 PUT 照旧报「至少留一位伙伴」。"""

    def test_load_falls_back_to_default_four(self):
        self.write_old_file([{"role": "footman"}])
        cfg = uic.load(IDS)
        self.assertTrue(cfg["initialized"])
        self.assertNotIn("load_error", cfg)
        self.assertEqual([p["role"] for p in cfg["partners"]], list(uic.DEFAULT_PARTNER_ROLES))
        self.assertEqual(cfg["mode"], "simple")   # 其余字段照默认

    def test_save_helpers_only_raises(self):
        with self.assertRaises(uic.ConfigError) as cm:
            uic.save(dict(good(), partners=[{"role": "footman"}]), IDS)
        self.assertIn("至少留一位伙伴", str(cm.exception))
        self.assertFalse(uic.path().exists())   # 没写进去

    def test_put_helpers_only_400(self):
        body = json.dumps(dict(good(), partners=[{"role": "Footman"}])).encode()
        with self.assertRaises(studio_main.HTTPException) as cm:
            asyncio.run(studio_main.api_ui_config_put(_req(body)))
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("至少留一位伙伴", cm.exception.detail)

    def test_empty_partners_file_still_wizard(self):
        # 分界：文件里本来就没写伙伴（空清单）照旧算坏档走——initialized=False 进向导（test_v0250_ui_onboard 钉着）
        self.write_old_file([])
        cfg = uic.load(IDS)
        self.assertFalse(cfg["initialized"])
        self.assertTrue(cfg.get("load_error"))

    def test_corrupt_file_still_load_error(self):
        # 坏档的老口径不变：回默认、initialized=False、带 load_error
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text("{not json", encoding="utf-8")
        cfg = uic.load(IDS)
        self.assertFalse(cfg["initialized"])
        self.assertTrue(cfg.get("load_error"))


class TestOldFeaturesDropped(_Base):
    """老配置的 quick／clearFirst 读出来被丢（B1）。"""

    def test_old_file_features_dropped(self):
        self.write_old_file([{"role": "cap1"}], features=["quick", "clearFirst", "mount", "terminal"], mode="pro")
        cfg = uic.load(IDS)
        self.assertTrue(cfg["initialized"])
        self.assertNotIn("load_error", cfg)
        self.assertEqual(cfg["features"], ["mount", "terminal"])

    def test_save_rejects_unknown_feature_quietly(self):
        uic.save(dict(good(), features=["quick", "clearFirst", "mount"]), IDS)
        self.assertEqual(uic.load(IDS)["features"], ["mount"])


class _ConvBase(unittest.TestCase):
    """partner_seats／list_items 用的底座：临时 APP_DIR＋会话根＋席位存档＋快照替身（照 test_v0250_conversations）。"""

    def setUp(self):
        self._old_app = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name
        self._old_projects = tr.PROJECTS
        tr.PROJECTS = Path(self._tmp.name) / "projects"
        tr.PROJECTS.mkdir()
        self._old_seats_path = studio_main.SEATS_PATH
        studio_main.SEATS_PATH = Path(self._tmp.name) / "data" / "seats.json"
        studio_main.save_seats(json.loads(json.dumps(SEATS)))
        self._old_view = cv._snapshot_view
        self.snap = {"panes": json.loads(json.dumps(PANES))}
        cv._snapshot_view = lambda: self.snap

    def tearDown(self):
        cv._snapshot_view = self._old_view
        tr.PROJECTS = self._old_projects
        studio_main.SEATS_PATH = self._old_seats_path
        if self._old_app is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old_app
        self._tmp.cleanup()

    def write_old_config(self, partners):
        _Base.write_old_file(self, partners)

    def write_session(self, sid, group, text="第一句话"):
        d = tr.PROJECTS / group.replace("/", "-")
        d.mkdir(parents=True, exist_ok=True)
        rec_user = json.dumps({"type": "user", "timestamp": TS, "message": {"content": text}}, ensure_ascii=False)
        rec_asst = json.dumps({"type": "assistant", "timestamp": TS,
                               "message": {"content": [{"type": "text", "text": "好的。"}]}}, ensure_ascii=False)
        f = d / f"{sid}.jsonl"
        f.write_text("\n".join([rec_user, rec_asst]) + "\n", encoding="utf-8")
        return f


class TestPartnerSeatsSkipHelpers(_ConvBase):
    """partner_seats() 两条路都不含帮手（A7）。"""

    def test_config_carrying_helper_lists_no_helper(self):
        # 路一：老配置文件里带过 footman 伙伴（load 丢掉它；席位层再兜一道）
        self.write_old_config([{"role": "cap1"}, {"role": "solo1"}, {"role": "wiki"}, {"role": "vnc"},
                               {"role": "footman"}])
        parts = cv.partner_seats()
        roles = [p["role"] for p in parts]
        self.assertNotIn("footman", roles)
        self.assertEqual(sorted(roles), ["cap1", "solo1", "vnc", "wiki"])

    def test_fallback_skips_helper(self):
        # 路二：一个都对不上 → 回落；回落的清单里也没有帮手
        self.write_old_config([{"role": "no-such-role"}])
        parts = cv.partner_seats()
        roles = [p["role"] for p in parts]
        self.assertNotIn("footman", roles)
        self.assertEqual(sorted(roles), ["cap1", "solo1", "vnc", "wiki"])
        self.assertEqual([p["label"] for p in parts], ["cap1/cap1", "solo1/solo1", "Resident/wiki", "Resident/vnc"])


class TestHelperConversationsNotListed(_ConvBase):
    """配置带过 footman 时，帮手的对话不列进「我的对话」（A7 的连带）。"""

    def test_helper_session_not_listed(self):
        self.write_old_config([{"role": "cap1"}, {"role": "solo1"}, {"role": "wiki"}, {"role": "vnc"},
                               {"role": "footman"}])
        self.write_session(S1, "/share/cap1")
        self.write_session(S_FT, "/share/cap1")
        cv.note_session("w1:p2", "cap1/cap1", S1)
        cv.note_session("w1:p3", "cap1/footman1", S_FT)
        out = cv.list_items(persist=False)["items"]
        sids = [it["session_id"] for it in out]
        self.assertIn(S1, sids)
        self.assertNotIn(S_FT, sids)
        self.assertNotIn("footman", [it["seat"]["role"] for it in out])


class TestFrontendSource(_Base):
    """前端静态断言：A1／A3／A5／A6 与 B1～B3 落在源码里（行为另由 e2e_ui_partners.py 在产品实例上量）."""

    def _read(self, name):
        return (BACKEND.parent / "frontend" / name).read_text(encoding="utf-8")

    def test_a_group_helper_entries_gone(self):
        js = self._read("app.js")
        # A1 uiRoles 循环里除 shell 外再跳过帮手席；A2 uiSeatsOf 同样跳；A3 uiPartnerSeats 第一道筛滤帮手
        self.assertIn("if (p.role_type === 'shell' || p.role_type === 'footman') return;", js)
        self.assertIn("p.role_type !== 'shell' && p.role_type !== 'footman' && uiRk(roleKeyOf(p.label)) === k;", js)
        self.assertIn("return (p.role_type !== 'shell' || uiFeatOn('terminal')) && p.role_type !== 'footman';", js)
        # A4 wzFinish：角色键是帮手的旧条目不留
        self.assertIn("roles.indexOf(uiRk(c.role)) < 0 && !uiRoleIsHelper(c.role)", js)
        self.assertIn("function uiRoleIsHelper(k) { return uiRk(k).indexOf('footman') === 0; }", js)

    def test_a5_palette_skip_helper_in_simple(self):
        js = self._read("app.js")
        self.assertIn("if (simpleHere && p.role_type === 'footman') return;", js)

    def test_a6_select_pane_redirect(self):
        js = self._read("app.js")
        self.assertIn("var _ui47SelectPane = selectPane;", js)
        self.assertIn("if (hit && hit.role_type === 'footman') {", js)
        self.assertIn("toast('帮手席在简洁模式里不单独对话，想找它请切到专业模式')", js)

    def test_b1_two_switches_gone(self):
        js = self._read("app.js")
        self.assertNotIn("{ id: 'clearFirst'", js)
        self.assertNotIn("{ id: 'quick'", js)
        css = self._read("styles.css")
        self.assertNotIn(":not([data-feat-clearFirst])", css)
        self.assertNotIn(":not([data-feat-quick])", css)

    def test_b2_attach_both_modes(self):
        js = self._read("app.js")
        self.assertIn("return !!(co && !co.hidden);", js)              # uiDropEligible 不再看模式
        self.assertNotIn("传文件请在简洁模式里用", js)                # 拖拽被拦只剩一句
        self.assertNotIn("_ui45ApplyUi", js)                            # 「切专业模式清清单」那层整层去掉
        css = self._read("styles.css")
        self.assertNotIn('body[data-mode="pro"] #ui-attach-btn', css)  # 「专业模式藏回形针与清单」那条删掉
        self.assertIn("@media (max-width: 760px) {\n  .input-row { flex-wrap: wrap; }", css)   # B5 窄屏折行

    def test_b3_same_placeholder(self):
        js = self._read("app.js")
        self.assertIn("'给' + roleOf(p.label).display_name + '发消息，Enter 发送 / Shift+Enter 换行；输入 / 可选指令和技能'", js)
        self.assertNotIn("(uiSimple() && p) ? '给", js)   # 提示语不再按模式分叉


if __name__ == "__main__":
    unittest.main(verbosity=2)
