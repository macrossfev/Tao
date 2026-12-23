#!/usr/bin/env python3
"""DEV-TAO-7 班单测：重启／拉起引擎按钮被拒（launched:false）时网页要说实话。

背景：backend._launch 在旧引擎退不掉或没法确认席位状态时回 HTTP 200＋launched:false；
frontend 的「重启」「拉起引擎」两个按钮只认 HTTP 状态，被拒也照弹「席位已重启」。
口径：两按钮读返回体——launched:false 时弹「未重启／未拉起＋reason」，不调 backToLatest、
不弹成功提示；launched:true 照旧。后端 _launch 被拒时附 reason（ok／launched 语义不动）。
纪律：纯文本断言（当文本读、不执行、不跑 docker），沿 test_v0270_ux53 口径。
跑法（容器内或宿主）：python3 tests/test_v0270_devtao7.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


REASON = "旧引擎没退或没法确认席位状态，席位没动"


class TestDevTao7HonestToast(unittest.TestCase):
    """两按钮读返回体；被拒不弹成功。"""

    def setUp(self):
        self.app = _read("frontend/app.js")
        self.main = _read("backend/main.py")

    def _handler(self, anchor: str) -> str:
        i = self.app.index(anchor)
        j = self.app.index("\n    };", i)
        return self.app[i:j]

    def _assert_honest(self, anchor: str, success: str, refused: str):
        b = self._handler(anchor)
        self.assertIn("launched === false", b)                     # 读返回体
        self.assertIn(refused, b)                                  # 被拒弹实话
        self.assertIn("r.reason", b)                               # 带后端原因
        self.assertIn(REASON, b)                                   # 后端没给原因时的兜底文案
        g = b.index("launched === false")
        r = b.index("return; }")                                   # 被拒分支的收口（避开句首的 paneId 守卫 return;）
        s = b.index(success)
        self.assertLess(g, r)                                      # 被拒分支先收口
        self.assertLess(r, s)                                      # 成功提示只在被拒分支之后
        self.assertEqual(b.count("backToLatest()"), 1)             # backToLatest 只在成功路径
        self.assertLess(r, b.index("backToLatest()"))

    def test_restart_btn_reads_body(self):
        self._assert_honest("$('restart-btn').onclick", "toast('席位已重启')", "toast('未重启：'")

    def test_launch_btn_reads_body(self):
        self._assert_honest("$('launch-btn').onclick", "toast('真实引擎已拉起')", "toast('未拉起：'")

    def test_old_blind_success_gone(self):
        # 旧写法（只认 HTTP 状态、被拒也弹成功）不许再出现
        self.assertNotIn(".then(function () { backToLatest(); toast('席位已重启'); })", self.app)
        self.assertNotIn(".then(function () { backToLatest(); toast('真实引擎已拉起'); })", self.app)

    def test_backend_reason_on_refusal(self):
        self.assertIn('"launched": launched', self.main)           # ok／launched 语义不动
        self.assertIn(REASON, self.main)                           # 被拒时附 reason
        i = self.main.index('"ok": True, "launched": launched')
        self.assertIn("reason", self.main[i:i + 400])              # reason 加在 _launch 返回处


if __name__ == "__main__":
    unittest.main()
