#!/usr/bin/env python3
"""RENAME-2b 单测：数据标记读兼容（README 四十二.2「数据格式标记」行）.

两处各钉三件事：旧标记的数据能读；读后保存写出的是新标记；别的标记照旧报错。
纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实数据目录——APP_DIR 指临时目录，直接调函数。

跑法（容器内）：python3 tests/test_v0270_rename2b.py   （标准库 unittest；要装 fastapi，宿主跑不了属预期）
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversations as cv  # noqa: E402
from backend import ui_config as uic  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class DownShGuard(unittest.TestCase):
    """scripts/down.sh 护门（RENAME-2a 事故教训）：不带 --yes 不删任何东西。

    静态断言必做：docker rm -f 之前必须有 --yes 判断。
    动态验证只在拿不到 docker 命令的环境里做（w45 容器天然没有；宿主上跳过）——
    绝不允许一个可能误删真实容器的测试落在宿主上跑。
    """

    def test_static_guard_before_rm(self):
        lines = (ROOT / "scripts" / "down.sh").read_text(encoding="utf-8").splitlines()
        rm_idx = next(i for i, ln in enumerate(lines) if "docker rm -f" in ln)
        guard = [ln for ln in lines[:rm_idx] if "--yes" in ln and "!=" in ln]
        self.assertTrue(guard, "docker rm -f 之前必须有 --yes 判断行")
        self.assertIn('"${1:-}"', guard[0], "判断的应是第一个参数（未传时为空）")

    def test_dynamic_no_arg_refuses_only_without_docker(self):
        import shutil
        import subprocess
        if shutil.which("docker") is not None:
            self.skipTest("宿主上跳过（有 docker 命令，动态验证只在无 docker 环境做）")
        r = subprocess.run(["bash", str(ROOT / "scripts" / "down.sh")],
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0, "不带参数必须拒绝执行")
        self.assertIn("用法", r.stdout + r.stderr, "拒绝时要打印用法")
        self.assertIn("--yes", r.stdout + r.stderr)


class _AppDirBase(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("APP_DIR")
        self._tmp = tempfile.TemporaryDirectory()
        os.environ["APP_DIR"] = self._tmp.name

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APP_DIR", None)
        else:
            os.environ["APP_DIR"] = self._old
        self._tmp.cleanup()


def _legacy_ui_config():
    return {"kind": uic.KIND_LEGACY, "schema": 1, "mode": "simple", "theme": "",
            "partners": [{"role": "cap1"}], "features": []}


def _good_ui_config():
    return {"kind": uic.KIND, "schema": 1, "mode": "simple", "theme": "",
            "partners": [{"role": "cap1"}], "features": []}


class UiConfigLegacyRead(_AppDirBase):
    """ui-config.json：旧标记读兼容、写新标记、别的标记照旧报错。"""

    def test_legacy_kind_reads_and_saves_as_new(self):
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text(json.dumps(_legacy_ui_config()), encoding="utf-8")
        cfg = uic.load(None)
        self.assertTrue(cfg["initialized"])
        self.assertEqual(cfg.get("load_error", ""), "", "旧标记不算坏档")
        self.assertEqual(cfg["kind"], uic.KIND)
        saved = uic.save(_legacy_ui_config(), None)
        self.assertEqual(saved["kind"], uic.KIND, "保存写出新标记")
        on_disk = json.loads(uic.path().read_text(encoding="utf-8"))
        self.assertEqual(on_disk["kind"], uic.KIND)

    def test_new_kind_still_reads(self):
        cfg = uic.validate(_good_ui_config(), None)
        self.assertEqual(cfg["kind"], uic.KIND)

    def test_other_kind_still_rejected(self):
        bad = dict(_good_ui_config(), kind="someone-elses-config")
        with self.assertRaises(uic.ConfigError):
            uic.validate(bad, None)
        loaded = uic.load(None)  # 空目录走默认；再看坏标记落盘的读档路径
        self.assertFalse(loaded["initialized"])
        uic.path().parent.mkdir(parents=True, exist_ok=True)
        uic.path().write_text(json.dumps(bad), encoding="utf-8")
        loaded = uic.load(None)
        self.assertFalse(loaded["initialized"])
        self.assertNotEqual(loaded.get("load_error", ""), "")


class ConversationsLegacyRead(_AppDirBase):
    """conversations.json：旧标记读兼容、写新标记、别的标记照旧报错。"""

    def _write(self, kind):
        cv.path().parent.mkdir(parents=True, exist_ok=True)
        cv.path().write_text(json.dumps(
            {"kind": kind, "schema": 1, "owners": {}, "items": {}}), encoding="utf-8")

    def test_legacy_kind_reads_and_saves_as_new(self):
        self._write(cv.KIND_LEGACY)
        data = cv.load()
        self.assertEqual(data["kind"], cv.KIND, "旧标记读进来归一成新标记")
        cv.save(data)
        on_disk = json.loads(cv.path().read_text(encoding="utf-8"))
        self.assertEqual(on_disk["kind"], cv.KIND, "保存写出新标记")
        self.assertFalse(cv.path().with_name(cv.path().name + ".bad").exists())

    def test_new_kind_still_reads(self):
        self._write(cv.KIND)
        self.assertEqual(cv.load()["kind"], cv.KIND)

    def test_other_kind_still_rejected(self):
        self._write("someone-elses-conversations")
        data = cv.load()
        self.assertEqual(data["kind"], cv.KIND, "别的标记照旧走坏档：挪 .bad、从空档开始")
        self.assertEqual(data["owners"], {})
        self.assertTrue(cv.path().with_name(cv.path().name + ".bad").exists())
        self.assertFalse(cv.path().exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
