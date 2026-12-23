#!/usr/bin/env python3
"""v0.27.0 MATCH-5 班单测：自研席位「当前会话」定位在星形轮换下的读数（tao_chain_current）。

背景（README 四十三.14）：tao 引擎 /clear 换新会话文件时不回写自己的会话指针，
第二次清场起每个新文件头部的 clear 记录都指回同一个前文件（星形），不是原函数
假设的「一个接一个」。原函数取「文件名排序最前的那个后继」、16 跳封顶——
一个席位进程第二次清场后，读接口呈现哪场对话看文件名排序；清场超过 16 次
一定停在旧对话上。

V1  线性链（引擎指针回写修好之后的形状）照旧走到末节（第 1 条）。
V2  星形：一个前文件多个后继，取清场时间最新的那个——不看文件名排序（第 2～4 条）、
    不看文件修改时间（第 5 条）。
V3  不设跳数上限：线性 21 节（第 6 条）、每层都带一个清场更早的兄弟的 20 层（第 7 条）都走到头。
V4  无后继回原文件（第 8 条）、目录不存在回原文件（第 10 条）；同目录别的席位的链不跟（第 9 条）。
V5  清场时间认不出的后继排在有时间戳的后面；都认不出时取文件名靠后的（第 11 条）。
V6  读接口入口 build()：星形下给的是清场时间最新那场对话里的话（第 12 条）。
V7  只认头一条记录：清场记录不在头上的文件不算后继（第 13 条）。

纪律：不碰真实数据目录（全用临时目录）；跑法（容器内）：python3 -I -B tests/test_v0270_match5_tao_chain.py。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import transcript as tr  # noqa: E402

SUF = "-0000-7000-8000-000000000000.jsonl"   # 文件名排序只看前面的短名


def _rec(rtype, text, ts="2026-12-16T20:00:00.000Z"):
    content = text if rtype == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": rtype, "timestamp": ts,
                       "message": {"content": content}}, ensure_ascii=False)


def _clear(prev: Path, new: Path, ts: str) -> str:
    return json.dumps({"type": "clear", "new_file": str(new), "prev_file": str(prev),
                       "reason": "user /clear", "timestamp": ts}, ensure_ascii=False)


def _write(path: Path, lines: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TaoChainCurrent(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name) / "proj"      # 一个席位 cwd 对应的会话目录
        self.d.mkdir()
        self._old_projects = tr.PROJECTS
        tr.PROJECTS = Path(self._tmp.name) / "projects"
        self._old_env = os.environ.get("STUDIO_ENGINE")
        os.environ.pop("STUDIO_ENGINE", None)
        self._n = 0

    def tearDown(self):
        tr.PROJECTS = self._old_projects
        if self._old_env is None:
            os.environ.pop("STUDIO_ENGINE", None)
        else:
            os.environ["STUDIO_ENGINE"] = self._old_env
        self._tmp.cleanup()

    def _root(self, text="根") -> Path:
        """根会话文件（席位进程 argv 指的那个，没有 clear 记录）。"""
        self._n += 1
        return _write(self.d / ("root%02d" % self._n + SUF), [_rec("user", text)])

    def _rot(self, prev: Path, name: str, ts: str, texts=("清场后",)) -> Path:
        """清场出来的新会话文件：首行 clear 记录指回 prev。"""
        p = self.d / (name + SUF)
        return _write(p, [_clear(prev, p, ts)] + [_rec("user", t) for t in texts])

    # ---------- V1 线性链 ----------

    def test_1_linear_chain_walks_to_tip(self):
        r0 = self._root()
        s1 = self._rot(r0, "a1", "2026-12-16T20:00:01.000Z")
        s2 = self._rot(s1, "b2", "2026-12-16T20:00:02.000Z")
        s3 = self._rot(s2, "c3", "2026-12-16T20:00:03.000Z")
        self.assertEqual(tr.tao_chain_current(r0), s3)

    # ---------- V2 星形：一个前文件多个后继，取清场时间最新的 ----------

    def test_2_star_latest_clear_sorts_last(self):
        r0 = self._root()
        self._rot(r0, "a1", "2026-12-16T20:00:01.000Z")
        self._rot(r0, "m5", "2026-12-16T20:00:02.000Z")
        z9 = self._rot(r0, "z9", "2026-12-16T20:00:03.000Z")
        self.assertEqual(tr.tao_chain_current(r0), z9)

    def test_3_star_latest_clear_sorts_first(self):
        r0 = self._root()
        a1 = self._rot(r0, "a1", "2026-12-16T20:00:03.000Z")
        self._rot(r0, "m5", "2026-12-16T20:00:01.000Z")
        self._rot(r0, "z9", "2026-12-16T20:00:02.000Z")
        self.assertEqual(tr.tao_chain_current(r0), a1)

    def test_4_star_clear_time_beats_file_name(self):
        r0 = self._root()
        self._rot(r0, "a1", "2026-12-16T20:00:01.000Z")
        m5 = self._rot(r0, "m5", "2026-12-16T20:00:03.000Z")
        self._rot(r0, "z9", "2026-12-16T20:00:02.000Z")
        self.assertEqual(tr.tao_chain_current(r0), m5)

    def test_5_star_ignores_file_mtime(self):
        r0 = self._root()
        a1 = self._rot(r0, "a1", "2026-12-16T20:00:01.000Z")
        z9 = self._rot(r0, "z9", "2026-12-16T20:00:02.000Z")
        now = time.time()
        os.utime(a1, (now + 3600, now + 3600))    # 清场更早的那场改得再新，也不能盖过清场时间
        os.utime(z9, (now - 3600, now - 3600))
        self.assertEqual(tr.tao_chain_current(r0), z9)

    # ---------- V3 不设跳数上限 ----------

    def test_6_linear_21_nodes_walks_to_tip(self):
        r0 = self._root()
        cur = r0
        for i in range(1, 21):
            cur = self._rot(cur, "s%02d" % i, "2026-12-16T20:%02d:%02d.000Z" % (i, i))
        self.assertEqual(tr.tao_chain_current(r0), cur)

    def test_7_twenty_levels_each_with_older_sibling(self):
        r0 = self._root()
        cur = r0
        for i in range(1, 21):
            ts = "2026-12-16T20:%02d:%02d" % (i, i)
            self._rot(cur, "a%02d" % i, ts + ".000Z")      # 每层都留一个清场更早的兄弟
            cur = self._rot(cur, "z%02d" % i, ts + ".500Z")
        self.assertEqual(tr.tao_chain_current(r0), cur)

    # ---------- V4 无后继、目录不存在、别的席位不跟 ----------

    def test_8_no_successor_returns_base(self):
        r0 = self._root()
        other = self._root("别的席位的根")            # 同目录别的文件，没指回 r0
        self._rot(other, "b1", "2026-12-16T20:00:01.000Z")
        self.assertEqual(tr.tao_chain_current(r0), r0)

    def test_9_other_seat_chain_not_followed(self):
        a0 = self._root("A 席的根")
        b0 = self._root("B 席的根")
        b1 = self._rot(b0, "b1", "2026-12-16T20:00:09.000Z")
        b2 = self._rot(b1, "b2", "2026-12-16T20:00:10.000Z")
        a1 = self._rot(a0, "a1", "2026-12-16T20:00:01.000Z")
        self.assertEqual(tr.tao_chain_current(a0), a1)
        self.assertEqual(tr.tao_chain_current(b0), b2)

    def test_10_missing_dir_returns_base(self):
        base = self.d / "nope" / ("zzzz9999" + SUF)
        self.assertEqual(tr.tao_chain_current(base), base)

    # ---------- V5 清场时间认不出 ----------

    def test_11_undated_successor_sorts_after_dated(self):
        r0 = self._root()
        a1 = self._rot(r0, "a1", "2026-12-16T20:00:01.000Z")
        self._rot(r0, "z9", "")                     # 时间戳是空串：排在有时间戳的后面
        self.assertEqual(tr.tao_chain_current(r0), a1)
        r1 = self._root("都认不出的根")
        self._rot(r1, "c1", "不是时间")
        c2 = self._rot(r1, "c2", "也不是时间")        # 都认不出：取文件名靠后的
        self.assertEqual(tr.tao_chain_current(r1), c2)

    # ---------- V6 读接口入口：席位回了、对话栏看得见 ----------

    def test_12_build_gives_latest_cleared_session(self):
        r0 = self._root("第一场")
        self._rot(r0, "a1", "2026-12-16T20:00:01.000Z", ("清场后的旧对话",))
        z9 = self._rot(r0, "z9", "2026-12-16T20:00:02.000Z", ("再聊一句：在吗",))
        _write(z9, [_clear(r0, z9, "2026-12-16T20:00:02.000Z"),
                    _rec("user", "再聊一句：在吗", "2026-12-16T20:00:03.000Z"),
                    _rec("assistant", "好", "2026-12-16T20:00:03.500Z")])
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "",
                        "tao_session_file": str(r0)})
        self.assertEqual(out["session_file"], str(z9))
        self.assertEqual(out["session_id"], z9.stem)
        self.assertEqual([m["text"] for m in out["messages"]], ["再聊一句：在吗", "好"])

    # ---------- V7 只认头一条记录：清场记录不在头上的文件不算后继 ----------

    def test_13_clear_record_not_in_head_is_not_successor(self):
        r0 = self._root()
        n1 = self.d / ("n1" + SUF)
        _write(n1, [_rec("user", "头一条不是清场记录"), _clear(r0, n1, "2026-12-16T20:00:05.000Z")])
        self.assertEqual(tr.tao_chain_current(r0), r0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
