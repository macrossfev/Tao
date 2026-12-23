#!/usr/bin/env python3
"""ENG-3 班单测（接着聊真做成，2026-12-18）：自研席位带会话号重拉之后，会话锚与读接口怎么认「当前会话」。

A  backend/transcript.py：tao_chain_current 按这一任 tao-agent 进程的启动时间滤掉旧后继——带会话号重拉后 argv
   文件是旧对话自己，它当初清场时留下的后继还在，不滤就会顺着旧链接走到后一场；不传启动时间照旧（第 01～06 条）。
   tao_current_session_id 连启动时间一起缓存（第 07 条）；读接口与锚同源（第 08 条）。
B  backend/main.py：前台进程表里取 pid（第 09 条）；/proc 读进程启动时间（第 10～11 条）；启动时间接到走链上
   （第 12 条）；快照里的自研会话锚（第 13 条）与读接口（第 14 条）都带上它。
C  scripts/claude_seat.sh：自研分支认第三个位置参数的会话号——文件在就续写那一份并带 --load-history，
   不在或号不像 UUID 照旧新起（第 15～18 条，含「怪号正好有同名文件也不续写」第 17b 条）。
   引擎里的载入器（tao-agent/src/history.rs）单测在 Rust 那边。
   接着聊流程本身的三条（重拉等锚、接错 502、超时 504）在 test_v0290_anchor.py 第 23 条一组。
纪律：不发 HTTP、不碰真实数据目录（全在临时目录里造会话文件）；跑法（容器内）：python3 tests/test_v0290_eng3.py。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import main as studio_main  # noqa: E402
from backend import transcript as tr  # noqa: E402

S_X = "aaaaaaaa-0000-0000-0000-000000000001"   # 旧对话（要续接的；argv 文件就是它）
S_Y = "aaaaaaaa-0000-0000-0000-000000000002"   # X 当初清场出来的后一场
S_Z = "aaaaaaaa-0000-0000-0000-000000000003"   # Y 的后继
S_P = "aaaaaaaa-0000-0000-0000-000000000004"   # 续接 X 之后又清场出来的新文件
S_Q = "aaaaaaaa-0000-0000-0000-000000000005"   # P 的后继
S_R = "aaaaaaaa-0000-0000-0000-000000000006"
E0 = datetime(2026, 12, 18, 1, 0, 0, tzinfo=timezone.utc).timestamp()
START = E0 + 300        # 这一任进程的启动时间（在 X→Y、Y→Z 两次清场之后）


def _iso(sec: float) -> str:
    return datetime.fromtimestamp(sec, timezone.utc).isoformat().replace("+00:00", "Z")


class _ChainBase(unittest.TestCase):
    """临时目录里造一条清场链：X → Y → Z（Y、Z 的文件头各有一条指回前文件的 clear 记录）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = Path(self._tmp.name) / "sess"
        self.d.mkdir()

    def _session(self, sid, head=None):
        """造一个会话文件；head＝(前文件, 清场纪元秒) 时文件头加一条 clear 记录。"""
        f = self.d / ("%s.jsonl" % sid)
        lines = []
        if head is not None:
            lines.append(json.dumps({"type": "clear", "timestamp": _iso(head[1]), "reason": "user /clear",
                                     "prev_file": str(head[0]), "new_file": str(f)}, ensure_ascii=False))
        lines.append(json.dumps({"type": "user", "timestamp": _iso(E0),
                                 "message": {"content": [{"type": "text", "text": "话"}]}}, ensure_ascii=False))
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f

    def _chain(self):
        x = self._session(S_X)
        y = self._session(S_Y, head=(x, E0 + 60))
        z = self._session(S_Z, head=(y, E0 + 120))
        return x, y, z


class TestAChain(_ChainBase):
    def test_01_normal_clear_follows_successors_of_this_process(self):
        x, y, z = self._chain()
        nb = E0 - 10                      # 进程在两次清场之前就起来了：后继都是它自己清的
        self.assertEqual(tr.tao_chain_current(x, nb), z)       # 一路跟到链尾
        self.assertEqual(tr.tao_chain_current(y, nb), Path(str(y)).parent / ("%s.jsonl" % S_Z))

    def test_02_not_before_none_keeps_old_behavior(self):
        x, _, _ = self._chain()
        self.assertEqual(tr.tao_chain_current(x), self.d / ("%s.jsonl" % S_Z))   # 一路走到链尾，与改前相同

    def test_03_resume_stops_at_old_conversation(self):
        x, _, _ = self._chain()
        self.assertEqual(tr.tao_chain_current(x, START), x)     # 旧链接是上一任进程清的，不跟

    def test_04_resume_then_clear_again_follows_new_successor(self):
        x, _, _ = self._chain()
        p = self._session(S_P, head=(x, E0 + 400))              # 续接 X 之后又清场（这一任进程清的）
        q = self._session(S_Q, head=(p, E0 + 500))
        self.assertEqual(tr.tao_chain_current(x, START), q)    # 这一任进程清的两跳都跟
        self.assertEqual(tr.tao_chain_current(x, E0 + 420), x)  # 进程在 P 之后才起来：P 也是上一任清的，不跟，停在 X
        self.assertEqual(tr.tao_chain_current(p, E0 + 420), q)
        q.unlink()
        self.assertEqual(tr.tao_chain_current(x, START), p)         # 只清了一次就停在 P

    def test_05_latest_among_fresh_successors_wins(self):
        x, _, _ = self._chain()
        self._session(S_P, head=(x, E0 + 400))
        self._session(S_R, head=(x, E0 + 450))                  # 星形：两个后继都是这一任清的，取清场时间新的
        self.assertEqual(tr.tao_chain_current(x, START), self.d / ("%s.jsonl" % S_R))

    def test_06_successor_without_known_time_is_treated_old(self):
        x, _, _ = self._chain()
        f = self.d / ("%s.jsonl" % S_R)
        f.write_text(json.dumps({"type": "clear", "reason": "x", "prev_file": str(x),
                                 "new_file": str(f)}, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(tr.tao_chain_current(x, START), x)    # 认不出清场时间的后继：给了启动时间就不跟
        self.assertEqual(tr.tao_chain_current(x), self.d / ("%s.jsonl" % S_Z))   # 不给启动时间照旧（Y 更早、在链上更远）

    def test_07_anchor_cache_tracks_not_before(self):
        x, _, z = self._chain()
        tr._TAO_CUR_CACHE.clear()
        self.addCleanup(tr._TAO_CUR_CACHE.clear)
        self.assertEqual(tr.tao_current_session_id(str(x)), S_Z)          # 不滤：走到链尾
        self.assertEqual(tr.tao_current_session_id(str(x), START), S_X)   # 同一份 argv 文件、换了一任进程：缓存必须失效
        calls = []
        with mock.patch.object(tr, "tao_chain_current", lambda p, nb=None: calls.append(nb) or z):
            self.assertEqual(tr.tao_current_session_id(str(x), START), S_X)   # 2 秒内同一任：走缓存，不再走链
        self.assertEqual(calls, [])

    def test_08_read_api_uses_same_rule(self):
        x, _, _ = self._chain()
        self.assertEqual(tr._build_tao(str(x), START)["session_id"], S_X)
        self.assertEqual(tr._build_tao(str(x))["session_id"], S_Z)
        self.assertEqual(tr._build_tao(str(x), E0 - 1)["session_id"], S_Z)


class TestBMain(unittest.TestCase):
    def test_09_argv_pid(self):
        fg = [{"name": "bash", "pid": 5, "argv": ["bash"]},
              {"name": "tao-agent", "pid": 4242, "argv": ["/usr/local/bin/tao-agent"]}]
        with mock.patch.object(studio_main, "pane_fg_processes", lambda pid: fg):
            self.assertEqual(studio_main._tao_argv_pid("P1"), 4242)
        for bad in ([], [{"name": "tao-agent", "argv": []}], [{"name": "tao-agent", "pid": "4242"}],
                    [{"name": "tao-agent", "pid": 0}]):
            with mock.patch.object(studio_main, "pane_fg_processes", lambda pid, b=bad: b):
                self.assertIsNone(studio_main._tao_argv_pid("P1"))

    def test_10_proc_start_epoch_parses_stat_after_last_paren(self):
        # 进程名里带空格和括号：必须从最后一个右括号之后数起；右括号后第 20 个字段是启动以来的滴答数
        stat = "4242 (tao (x) y) S " + " ".join(["0"] * 18 + ["500"]) + " 0 0\n"
        texts = {"/proc/4242/stat": stat, "/proc/stat": "cpu  1 2\nbtime 1000\nprocs_running 2\n"}

        def fake_open(path, *a, **k):
            if str(path) in texts:
                return io.StringIO(texts[str(path)])
            raise FileNotFoundError(path)
        hz = os.sysconf("SC_CLK_TCK") or 100
        with mock.patch("builtins.open", fake_open):
            self.assertAlmostEqual(studio_main._proc_start_epoch(4242), 1000 + 500 / hz)
            self.assertIsNone(studio_main._proc_start_epoch(77))   # 进程没了
        for bad in (None, -1, 0, "4242"):
            self.assertIsNone(studio_main._proc_start_epoch(bad))
        nob = {"/proc/4242/stat": stat, "/proc/stat": "cpu  1 2\n"}   # 没有 btime
        with mock.patch("builtins.open", lambda p, *a, **k: io.StringIO(nob[str(p)])):
            self.assertIsNone(studio_main._proc_start_epoch(4242))

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "需要 /proc（容器内跑）")
    def test_11_proc_start_epoch_on_a_live_process(self):
        got = studio_main._proc_start_epoch(os.getpid())
        self.assertIsInstance(got, float)
        self.assertGreater(got, 1_500_000_000)            # 是纪元秒，不是启动以来的滴答数
        self.assertGreaterEqual(time.time(), got)
        self.assertLess(time.time() - got, 3600)         # 本进程刚起来没多久

    def test_12_not_before_wires_pid_to_epoch(self):
        with mock.patch.object(studio_main, "pane_fg_processes", lambda pid: [{"name": "tao-agent", "pid": 4242}]), \
                mock.patch.object(studio_main, "_proc_start_epoch", lambda pid: 77.5 if pid == 4242 else None):
            self.assertEqual(studio_main._tao_not_before("P1"), 77.5)
        with mock.patch.object(studio_main, "pane_fg_processes", lambda pid: []), \
                mock.patch.object(studio_main, "_proc_start_epoch",
                                  lambda pid: None if pid is None else self.fail("前台没有 tao-agent 进程不该拿别的 pid 去读")):
            self.assertIsNone(studio_main._tao_not_before("P1"))

    def test_13_snapshot_passes_not_before_to_anchor(self):
        argv = Path(tempfile.mkdtemp()) / "sess" / "a.jsonl"
        argv.parent.mkdir()
        seen = []
        with mock.patch.object(studio_main, "pane_fg_engine", lambda pid: "tao"), \
                mock.patch.object(studio_main, "_tao_argv_session_file", lambda pid: str(argv)), \
                mock.patch.object(studio_main, "_tao_not_before", lambda pid: 123.5), \
                mock.patch.object(studio_main, "_tao_turn_active", lambda pid: False), \
                mock.patch.object(tr, "tao_current_session_id", lambda f, nb=None: seen.append((f, nb)) or S_X):
            pane = {"pane_id": "P1", "agent_session_value": "", "agent": None, "agent_status": "idle"}
            out = studio_main.pane_telemetry(pane, {"engine": "tao", "role_type": "solo", "model": "m", "effort": "high"})
        self.assertEqual(out["self_session_id"], S_X)
        self.assertEqual(seen, [(str(argv), 123.5)])    # 会话文件与启动时间一起交给走链


class TestCReadApi(_ChainBase):
    def test_14_read_api_same_rule_as_anchor(self):
        x, _, _ = self._chain()
        pane = {"pane_id": "P1", "label": "solo1", "ws_label": "w2", "agent_session_value": "", "engine": "tao",
                "agent": None, "agent_status": "idle", "cwd": "/share/solo1", "revision": 3}
        for nb, want in ((START, S_X), (None, S_Z)):
            with mock.patch.object(studio_main, "pane_meta", lambda pid: pane), \
                    mock.patch.object(studio_main.hc, "read_pane", lambda *a, **k: ""), \
                    mock.patch.object(studio_main, "parse", lambda raw: ("", "", [])), \
                    mock.patch.object(studio_main, "_tao_argv_session_file", lambda pid: str(x)), \
                    mock.patch.object(studio_main, "_tao_not_before", lambda pid, nb=nb: nb):
                out = studio_main.pane_payload("P1")
            self.assertEqual(out["session_id"], want)


class TestDLauncher(unittest.TestCase):
    """拉起器的自研分支认不认第三个位置参数：把脚本里引擎的绝对路径换成假的，真跑一遍，看引擎收到的参数。"""
    SID = "12345678-1234-1234-1234-123456789abc"

    def _launch(self, args, with_file, extra=()):
        """UX20-2b2 窄补：按产品真实布局拷闭包（scripts/＋backend 选址链），PATH 注入
        假 tao-agent／vault，不改产品 exec；两选址变量清空后显式注入临时根。"""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        root = BACKEND.parent                                   # 产品树根（scripts/＋backend/）
        shutil.copytree(root / "scripts", tmp / "scripts")      # tao_seat.sh＋seat_doc_prep.py 等真闭包
        shutil.copytree(root / "backend", tmp / "backend",
                        ignore=shutil.ignore_patterns("__pycache__"))  # 选址＋doc_prep 依赖
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        got = tmp / "args.txt"
        fake = bin_dir / "tao-agent"
        fake.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > \"" + str(got) + "\"\n", encoding="utf-8")
        fake.chmod(0o755)
        vault = bin_dir / "vault"
        vault.write_text("#!/usr/bin/env sh\nexit 1\n", encoding="utf-8")
        vault.chmod(0o755)
        seat = tmp / "seat"
        seat.mkdir()
        proj = tmp / "home" / "projects" / str(seat).replace("/", "-")   # 脚本里 pwd | sed 's|/|-|g'
        proj.mkdir(parents=True)
        if with_file:
            (proj / ("%s.jsonl" % self.SID)).write_text("", encoding="utf-8")
        for name in extra:                      # 另造的文件（相对会话目录；可以带 ../）
            p = proj / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("", encoding="utf-8")
        env = {k: v for k, v in os.environ.items()
               if k not in ("TAO_SEAT", "TAO_CONFIG_DIR", "CLAUDE_CONFIG_DIR")}
        env.update(STUDIO_ENGINE="tao", CLAUDE_CONFIG_DIR=str(tmp / "home"),
                   PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
        r = subprocess.run(["bash", str(tmp / "scripts" / "tao_seat.sh")] + args, cwd=seat, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return got.read_text(encoding="utf-8").split("\n")

    def _session_file(self, got):
        i = got.index("--session-file")
        return got[i + 1]

    def test_15_resume_with_file_passes_that_session_and_the_flag(self):
        got = self._launch(["m", "max", self.SID], with_file=True)
        self.assertTrue(self._session_file(got).endswith("/%s.jsonl" % self.SID), got)
        self.assertIn("--load-history", got)
        self.assertIn("/app/tao-skills", got)   # --skills-dir 照旧

    def test_16_resume_without_that_file_starts_fresh(self):
        got = self._launch(["m", "max", self.SID], with_file=False)
        self.assertFalse(self._session_file(got).endswith("/%s.jsonl" % self.SID), got)
        self.assertNotIn("--load-history", got)

    def test_17_no_sid_or_odd_sid_starts_fresh(self):
        for args in (["m", "max"], ["m", "max", "--role", "solo"], ["m", "max", "abc123"],
                     ["m", "max", "../../etc/passwd"]):
            got = self._launch(args, with_file=True)
            self.assertNotIn("--load-history", got, args)
            self.assertNotEqual(Path(self._session_file(got)).name, "%s.jsonl" % self.SID)

    def test_17b_odd_sid_with_a_matching_file_still_starts_fresh(self):
        # 号不像 UUID：哪怕会话目录里正好有同名文件（连 ../ 这种能走出会话目录的也算），也照旧新起——
        # 一个怪号不许把引擎指到别的文件上
        for sid, name in (("abc123", "abc123.jsonl"), ("../evil", "../evil.jsonl")):
            got = self._launch(["m", "max", sid], with_file=True, extra=[name])
            self.assertNotIn("--load-history", got, sid)
            self.assertNotEqual(Path(self._session_file(got)).name, "%s.jsonl" % Path(sid).name, sid)

    def test_18_resume_keeps_seat_flags(self):
        got = self._launch(["m", "max", self.SID, "--role", "solo", "--seat-label", "x"], with_file=True)
        self.assertTrue(self._session_file(got).endswith("/%s.jsonl" % self.SID), got)
        self.assertIn("--load-history", got)
        self.assertIn("--seat", got)


if __name__ == "__main__":
    unittest.main()
