#!/usr/bin/env python3
"""v0.25.0 单测·第 43 班线 C：changed_files 的五步算法（README 四十.12.5 线 C 的函数契约）.

纪律（同 test_v0250_ui_config）：不发 HTTP、不碰真实目录——git 仓库指到临时目录里现造的，
会话记录也是临时文件；changed_files 本身全程只读（不 add、不提交、不改文件）。

跑法（容器内）：python3 tests/test_v0250_conversation_files.py   （标准库 unittest；宿主跑不了属预期）
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND.parent))

from backend import conversation_files as cf  # noqa: E402
from backend import git_store as gs  # noqa: E402


def _git(args, cwd, ts=None):
    """测试夹具专用 git（造仓库、造提交）；changed_files 自己的 git 由它内部跑。"""
    env = dict(os.environ)
    if ts is not None:  # 造提交时间：author 与 committer 都钉住，%ct 才对得上
        d = f"@{ts} +0800"
        env["GIT_AUTHOR_DATE"] = d
        env["GIT_COMMITTER_DATE"] = d
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env,
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(f"夹具 git {' '.join(args)} 失败 rc={p.returncode}: {p.stderr.strip()[:200]}")
    return p


class _Base(unittest.TestCase):
    """GIT_ROOT 指到临时目录（当 /share）；走时还原模块变量。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._share = Path(self._tmp.name) / "share"
        self._share.mkdir()
        self._old = (gs.GIT_ROOT, gs.GIT_BIN)
        gs.GIT_ROOT = self._share

    def tearDown(self):
        gs.GIT_ROOT, gs.GIT_BIN = self._old
        self._tmp.cleanup()

    def init_repo(self):
        _git(["init", "-b", "main"], self._share)
        _git(["config", "user.name", "t"], self._share)
        _git(["config", "user.email", "t@t"], self._share)

    def commit(self, msg, ts):
        _git(["add", "-A"], self._share)
        _git(["commit", "-m", msg], self._share, ts=ts)

    def w(self, rel, text="x"):
        p = self._share / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p


def as_dict(files):
    return {f["path"]: f["change"] for f in files}


class TestMissingBounds(_Base):
    """①started／ended 缺一个 → ([], \"none\")。"""

    def test_missing_one_or_both(self):
        for a, b in ((None, 5), (5, None), (None, None)):
            self.assertEqual(cf.changed_files("cap1", a, b), ([], "none"))


class TestInRange(_Base):
    """②时间段里的提交：新增／改动／删除标记得对，别组不列，改名当新增。"""

    def test_add_modify_delete_rename(self):
        self.init_repo()
        self.w("cap1/a.txt", "v1")
        self.w("cap1/del.txt", "del-content")
        self.w("cap1/old.txt", "old-content")
        self.w("solo1/h.txt", "v1")
        self.commit("c0", 1000)
        # 区间里的提交 C1@2000：改、增、删、改名、别组也动（内容各不同，免得改名探测乱配对）
        (self._share / "cap1/a.txt").write_text("v2", encoding="utf-8")
        self.w("cap1/new.txt", "new-content")
        _git(["rm", "-q", "cap1/del.txt"], self._share)
        _git(["mv", "cap1/old.txt", "cap1/ren.txt"], self._share)
        (self._share / "solo1/h.txt").write_text("v2", encoding="utf-8")
        self.commit("c1", 2000)
        files, src = cf.changed_files("cap1", 1001, 2001)
        self.assertEqual(src, "git")
        self.assertEqual(as_dict(files), {
            "cap1/a.txt": "M", "cap1/del.txt": "D",
            "cap1/new.txt": "A", "cap1/ren.txt": "A"})
        self.assertEqual([f["path"] for f in files],
                         ["cap1/a.txt", "cap1/del.txt", "cap1/new.txt", "cap1/ren.txt"])
        self.assertNotIn("solo1/h.txt", as_dict(files))          # 别组的变了不列
        self.assertNotIn("cap1/old.txt", as_dict(files))      # 改名当新增（旧路径不出）

    def test_empty_when_nothing_in_range(self):
        self.init_repo()
        self.w("cap1/a.txt")
        self.commit("c0", 4000)
        # 区间在唯一提交之前、宽限窗也够不着它（ended+1800=2700 < 4000）：A 当空树、B 取不到 → 退回 A，全空
        files, src = cf.changed_files("cap1", 500, 900)
        self.assertEqual(src, "none")
        self.assertEqual(files, [])


class TestCommitWindow(_Base):
    """②B 的宽限：结束后 1800 秒内的提交算，之外的就算了。"""

    def test_commit_beyond_window_excluded(self):
        self.init_repo()
        self.w("cap1/a.txt")
        self.commit("c0", 1000)          # A：开始前最后一个
        self.w("cap1/b.txt")
        self.commit("c1", 2000)          # 区间里
        self.w("cap1/c.txt")
        self.commit("c2", 6000)          # ended+1800=3801 之外
        files, src = cf.changed_files("cap1", 1001, 2001)
        self.assertEqual(src, "git")
        self.assertEqual(as_dict(files), {"cap1/b.txt": "A"})   # 只有 c1 的

    def test_commit_inside_window_included(self):
        self.init_repo()
        self.w("cap1/a.txt")
        self.commit("c0", 1000)
        self.w("cap1/b.txt")
        self.commit("c1", 2000)
        self.w("cap1/c.txt")
        self.commit("c2", 3001)          # ended+1800=3801 之内 → 也算进 B
        files, src = cf.changed_files("cap1", 1001, 2001)
        self.assertEqual(src, "git")
        self.assertEqual(as_dict(files), {"cap1/b.txt": "A", "cap1/c.txt": "A"})


class TestUncommittedMerged(_Base):
    """③git 里没有结果、ended 离现在不到 3600 秒 → 工作区没存的改动并进来。"""

    def test_worktree_changes_merged(self):
        self.init_repo()
        self.w("cap1/a.txt", "v1")
        self.w("cap1/del.txt")
        self.commit("c0", int(time.time()) - 300)
        (self._share / "cap1/a.txt").write_text("v2", encoding="utf-8")   # 改了没存
        (self._share / "cap1/del.txt").unlink()                            # 删了没存
        self.w("cap1/new.txt")                                             # 新的没存
        files, src = cf.changed_files("cap1", int(time.time()) - 200, int(time.time()) - 30)
        self.assertEqual(src, "git")
        self.assertEqual(as_dict(files), {
            "cap1/a.txt": "M", "cap1/del.txt": "D", "cap1/new.txt": "A"})

    def test_old_ended_not_merged(self):
        """ended 早过 3600 秒窗口：工作区再有改动也不并（②为空 → ⑤）。"""
        self.init_repo()
        self.w("cap1/a.txt", "v1")
        self.commit("c0", 1000)
        (self._share / "cap1/a.txt").write_text("v2", encoding="utf-8")
        files, src = cf.changed_files("cap1", 1001, int(time.time()) - 7200)
        self.assertEqual(src, "none")
        self.assertEqual(files, [])

    def test_repo_without_commits(self):
        """仓库还没打过提交（git 里没有）：工作区改动直接并进来。"""
        self.init_repo()
        self.w("cap1/x.txt")
        self.w("solo1/y.txt")
        files, src = cf.changed_files("cap1", int(time.time()) - 120, int(time.time()) - 60)
        self.assertEqual(src, "git")
        self.assertEqual(as_dict(files), {"cap1/x.txt": "A"})
        self.assertNotIn("solo1/y.txt", as_dict(files))


def sess_file(tmp, lines):
    p = Path(tmp) / "sess.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def tool_use(name, path):
    return '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"%s","input":{"file_path":"%s"}}]}}' % (name, path)


class TestTranscriptFallback(_Base):
    """④git 不可用 → 从会话记录里列：Write 记 A、Edit 记 M、只留本组的、去重。"""

    def setUp(self):
        super().setUp()
        gs.GIT_ROOT = Path(self._tmp.name) / "no-such-share"   # 仓库不在 → git 通道必退
        self._root = str(gs.GIT_ROOT)

    def test_transcript_listing(self):
        sf = sess_file(self._tmp.name, [
            tool_use("Write", self._root + "/cap1/w.txt"),
            tool_use("Edit", self._root + "/cap1/e.txt"),
            tool_use("MultiEdit", self._root + "/cap1/e.txt"),      # 与上一条去重，仍 M
            tool_use("Write", self._root + "/cap1/w.txt"),          # 与首条去重，仍 A
            tool_use("Edit", self._root + "/cap1/w.txt"),           # A 优先于 M
            tool_use("NotebookEdit", self._root + "/cap1/nb.ipynb"),
            tool_use("Edit", self._root + "/solo1/h.txt"),             # 别组的：丢
            tool_use("Edit", self._tmp.name + "/outside/o.txt"),      # 仓库外：丢
            tool_use("Bash", self._root + "/cap1/cmd.txt"),         # 非写类工具：丢
            "not json",                                               # 坏行：跳过
        ])
        files, src = cf.changed_files("cap1", 1, 2, sf)
        self.assertEqual(src, "transcript")
        self.assertEqual(files, [{"path": "cap1/e.txt", "change": "M"},
                                 {"path": "cap1/nb.ipynb", "change": "M"},
                                 {"path": "cap1/w.txt", "change": "A"}])
        files, src = cf.changed_files("solo1", 1, 2, sf)
        self.assertEqual((files, src), ([{"path": "solo1/h.txt", "change": "M"}], "transcript"))

    def test_relative_paths_expand_to_group(self):
        """相对路径按 /share/<group>/ 展开；展开后不在本组的照旧丢。"""
        sf = sess_file(self._tmp.name, [
            tool_use("Write", "notes/x.md"),          # → /share/cap1/notes/x.md，记 A
            tool_use("Edit", "../solo1/x.md"),         # 展开后落别组 → 丢
        ])
        files, src = cf.changed_files("cap1", 1, 2, sf)
        self.assertEqual(src, "transcript")
        self.assertEqual(files, [{"path": "cap1/notes/x.md", "change": "A"}])

    def test_no_transcript_means_none(self):
        self.assertEqual(cf.changed_files("cap1", 1, 2, None), ([], "none"))          # 没给记录
        sf = sess_file(self._tmp.name, [tool_use("Bash", self._root + "/cap1/a.txt")])
        self.assertEqual(cf.changed_files("cap1", 1, 2, sf), ([], "none"))            # 记录里没有写类工具
        self.assertEqual(cf.changed_files("cap1", 1, 2, self._tmp.name + "/gone.jsonl"), ([], "none"))  # 文件不在


class TestGitEmptyFallsToTranscript(_Base):
    """④新触发：git 可用但这一招查出是空（区间无提交、工作区干净）→ 也去读会话记录。"""

    def test_empty_git_reads_transcript(self):
        self.init_repo()
        self.w("cap1/a.txt", "v1")
        self.commit("c0", 1000)                    # 唯一提交在区间与宽限窗之外
        sf = sess_file(self._tmp.name, [
            tool_use("Write", str(self._share) + "/cap1/t.txt"),
            tool_use("Write", str(self._share) + "/solo1/h.txt"),
        ])
        files, src = cf.changed_files("cap1", int(time.time()) - 120, int(time.time()) - 60, sf)
        self.assertEqual(src, "transcript")
        self.assertEqual(files, [{"path": "cap1/t.txt", "change": "A"}])


class TestGitBinBroken(_Base):
    """git 命令抛异常（GIT_BIN 指到不存在的命令）→ 不抛，退到下一招（会话记录）。"""

    def test_falls_through_to_transcript(self):
        self.init_repo()
        self.w("cap1/a.txt")
        self.commit("c0", int(time.time()) - 300)
        gs.GIT_BIN = "/no-such-git-binary"
        sf = sess_file(self._tmp.name, [tool_use("Write", str(self._share) + "/cap1/a.txt")])
        files, src = cf.changed_files("cap1", int(time.time()) - 200, int(time.time()) - 30, sf)
        self.assertEqual(src, "transcript")
        self.assertEqual(files, [{"path": "cap1/a.txt", "change": "A"}])


class TestReadOnly(_Base):
    """全程只读：跑完 changed_files 后工作区与 git 元数据不变、无暂存。"""

    def test_nothing_written(self):
        self.init_repo()
        self.w("cap1/a.txt", "v1")
        self.commit("c0", 1000)
        (self._share / "cap1/a.txt").write_text("v2", encoding="utf-8")   # 留个没存的改动
        before = _git(["status", "--porcelain"], self._share).stdout
        head_before = _git(["rev-parse", "HEAD"], self._share).stdout
        cf.changed_files("cap1", 1001, 2001)      # 正常路径
        cf.changed_files("cap1", 1001, 2001, self._tmp.name + "/no.jsonl")   # 走 transcript 的路径
        self.assertEqual(_git(["status", "--porcelain"], self._share).stdout, before)
        self.assertEqual(_git(["rev-parse", "HEAD"], self._share).stdout, head_before)
        self.assertFalse((_git(["diff", "--cached", "--name-only"], self._share)).stdout.strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
