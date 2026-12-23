#!/usr/bin/env python3
"""v0.27.0 DEV-TAO-2 班单测：tao 引擎席位（herdr 不认 tao-agent、恒无会话号）的
网页实时气泡流会话定位。

V1  backend/transcript.py build() 无会话号分支两路定位：
    ① tao_session_file（main 经 herdr pane process-info 取前台 tao-agent argv 的
       --session-file）＋ tao_chain_current 沿 /clear 轮换链（新文件头部 clear 记录
       prev_file 精确指回）追当前文件；文件懒创建没生成时按 fresh 空（同 claude 新会话）。
    ② 无进程锚＋STUDIO_ENGINE=tao 时走 conversations._looks_live_without_session 盲组
       同一口径（cwd 目录最新且 LIVE_FALLBACK_S 内还在写）；定位不到回 None。
    原版 claude（有会话号）分支一字不动；claude 镜像绝不下盲组兜底。
V2  backend/herdr_client.py pane_process_info；backend/main.py _tao_argv_session_file
    （TTL 缓存）喂进 pane_payload 的 meta。

纪律：不发 HTTP、不碰真实数据目录（PROJECTS 指临时目录、argv 锚指临时文件），
沿 test_v0270_ux3 口径；跑法（容器内）：python3 -I -B tests/test_v0270_devtao2.py。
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

TS = "2026-12-15T00:00:00Z"


def _rec(rtype, text, ts=TS):
    content = text if rtype == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": rtype, "timestamp": ts,
                       "message": {"content": content}}, ensure_ascii=False)


def _clear_rec(prev: str, new: str) -> str:
    return json.dumps({"type": "clear", "new_file": new, "prev_file": prev,
                       "reason": "user /clear",
                       "timestamp": TS}, ensure_ascii=False)


def _write(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TestDevTao2(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self._old_projects = tr.PROJECTS
        tr.PROJECTS = tmp / "projects"
        tr.PROJECTS.mkdir()
        self._old_env = os.environ.get("STUDIO_ENGINE")
        self.proj = tmp / "proj"          # 席位 cwd 对应的会话目录（munged 名随意）
        self.seatA = self.proj / "aaaa1111-1111-7111-8111-111111111111.jsonl"
        self.seatB = self.proj / "bbbb2222-2222-7222-8222-222222222222.jsonl"

    def tearDown(self):
        tr.PROJECTS = self._old_projects
        if self._old_env is None:
            os.environ.pop("STUDIO_ENGINE", None)
        else:
            os.environ["STUDIO_ENGINE"] = self._old_env
        self._tmp.cleanup()

    # ---------- ① 有会话号走原路（claude 分支不动） ----------

    def test_with_session_uses_original_path(self):
        f = _write(tr.PROJECTS / "-share-x" / f"{'cccc3333-3333-7333-8333-333333333333'}.jsonl",
                   [_rec("user", "原路"), _rec("assistant", "好")])
        out = tr.build({"agent_session": f.stem, "engine": "claude", "cwd": ""})
        self.assertIsNotNone(out)
        self.assertEqual(out["session_state"], "active")
        self.assertEqual(out["session_file"], str(f))
        self.assertEqual([m["text"] for m in out["messages"]], ["原路", "好"])

    def test_with_session_missing_file_stays_fresh(self):
        sid = "dddd4444-4444-7444-8444-444444444444"
        out = tr.build({"agent_session": sid, "engine": "claude", "cwd": ""})
        self.assertEqual(out["session_state"], "fresh")
        self.assertEqual(out["messages"], [])

    # ---------- ② tao argv 锚：有文件直接绑，不串同目录别的席位 ----------

    def test_tao_anchor_binds_own_file_not_newer_neighbor(self):
        _write(self.seatB, [_rec("user", "B席的话"), _rec("assistant", "B回")])
        _write(self.seatA, [_rec("user", "A席的话"), _rec("assistant", "A回")])
        os.utime(self.seatB, (time.time() + 5, time.time() + 5))  # B 更新也不能串
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "/share/x",
                        "tao_session_file": str(self.seatA)})
        self.assertEqual(out["session_file"], str(self.seatA))
        self.assertEqual(out["messages"][0]["text"], "A席的话")

    # ---------- ③ /clear 轮换链（一跳与多跳），无关新文件不认 ----------

    def test_tao_chain_one_hop_after_clear(self):
        _write(self.seatA, [_rec("user", "清场前")])
        f2 = self.proj / "eeee5555-5555-7555-8555-555555555555.jsonl"
        _write(f2, [_clear_rec(str(self.seatA), str(f2)),
                    _rec("user", "清场后"), _rec("assistant", "好")])
        os.utime(self.seatA, (time.time() + 9, time.time() + 9))  # 旧文件 mtime 干扰无效
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "",
                        "tao_session_file": str(self.seatA)})
        self.assertEqual(out["session_file"], str(f2))
        self.assertEqual([m["text"] for m in out["messages"]], ["清场后", "好"])

    def test_tao_chain_multi_hop(self):
        f2 = self.proj / "eeee5555-5555-7555-8555-555555555555.jsonl"
        f3 = self.proj / "ffff6666-6666-7666-8666-666666666666.jsonl"
        _write(self.seatA, [_rec("user", "第一代")])
        _write(f2, [_clear_rec(str(self.seatA), str(f2)), _rec("user", "第二代")])
        _write(f3, [_clear_rec(str(f2), str(f3)), _rec("user", "第三代")])
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "",
                        "tao_session_file": str(self.seatA)})
        self.assertEqual(out["session_file"], str(f3))
        self.assertEqual(out["messages"][0]["text"], "第三代")

    # ---------- ④ argv 文件懒创建未生成 → fresh 空，绝不串同目录活跃文件 ----------

    def test_tao_anchor_missing_file_is_fresh_even_with_lively_neighbor(self):
        _write(self.seatB, [_rec("user", "B席活跃"), _rec("assistant", "B回")])
        os.utime(self.seatB, (time.time(), time.time()))
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "/share/x",
                        "tao_session_file": str(self.seatA)})
        self.assertEqual(out["session_state"], "fresh")
        self.assertEqual(out["messages"], [])
        self.assertIsNone(out["session_file"])

    # ---------- ⑤ 无锚＋tao 镜像 → 盲组（conversations 同口径）；定位不到回 None ----------

    def test_tao_blind_picks_recent_file_in_cwd_dir(self):
        os.environ["STUDIO_ENGINE"] = "tao"
        d = tr.PROJECTS / "-share-x"
        _write(d / "gggg7777-7777-7777-8777-777777777777.jsonl",
               [_rec("user", "盲组目标"), _rec("assistant", "好")])
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "/share/x"})
        self.assertIsNotNone(out)
        self.assertEqual(out["session_state"], "active")
        self.assertEqual(out["messages"][0]["text"], "盲组目标")

    def test_tao_blind_returns_none_when_only_stale(self):
        os.environ["STUDIO_ENGINE"] = "tao"
        d = tr.PROJECTS / "-share-x"
        _write(d / "gggg7777-7777-7777-8777-777777777777.jsonl", [_rec("user", "旧会话")])
        old = time.time() - (tr.LIVE_FALLBACK_S if hasattr(tr, "LIVE_FALLBACK_S") else 600) - 60
        p = d / "gggg7777-7777-7777-8777-777777777777.jsonl"
        os.utime(p, (old, old))
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "/share/x"})
        self.assertIsNone(out)

    def test_tao_blind_uses_conversations_same_gate(self):
        """盲组口径必须复用 conversations._looks_live_without_session（不另写一套）。"""
        import inspect
        src = inspect.getsource(tr._build_tao_blind)
        self.assertIn("_looks_live_without_session", src)
        self.assertIn("conversations", src)

    # ---------- ⑥ 非 tao 镜像、无锚 → 原样 None（claude 镜像行为不变） ----------

    def test_non_tao_image_without_anchor_returns_none(self):
        os.environ.pop("STUDIO_ENGINE", None)
        d = tr.PROJECTS / "-share-x"
        _write(d / "gggg7777-7777-7777-8777-777777777777.jsonl", [_rec("user", "新鲜")])
        out = tr.build({"agent_session": "", "engine": "claude", "cwd": "/share/x"})
        self.assertIsNone(out)

    # ---------- tao_chain_current 直测：未知目录／空目录安全 ----------

    def test_chain_on_missing_dir_returns_base(self):
        base = Path(self._tmp.name) / "nope" / "zzzz9999-9999-7999-8999-999999999999.jsonl"
        self.assertEqual(tr.tao_chain_current(base), base)


if __name__ == "__main__":
    unittest.main(verbosity=2)
