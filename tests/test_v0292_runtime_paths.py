#!/usr/bin/env python3
"""UX20-2b2（规格 1）运行目录选址表驱动单测。

覆盖：显式新优先／旧变量回退／新装默认（都不在→tao-home）／仅旧目录（原址）／
仅新目录／同目标链接（→tao-home 路径）／双目录冲突（拒绝隐式选边）／候选或
显式值是非目录对象、坏链接（报错）。临时树＋路径含空格＋重复解析一致＋
冲突不创建文件；CLI：stdout 只路径、错误 stderr＋非零码、--runtime-parent 注入。
纪律：纯标准库，宿主可跑；选址函数绝不创建文件（逐例断言）。
跑法：python3 tests/test_v0292_runtime_paths.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend.runtime_paths import (  # noqa: E402
    LEGACY_HOME_NAME, NEW_HOME_NAME, RuntimePathError, resolve_runtime_home)

ENV_KEYS = ("TAO_CONFIG_DIR", "CLAUDE_CONFIG_DIR")


@contextmanager
def _env(**vals):
    saved = {k: os.environ.get(k) for k in ENV_KEYS}
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    os.environ.update({k: v for k, v in vals.items() if v is not None})
    try:
        yield
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def _tree(*make):
    """临时父目录；make 里 (名字, 'dir'|'file'|'link'[, 目标])。"""
    td = tempfile.mkdtemp(prefix="ux20-2b2-")
    parent = Path(td) / "runtime"
    parent.mkdir()
    for item in make:
        name, kind = item[0], item[1]
        p = parent / name
        if kind == "dir":
            p.mkdir()
        elif kind == "file":
            p.write_text("x", encoding="utf-8")
        elif kind == "link":
            p.symlink_to(item[2])
    return parent


def _cli(*args, **env):
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    e.update({k: v for k, v in env.items() if v is not None})
    return subprocess.run([sys.executable, str(BACKEND / "runtime_paths.py"), *args],
                          capture_output=True, text=True, env=e, timeout=30)


class RuntimePathsTable(unittest.TestCase):
    def _rows(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / "A", Path(td) / "B"
            a.mkdir(), b.mkdir()
            return a, b

    def test_01_explicit_tao_wins_over_legacy(self):
        a, b = self._rows()
        with _env(TAO_CONFIG_DIR=str(a), CLAUDE_CONFIG_DIR=str(b)):
            self.assertEqual(resolve_runtime_home(), a)

    def test_02_legacy_fallback_in_place(self):
        _, b = self._rows()
        with _env(CLAUDE_CONFIG_DIR=str(b)):
            self.assertEqual(resolve_runtime_home(), b)

    def test_03_fresh_default_new_home_and_no_creation(self):
        p = _tree()
        with _env():
            got = resolve_runtime_home(p)
            self.assertEqual(got, p / NEW_HOME_NAME)
            self.assertFalse(got.exists(), "选址绝不创建目录")

    def test_04_only_old_dir_in_place(self):
        p = _tree((LEGACY_HOME_NAME, "dir"))
        with _env():
            self.assertEqual(resolve_runtime_home(p), p / LEGACY_HOME_NAME)

    def test_05_only_new_dir_used(self):
        p = _tree((NEW_HOME_NAME, "dir"))
        with _env():
            self.assertEqual(resolve_runtime_home(p), p / NEW_HOME_NAME)

    def test_06_same_target_link_returns_new_path(self):
        p = _tree((LEGACY_HOME_NAME, "dir"))
        (p / NEW_HOME_NAME).symlink_to(p / LEGACY_HOME_NAME)
        with _env():
            got = resolve_runtime_home(p)
        self.assertEqual(got, p / NEW_HOME_NAME)
        self.assertTrue(got.samefile(p / LEGACY_HOME_NAME))

    def test_07_two_dir_conflict_refuses_and_creates_nothing(self):
        p = _tree((NEW_HOME_NAME, "dir"), (LEGACY_HOME_NAME, "dir"))
        before = sorted(x.name for x in p.iterdir())
        with _env():
            with self.assertRaises(RuntimePathError) as cm:
                resolve_runtime_home(p)
        self.assertIn("TAO_CONFIG_DIR", str(cm.exception))
        self.assertEqual(sorted(x.name for x in p.iterdir()), before, "冲突不新建对象")

    def test_08_candidate_object_not_dir_or_bad_link(self):
        p1 = _tree((NEW_HOME_NAME, "file"))
        with _env():
            with self.assertRaises(RuntimePathError):
                resolve_runtime_home(p1)
        p2 = _tree()
        (p2 / LEGACY_HOME_NAME).symlink_to(p2 / "gone")   # 坏链接
        with _env():
            with self.assertRaises(RuntimePathError):
                resolve_runtime_home(p2)

    def test_09_explicit_value_not_dir_or_bad_link(self):
        d = _tree(("x", "file"))
        with _env(TAO_CONFIG_DIR=str(d / "x")):
            with self.assertRaises(RuntimePathError):
                resolve_runtime_home()
        parent = _tree()
        bad = parent / "bad"
        bad.symlink_to(parent / "gone")
        with _env(TAO_CONFIG_DIR=str(bad)):
            with self.assertRaises(RuntimePathError):
                resolve_runtime_home()

    def test_10_empty_string_counts_as_unset(self):
        _, b = self._rows()
        with _env(TAO_CONFIG_DIR="", CLAUDE_CONFIG_DIR=str(b)):
            self.assertEqual(resolve_runtime_home(), b)
        p = _tree((LEGACY_HOME_NAME, "dir"))
        with _env(TAO_CONFIG_DIR="", CLAUDE_CONFIG_DIR=""):
            self.assertEqual(resolve_runtime_home(p), p / LEGACY_HOME_NAME)

    def test_11_paths_with_spaces(self):
        td = tempfile.mkdtemp(prefix="ux20 2b2 space ")
        d = Path(td) / "dir with space"
        d.mkdir()
        with _env(TAO_CONFIG_DIR=str(d)):
            self.assertEqual(resolve_runtime_home(), d)

    def test_12_repeated_resolution_consistent(self):
        a, _ = self._rows()
        with _env(TAO_CONFIG_DIR=str(a)):
            self.assertEqual(resolve_runtime_home(), resolve_runtime_home())

    def test_13_cli_stdout_only_path_and_error_codes(self):
        a, _ = self._rows()
        r = _cli(TAO_CONFIG_DIR=str(a))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, f"{a}\n")
        self.assertEqual(r.stderr, "")
        p = _tree((NEW_HOME_NAME, "dir"), (LEGACY_HOME_NAME, "dir"))
        c = _cli("--runtime-parent", str(p))
        self.assertNotEqual(c.returncode, 0, "冲突必须非零码")
        self.assertEqual(c.stdout, "", "错误时 stdout 不许有路径")
        self.assertIn("TAO_CONFIG_DIR", c.stderr, "人话提示要落到 stderr")
        u = _cli("--no-such-flag")
        self.assertEqual(u.returncode, 2)
        g = _cli("--runtime-parent", str(_tree()))
        self.assertEqual(g.returncode, 0)
        self.assertTrue(g.stdout.strip().endswith(NEW_HOME_NAME))


if __name__ == "__main__":
    unittest.main(verbosity=2)
