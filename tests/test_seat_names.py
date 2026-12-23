#!/usr/bin/env python3
"""test_seat_names.py — 席位名字哨兵（SEAT-2 班立；README 四十四.3 的映射表；SEAT-2b 班收紧；PKG-2 班扩到引擎源码与随包技能、排除表清空）。

钉三件事：
① 扫描范围（SCAN_DIRS＋仓库 README.md）里不再有映射表的旧席位名两词（不分大小写、
   子串口径）。允许的只剩两类：本哨兵文件自己（扫描跳过自己）、backend/ui_config.py 里含
   LEGACY_ROLE_KEYS 的读兼容对照表那一行（恰一条——多了越界、少了过期，都红）。
   SEAT-2b 班（2026-12-17）起「头像地址」「素材文件名」两类已清零：队长头像四张图收进了
   packs/ntd-default/assets/、起了中性名，旧人名的素材文件也都改了名——ALLOW_LINE_RE 为空；
   以后要放行新的类别，在这里明写并写清理由。
   PKG-2 班（2026-12-17「原始状态包」）起扫描范围加上 tao-agent/、tao-skills/（引擎源码与随包技能——
   席位真用的东西），排除表清空；引擎源码里旧组名的兼容用例夹具按文件写死允许条数（ALLOW_COUNT）。
② 一致性：DEFAULT_PARTNER_ROLES 每个键都在 7 个 pack.json 的 roles 里；
   LEGACY_ROLE_KEYS 恰等于 {"Audrey": "cap1", "haro": "solo1", "Wiki": "wiki"}
   （期望值明写在用例里）；SEAT_DEFAULTS 恰七条、键与 cwd 同 seed_sandbox.PLAN；
   RESIDENT_DEFAULT_TABS == ["vnc", "wiki", "mechanics"]；
   frontend/app.js 的 prefer 列表名字都在 DEFAULT_PARTNER_ROLES 里。
③ 皮肤包出厂形态（SEAT-2b 班立）：七个包的角色键恰是出厂七个；头像地址都以 /packs/ 开头、
   指到的文件都在仓库里；packs/*/assets/ 下没有不被任何包引用的素材（孤儿素材）。

只用标准库；不在容器外起服务。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 映射表的旧席位名两词。本哨兵文件自己就是允许类（扫描跳过自己、清点也排除自己），所以这里明写不拆字
_OLD_A = "audrey"
_OLD_H = "haro"
OLD_NAMES = (_OLD_A, _OLD_H)
OLD_NAME_RE = re.compile("|".join(OLD_NAMES), re.I)   # 子串口径，与工单旧名清点同口径

# 按行放行的类别（SEAT-2b 班起为空：头像地址、素材文件名两类已清零）
ALLOW_LINE_RE = ()
ALLOW_LINES = {   # 声明允许的整行：文件相对路径 → 该行必含的标记串（恰一条，多了越界、少了过期）
    "backend/ui_config.py": ("LEGACY_ROLE_KEYS = ",),
}
# 按文件写死的允许清单：文件相对路径 → (允许出现旧名的行数（恰等：多了越界、少了过期）, 这些行都必须在哪一行之后)。
# 引擎源码里旧组名的兼容用例夹具：旧座位文件只有裸 footman／带编号常驻座位的两条兼容路要留着认，
# 用例拿「Audrey」当「不合规则又不在表里的旧组名」；只在单测模块里，不进二进制。
ALLOW_COUNT = {
    "tao-agent/src/seats.rs": (5, "mod tests {"),
}

# 皮肤包出厂七个角色键（README 四十四.6）
FACTORY_ROLE_KEYS = {"cap1", "footman", "solo1", "Resident", "wiki", "vnc", "mechanics"}

# 扫描范围（目录递归＋仓库根 README.md）。PKG-2 班（2026-12-17）起加上 "tao-agent"、"tao-skills"。
SCAN_DIRS = ("backend", "scripts", "packs", "frontend", "workspace", "sandbox", "syncthing", "tests",
             "tao-agent", "tao-skills")
# 不扫的目录名（路径里任一层目录名命中就跳过）：引擎的构建产物与缓存——不是随包的源码
SKIP_DIRS = {"target", "target-musl", "__pycache__", ".git", "node_modules"}
SCAN_FILES = ("README.md",)

# 不扫的文件：无。PKG-2 班（2026-12-17）起排除表清空——原先排除的 9 个单测里旧名已清，
# 最后一个 tests/test_v0270_tao7.py 的发件人夹具也改了名；以后要排除，在这里明写并写清理由。
EXCLUDED: tuple = ()


def _scope_files() -> list:
    files = []
    for d in SCAN_DIRS:
        files += [q for q in sorted((ROOT / d).rglob("*"))
                 if q.is_file() and not SKIP_DIRS.intersection(q.relative_to(ROOT).parts[:-1])]
    files += [ROOT / f for f in SCAN_FILES]
    here = Path(__file__).resolve()
    out = []
    seen = set()
    for q in files:
        rel = q.relative_to(ROOT).as_posix()
        if q != here and rel not in EXCLUDED and q not in seen:
            seen.add(rel)
            out.append(q)
    return out


def _const_from_source(rel, name):
    """从模块源码取模块级常量字面量（ast 直读，不 import，宿主没 fastapi 也能跑）。"""
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        for t in targets:
            if isinstance(t, ast.Name) and t.id == name:
                return ast.literal_eval(node.value)
    raise AssertionError(rel + " 里找不到常量 " + name)


def _seed_plan():
    """import scripts/seed_sandbox.py（只取 PLAN；它只依赖 backend.sandbox_docs）。"""
    sys.path.insert(0, str(ROOT))   # 让它的 from backend import sandbox_docs 解析到仓库副本
    spec = importlib.util.spec_from_file_location(
        "seed_sandbox_seat_names", ROOT / "scripts" / "seed_sandbox.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.PLAN


class TestNoStrayOldSeatNames(unittest.TestCase):
    """① 扫描范围内不许再有旧席位名（允许两类除外）。"""

    def test_scope_clean(self):
        offenders = []
        legacy_hits = 0
        counted = {}
        for p in _scope_files():
            rel = str(p.relative_to(ROOT))
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue   # 素材二进制（头像等）不扫
            for i, ln in enumerate(lines, 1):
                if not OLD_NAME_RE.search(ln):
                    continue
                if any(r.search(ln) for r in ALLOW_LINE_RE):
                    continue
                if rel in ALLOW_LINES and any(t in ln for t in ALLOW_LINES[rel]):
                    legacy_hits += 1
                    continue
                if rel in ALLOW_COUNT:
                    counted.setdefault(rel, []).append(i)
                    continue
                offenders.append(rel + ":" + str(i) + ": " + ln.strip()[:160])
        for rel, (want, marker) in ALLOW_COUNT.items():
            got = counted.get(rel, [])
            if len(got) != want:
                offenders.append("%s 旧席位名 %d 行 ≠ 允许的 %d 行（行号：%s）" % (rel, len(got), want, got))
                continue
            src = (ROOT / rel).read_text(encoding="utf-8").splitlines()
            first = next((i for i, ln in enumerate(src, 1) if ln.strip() == marker), None)
            if first is None or min(got) < first:
                offenders.append("%s 允许的旧名行必须都在「%s」之后（行号：%s）" % (rel, marker, got))
        if legacy_hits != 1:
            offenders.append("backend/ui_config.py 读兼容对照表那一行命中 %d 次 ≠ 1"
                             "（多了越界、少了过期）" % legacy_hits)
        self.assertEqual(offenders, [],
                         "扫描范围里出现旧席位名（允许：本哨兵／读兼容对照表行／ALLOW_COUNT 写死的文件）：\n"
                         + "\n".join(offenders))


class TestNameConsistency(unittest.TestCase):
    """② 各处新名字互相对得上。"""

    def test_legacy_role_keys_literal(self):
        got = _const_from_source("backend/ui_config.py", "LEGACY_ROLE_KEYS")
        self.assertEqual(got, {"Audrey": "cap1", "haro": "solo1", "Wiki": "wiki"})

    def test_partner_roles_in_all_packs(self):
        roles = _const_from_source("backend/ui_config.py", "DEFAULT_PARTNER_ROLES")
        packs = sorted((ROOT / "packs").glob("*/pack.json"))
        self.assertEqual(len(packs), 7, "皮肤包应有 7 个，实际 %d" % len(packs))
        for p in packs:
            keys = json.loads(p.read_text(encoding="utf-8"))["roles"].keys()
            for r in roles:
                self.assertIn(r, keys, p.name + " 的 roles 缺角色键 " + r)

    def test_seat_defaults_match_seed_plan(self):
        seats = _const_from_source("backend/main.py", "SEAT_DEFAULTS")
        plan = _seed_plan()
        plan_seats = {}
        for ws, _t, _g, tabs in plan:
            for _tab, seat, _r, _cfg, cwd in tabs:
                plan_seats[ws + "/" + seat] = cwd
        self.assertEqual(len(seats), 7, "SEAT_DEFAULTS 应恰七条，实际 %d" % len(seats))
        self.assertEqual(len(plan_seats), 7, "seed PLAN 应恰七席，实际 %d" % len(plan_seats))
        self.assertEqual({k: v["cwd"] for k, v in seats.items()}, plan_seats,
                         "SEAT_DEFAULTS 的键与 cwd 应与 seed_sandbox.PLAN 一致")

    def test_resident_default_tabs(self):
        tabs = _const_from_source("backend/main.py", "RESIDENT_DEFAULT_TABS")
        self.assertEqual(tabs, ["vnc", "wiki", "mechanics"])

    def test_frontend_prefer_in_partner_roles(self):
        roles = _const_from_source("backend/ui_config.py", "DEFAULT_PARTNER_ROLES")
        js = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        m = re.search(r"var prefer = \[([^\]]*)\];", js)
        self.assertIsNotNone(m, "app.js 里找不到 prefer 列表")
        names = [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()]
        for n in names:
            self.assertIn(n, roles, "前端 prefer 的 " + n + " 不在 DEFAULT_PARTNER_ROLES 里")


class TestPackFactoryShape(unittest.TestCase):
    """③ 皮肤包出厂形态：角色键恰七个；头像地址都落在仓库里；没有孤儿素材。"""

    def _packs(self):
        packs = sorted((ROOT / "packs").glob("*/pack.json"))
        self.assertEqual(len(packs), 7, "皮肤包应有 7 个，实际 %d" % len(packs))
        return packs

    def test_packs_have_exactly_factory_roles(self):
        for p in self._packs():
            keys = set(json.loads(p.read_text(encoding="utf-8"))["roles"].keys())
            self.assertEqual(keys, FACTORY_ROLE_KEYS,
                             p.parent.name + " 的角色键应恰是出厂七个，多出 %s、缺 %s" % (
                                 sorted(keys - FACTORY_ROLE_KEYS), sorted(FACTORY_ROLE_KEYS - keys)))

    def test_pack_assets_all_resolve(self):
        refs = set()
        for p in self._packs():
            for rid, role in json.loads(p.read_text(encoding="utf-8"))["roles"].items():
                for st, u in (role.get("avatars") or {}).items():
                    where = "%s %s %s" % (p.parent.name, rid, st)
                    self.assertTrue(u.startswith("/packs/"), where + " 头像地址应以 /packs/ 开头：" + str(u))
                    rel = u.split("?", 1)[0].lstrip("/")
                    self.assertTrue((ROOT / rel).is_file(), where + " 头像文件不在仓库里：" + u)
                    refs.add(rel)
        files = {q.relative_to(ROOT).as_posix() for q in (ROOT / "packs").glob("*/assets/*") if q.is_file()}
        self.assertEqual(sorted(files - refs), [], "没有任何皮肤包引用的素材文件（孤儿素材）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
