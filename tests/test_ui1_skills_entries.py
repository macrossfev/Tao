#!/usr/bin/env python3
"""UI-1 班单测（2026-12-17）：技能货架入口收口——没有可管理的技能时不显示入口。

钉两件事：
A 后端那半（现状本来就这样，这里只钉住）：共享技能库与子代理目录都不在时——
  A1 backend/skills.py 的 scan_skills／agents_list 回空清单、sync_links 什么都不链；
  A2 GET /api/skills 的路由函数回空清单（skills 空、total 0、enabled 0、agents 空）、不报错；
  A3 单个开关接口回 404（没有技能可开可关）、不到记账那一步；
  A4 批量接口回「变更 0 项」、不落状态文件、不建软链。
B 前端那半（源码钉；页面上到底显不显示，另由真页面探针在真页面上量）：
  B1 loadSkills 拿到空清单（total 0）时调 hideSkillEntries，且排在改按钮文字之前；
  B2 hideSkillEntries 收掉三处入口——页头按钮与抽屉、「工具」菜单里的「技能」、设置「功能」页的「技能」开关——
     并摘掉页面标记 data-feat-skills、重算「工具 ▾」显不显示；
  B3 有技能时一切照旧：两张表里「技能」那一条都还在、页头按钮还在 index.html 里（各恰一次）、
     后端功能表仍认得 skills（老配置里存了的，读出来不丢）。

纪律：不发 HTTP、不碰真实数据目录——A 组把 backend/skills.py 里的路径指到临时目录，审计与快照打桩；B 组只读三份源码。
跑法（容器内）：python3 -I -B tests/test_ui1_skills_entries.py   （标准库 unittest；A 组要导入 backend.main，需 fastapi）
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # 包姿势：backend.main（同 uvicorn backend.main:app）

from backend import main as studio_main  # noqa: E402

sk = studio_main.sk
APP = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
UIC = (ROOT / "backend" / "ui_config.py").read_text(encoding="utf-8")


class ABackendEmptyWhenDirsMissing(unittest.TestCase):
    """共享技能库与子代理目录都不在（不带共享技能库的纯净版就是这样）：一律回空、不报错、不落任何东西。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ui1-skills-")
        base = Path(self.tmp.name)
        self.base = base
        self._keep = (sk.SKILLS_RO, sk.AGENTS_RO, sk.LINK_SKILLS, sk.LINK_AGENTS, sk.STATE_PATH,
                      studio_main.audit, studio_main.get_snapshot)
        self.ro = base / "ro"  # 只定路径、不建这个目录＝「目录不在」
        sk.SKILLS_RO = self.ro / "skills"
        sk.AGENTS_RO = self.ro / "agents"
        sk.LINK_SKILLS = base / "links" / "skills"
        sk.LINK_AGENTS = base / "links" / "agents"
        sk.STATE_PATH = base / "data" / "skills_state.json"
        self.audits, self.snaps = [], []
        studio_main.audit = lambda *a, **k: self.audits.append((a, k))
        studio_main.get_snapshot = lambda *a, **k: self.snaps.append((a, k)) or {"ok": True}

    def tearDown(self):
        (sk.SKILLS_RO, sk.AGENTS_RO, sk.LINK_SKILLS, sk.LINK_AGENTS, sk.STATE_PATH,
         studio_main.audit, studio_main.get_snapshot) = self._keep
        self.tmp.cleanup()

    def test_a1_scan_functions_give_empty_lists(self):
        self.assertFalse(sk.SKILLS_RO.exists())
        self.assertFalse(sk.AGENTS_RO.exists())
        self.assertEqual(sk.scan_skills(), [])
        self.assertEqual(sk.agents_list(), [])
        self.assertEqual(sk.sync_links(), {"skills_linked": 0, "skills_removed": 0, "agents_linked": 0})

    def test_a2_api_skills_returns_empty_lists(self):
        self.assertEqual(studio_main.api_skills(),
                         {"skills": [], "total": 0, "enabled": 0, "agents": []})

    def test_a3_single_toggle_is_404(self):
        with self.assertRaises(studio_main.HTTPException) as cm:
            studio_main.api_skill_toggle("ui1-no-such-skill", studio_main.ToggleBody(enabled=True))
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(self.audits, [], "没到记账那一步")
        self.assertFalse(sk.STATE_PATH.exists(), "不该落状态文件")

    def test_a4_bulk_changes_nothing(self):
        out = studio_main.api_skills_bulk(studio_main.BulkBody(mode="enable_all"))
        self.assertEqual(out, {"ok": True, "changed": 0, "mode": "enable_all"})
        self.assertFalse(sk.STATE_PATH.exists(), "批量操作不该落状态文件")
        self.assertTrue(_nothing_in(sk.LINK_SKILLS), "不该建技能软链")
        self.assertTrue(_nothing_in(sk.LINK_AGENTS), "不该建子代理软链")


def _nothing_in(d) -> bool:
    """目录里没有任何东西（目录没建也算——目录不在时批量接口走不到建软链那一步）。"""
    return not d.exists() or not any(d.iterdir())


def _fn(src: str, name: str) -> str:
    """取 app.js 顶层函数 name 的原文（缩进两个空格的 function，到与它对齐的右花括号）；取不到回空串。"""
    m = re.search(r"\n  function %s\([^)]*\) \{.*?\n  \}\n" % re.escape(name), src, re.S)
    return m.group(0) if m else ""


class BFrontendSourcePins(unittest.TestCase):
    def test_b1_empty_list_hides_entries_before_touching_button_text(self):
        load = _fn(APP, "loadSkills")
        self.assertTrue(load, "找不到 loadSkills")
        call = "$('skills-btn').textContent = "
        self.assertEqual(APP.count("if (!d.total) hideSkillEntries();"), 1, "loadSkills 里应恰有一处：空清单就收入口")
        self.assertIn("if (!d.total) hideSkillEntries();", load)
        self.assertIn(call, load)
        self.assertLess(load.index("if (!d.total) hideSkillEntries();"), load.index(call), "先收入口、再改按钮文字")

    def test_b2_hide_function_closes_every_entry(self):
        fn = _fn(APP, "hideSkillEntries")
        self.assertTrue(fn, "找不到 hideSkillEntries")
        self.assertEqual(APP.count("function hideSkillEntries()"), 1)
        for line in (
            "$('skills-btn').hidden = true;",                       # 页头按钮
            "$('skills-drawer').hidden = true;",                    # 抽屉收起
            "UI_TOOL_ITEMS = UI_TOOL_ITEMS.filter(function (it) { return it[0] !== 'skills'; });",   # 「工具」菜单项
            "UI_FEATURES = UI_FEATURES.filter(function (f) { return f.id !== 'skills'; });",        # 设置「功能」页的开关
            "document.body.removeAttribute('data-feat-skills');",
            "$('ui-tools-btn').hidden = !(uiSimple() && UI_TOOL_ITEMS.some(function (it) { return uiFeatOn(it[0]); }));",
            "if (S.uiTab === 'features') renderUiFeatures();",
        ):
            self.assertEqual(fn.count(line), 1, "hideSkillEntries 里应恰有一行：%s" % line)

    def test_b3_with_skills_everything_stays(self):
        self.assertEqual(APP.count("{ id: 'skills', name: '技能', group: '团队与进阶', hint: '给伙伴装新的本事' }"), 1)
        self.assertEqual(APP.count("['skills', '技能', { btn: 'skills-btn' }]"), 1)
        self.assertEqual(HTML.count('id="skills-btn"'), 1, "页头按钮应留在 index.html 里（有技能时照旧显示）")
        self.assertIn('<button id="skills-btn" title="技能货架：搜索 / 调用 / 开关减法">', HTML)
        self.assertEqual(UIC.count('"skills": ("技能", "团队与进阶")'), 1, "后端功能表应仍认得 skills")


if __name__ == "__main__":
    unittest.main(verbosity=2)
