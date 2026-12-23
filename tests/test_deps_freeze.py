#!/usr/bin/env python3
"""v0.28.0 单测：依赖冻结与依赖闸（DEPS 班，2026-12-16；J 定「测和装要统一」）.

钉四组（标准库 unittest；不起容器、不跑 docker）：
① 冻结现场齐：deps/BASE 是「<product.json 的 image_deps>:<冻结号>」的形状，deps/<冻结号>/ 下
   pip.txt、dpkg.txt、requirements.txt、Dockerfile.deps、base.txt 五个文件都在；
② 冻结后配方没动过：deps/<冻结号>/requirements.txt、Dockerfile.deps 与仓库里现在的两份有效行相同
   （空行与注释不算）；两份清单一行一个包、已排序、没有重复行；
③ 依赖闸的比对逻辑（scripts/deps_gate.py）：清单相同判 0、差一行判 1 且点得出差在哪一行；
   冻结号形状不对报错；record 遇到已存在的冻结目录拒绝且不动目录里的东西；
④ 构建入口的静态钉：底包配方只装依赖不拷源码；建底包的脚本带代理参数、建完就冻结。

跑法（容器内或宿主）：python3 -I -B tests/test_deps_freeze.py
"""

from __future__ import annotations

import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_gate():
    spec = importlib.util.spec_from_file_location("deps_gate", ROOT / "scripts" / "deps_gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GATE = _load_gate()
PRODUCT = json.loads((ROOT / "product.json").read_text(encoding="utf-8"))


def _base() -> str:
    return (ROOT / "deps" / "BASE").read_text(encoding="utf-8").strip()


def _freeze_dir() -> Path:
    return ROOT / "deps" / GATE.freeze_id_of(_base())


class TestFreezePresent(unittest.TestCase):
    """① 冻结现场齐。"""

    def test_base_shape(self):
        base = _base()
        self.assertRegex(base, r"^%s:[0-9]{8}(-[0-9]+)?$" % re.escape(PRODUCT["image_deps"]))
        self.assertEqual(GATE.freeze_id_of(base), base.partition(":")[2])

    def test_freeze_dir_has_five_files(self):
        for name in ("pip.txt", "dpkg.txt", "requirements.txt", "Dockerfile.deps", "base.txt"):
            self.assertTrue((_freeze_dir() / name).is_file(), f"缺 {_freeze_dir() / name}")


class TestFreezeIntact(unittest.TestCase):
    """② 冻结后配方没动过；清单形状对。"""

    def test_recipes_untouched(self):
        for name in GATE.RECIPES:
            self.assertEqual(GATE.recipe_lines(_freeze_dir() / name), GATE.recipe_lines(ROOT / name),
                             f"{name} 的有效行与冻结时不同——要升依赖另立班，不在功能班里顺手改")

    def test_manifest_shape(self):
        shapes = {"pip.txt": r"^[A-Za-z0-9._\-]+==[^\s]+$", "dpkg.txt": r"^[^\s\t]+\t[^\s\t]+$"}
        for name, pat in shapes.items():
            lines = (_freeze_dir() / name).read_text(encoding="utf-8").splitlines()
            self.assertGreater(len(lines), 0, f"{name} 是空的")
            for ln in lines:
                self.assertRegex(ln, pat, f"{name} 里有不像「包名==版本」或「包名<TAB>版本」的行：{ln}")
            self.assertEqual(lines, sorted(lines), f"{name} 没排序")
            self.assertEqual(len(lines), len(set(lines)), f"{name} 有重复行")


class TestGateLogic(unittest.TestCase):
    """③ 比对逻辑（用假的数据源，不起容器）。"""

    def test_diff_lines_equal(self):
        self.assertEqual(GATE.diff_lines(["a==1", "b==2"], ["a==1", "b==2"]), [])

    def test_diff_lines_names_the_changed_lines(self):
        d = GATE.diff_lines(["a==1", "b==2", "c==3"], ["a==1", "b==9", "d==4"])
        self.assertEqual(d, ["-b==2", "-c==3", "+b==9", "+d==4"])

    def test_check_pass_and_fail_without_docker(self):
        fid = GATE.freeze_id_of(_base())
        real = {name: GATE.frozen_lines(fid, name) for name, _ in GATE.LISTS}

        def same(_image, name):
            return "\n".join(real[name]) + "\n"

        rc, out = GATE.check("假镜像", _base(), lister=same)
        self.assertEqual(rc, 0, "\n".join(out))
        self.assertEqual(out[-1], "[deps-gate] 通过")

        name, ver = real["dpkg"][-1].split("\t")
        broken = dict(real, dpkg=real["dpkg"][:-1] + [f"{name}\t9.9"])

        def drifted(_image, which):
            return "\n".join(broken[which]) + "\n"

        rc, out = GATE.check("假镜像", _base(), lister=drifted)
        self.assertEqual(rc, 1)
        self.assertEqual(out[-1], "[deps-gate] 不过")
        self.assertTrue(any("dpkg" in ln and "差异 2 行" in ln for ln in out), "\n".join(out))

    def test_freeze_id_shape(self):
        want = PRODUCT["image_deps"]
        self.assertEqual(GATE.freeze_id_of(f"{want}:20261216"), "20261216")
        self.assertEqual(GATE.freeze_id_of(f"{want}:20261216-2"), "20261216-2")
        for bad in (f"{want}:v1", "tao:20261216", "20261216", f"{want}:2026121"):
            with self.assertRaises(GATE.GateError, msg=bad):
                GATE.freeze_id_of(bad)

    def test_record_refuses_existing_dir(self):
        keep = _freeze_dir() / "pip.txt"
        before = keep.read_bytes()
        rc = GATE.main(["deps_gate.py", "record", "假镜像", GATE.freeze_id_of(_base())])
        self.assertEqual(rc, 2)   # 冻结目录已在：拒绝——没碰 docker、没动目录里的文件
        self.assertEqual(keep.read_bytes(), before)


class TestBuildEntryPins(unittest.TestCase):
    """④ 构建入口的静态钉（DEPS-1 起钉两条；DEPS-2a、2b 两班再加）。"""

    def test_deps_dockerfile_only_dependencies(self):
        d = (ROOT / "Dockerfile.deps").read_text(encoding="utf-8")
        for needle in ("FROM python:3.12-slim", "apt-get install", "requirements.txt", "pip install"):
            self.assertIn(needle, d)
        self.assertNotIn("COPY backend", d, "底包里不许拷源码")

    def test_build_deps_script(self):
        s = (ROOT / "scripts" / "build_deps_image.sh").read_text(encoding="utf-8")
        for needle in ("Dockerfile.deps", "--network host", "http_proxy=", 'deps_gate.py" record'):
            self.assertIn(needle, s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
