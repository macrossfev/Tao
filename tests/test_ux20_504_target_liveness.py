#!/usr/bin/env python3
"""UX20-504-FIX1（2026-12-20）：发话唤醒探活只认目标 pane 前台进程（隔离单测）。

背景：旧 _tao_agent_alive 扫全 /proc 找 _TAO_BIN 绝对路径子串，实际引擎 argv0 为
裸名 tao-agent 时漏认 → 5917 真实发话 504（W/504-diag1 E10/E11）。修法：探活接
pane_id，经 pane_fg_engine==tao（pane_fg_processes 查该格前台 name）；首查与轮询
只认同一目标格，首查前与拉起后清目标格 _fg_proc_cache。

隔离：临时 APP_DIR 夹具（同 test_v0240._make_test_app_dir）＋SEATS_PATH 指 temp；
mock 只在底层边界（herdr RPC＝pane_process_info、发键＝_exit_and_run、时钟＝
time.monotonic/asyncio.sleep、审计＝audit），探活判据（pane_fg_processes/
pane_fg_engine/_tao_agent_alive）跑真实现；假时钟不真等 45 秒；零真实 RPC、
零真实模型、零键盘事件、零 docker。

负例复跑：UX504_ISO_ROOT 指到装有旧判据的隔离 backend 副本时，本文件同用例
应红（活席被重启、唤醒超时），证明用例能抓旧缺陷；缺省跑真源应绿。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent


def _make_test_app_dir() -> Path:
    """临时 APP_DIR 夹具（形状同 test_v0240._make_test_app_dir，就地自带：
    本文件要先定 PKG_ROOT 再导 backend.main，不能借 test_v0240 的模块级导入——
    那会把真源 backend.main 抢先进 sys.modules，隔离副本（UX504_ISO_ROOT）永远轮不上）。"""
    app = Path(tempfile.mkdtemp(prefix="tao-test-app-"))
    (app / "VERSION").write_text("0.29.2-test", encoding="utf-8")
    (app / "product.json").write_text('{"slug": "tao"}', encoding="utf-8")
    for d in ("frontend/vendor/novnc", "static/installers", "data", "packs"):
        (app / d).mkdir(parents=True, exist_ok=True)
    (app / "static" / "installers" / "manifest.json").write_text(
        '[{"id": "winfsp", "filename": "winfsp-2.1.msi", "sha256": "%s", '
        '"bytes": 3}]' % ("a" * 64), encoding="utf-8")
    return app


# 先定进包根（缺省＝真源仓库根；UX504_ISO_ROOT＝旧判据隔离副本目录，负例复跑用），
# 再导 backend.main——顺序反了会吃进 sys.modules 里先到的那个。
PKG_ROOT = Path(os.environ.get("UX504_ISO_ROOT", str(TESTS_DIR.parent))).resolve()
if str(PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(PKG_ROOT))

os.environ["APP_DIR"] = str(_make_test_app_dir())
try:
    from backend import main as studio_main  # noqa: E402
    _deps_ok = True
except Exception as _e:  # noqa: BLE001 — 缺 fastapi 等真依赖时跳过（异常原文交差）
    _deps_ok = False
    _deps_err = repr(_e)

TARGET = "w6:p2"
OTHER = "w6:p3"

TAO_BARE = {"name": "tao-agent", "pid": 17371, "argv": ["tao-agent", "--seat", "s1"]}
TAO_ABS = {"name": "tao-agent", "pid": 17372,
           "argv": ["/usr/local/bin/tao-agent", "--seat", "s1"]}
BASH = {"name": "bash", "pid": 100, "argv": ["/bin/bash"]}
SH_SUBSTR = {"name": "sh", "pid": 101,
             "argv": ["sh", "-c", "exec /usr/local/bin/tao-agent --serve"]}
PY_SUBSTR = {"name": "python3", "pid": 102,
             "argv": ["python3", "/opt/x/tao-agent", "--mode", "worker"]}


class _World:
    """herdr RPC 边界假体：pane_process_info 按格发前台表，记录每次查询的 pane id。"""

    def __init__(self):
        self.fg: dict[str, list] = {}
        self.raises: set[str] = set()
        self.queries: list[str] = []

    def pane_process_info(self, pid: str):
        self.queries.append(pid)
        if pid in self.raises:
            raise RuntimeError("herdr rpc down")
        return {"process_info": {"foreground_processes": self.fg.get(pid, [])}}


class _Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def monotonic(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class _FakeAsyncio:
    """asyncio 边界假体：sleep 瞬回＋推假时钟（不真等）；to_thread 走真 asyncio。"""

    def __init__(self, clock: _Clock, real):
        self._clock = clock
        self._real = real
        self.sleeps: list[float] = []

    async def sleep(self, dt: float) -> None:
        self.sleeps.append(dt)
        self._clock.advance(dt)

    def to_thread(self, fn, *a, **kw):
        return self._real.to_thread(fn, *a, **kw)


class _TimeProxy:
    def __init__(self, clock: _Clock, real):
        self._clock = clock
        self._real = real

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def __getattr__(self, name):
        return getattr(self._real, name)


def _tao_meta(pane_id: str = TARGET, **kw) -> dict:
    meta = {"pane_id": pane_id, "engine": "tao", "role_type": "footman",
            "seat_key": "", "cwd": "/app/workspace"}
    meta.update(kw)
    return meta


@unittest.skipUnless(_deps_ok, f"宿主缺真依赖，跳过：{_deps_err if not _deps_ok else ''}")
class TestTargetLiveness(unittest.TestCase):
    """探活判据与 _ensure_awake 实控制流（真实现＋边界假体）。"""

    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.world = _World()
        self.clock = _Clock()
        self.launch_calls: list[tuple] = []
        self.launch_hook = None          # _exit_and_run 成功后的世界翻转钩子
        self.launch_ret = True

        def _fake_launch(pane_id: str, cmd: list) -> bool:
            self.launch_calls.append((pane_id, list(cmd)))
            if self.launch_hook is not None:
                self.launch_hook()
            return self.launch_ret

        self.fake_asyncio = _FakeAsyncio(self.clock, asyncio)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        s = self.stack
        s.enter_context(mock.patch.object(studio_main, "hc", self.world))
        s.enter_context(mock.patch.object(studio_main, "audit", lambda *a, **k: None))
        s.enter_context(mock.patch.object(studio_main, "get_snapshot", lambda **k: None))
        s.enter_context(mock.patch.object(studio_main, "_exit_and_run", _fake_launch))
        s.enter_context(mock.patch.object(studio_main, "SEATS_PATH",
                                          Path(self.td.name) / "seats.json"))
        s.enter_context(mock.patch.object(studio_main, "asyncio", self.fake_asyncio))
        s.enter_context(mock.patch.object(studio_main, "time",
                                          _TimeProxy(self.clock, __import__("time"))))
        s.enter_context(mock.patch.dict(os.environ, {"STUDIO_ENGINE": "tao"}))
        studio_main._fg_proc_cache.clear()
        studio_main._tao_argv_cache.clear()
        self.iso = hasattr(studio_main, "_ISO_PROC_INJECT")   # 隔离旧判据副本带假 /proc 注入口
        if self.iso:
            studio_main._ISO_PROC_INJECT = {}   # 默认空假 /proc：负例复跑真实宿主进程零读取
            self.addCleanup(setattr, studio_main, "_ISO_PROC_INJECT", {})

    def _prime(self, pane_id: str, procs: list) -> None:
        """装一个场景（首验窄补）：真源走 hc 假体；隔离旧判据走假 /proc 注入（旧判据
        pane 盲，同场景如实翻译成 /proc cmdline：tao-agent/sh/python 连 argv 原文，
        bash 不留痕迹——与容器实况等价）。两边都清目标格前台缓存＋查询记录，
        保证本场景真的到过 RPC，不吃上一场景缓存。"""
        studio_main._fg_proc_cache.pop(pane_id, None)
        self.world.queries.clear()
        self.world.fg[pane_id] = [dict(p) for p in procs]
        if self.iso:
            m: dict[str, bytes] = {}
            n = 17371
            for p in procs:
                if (p.get("name") or "") == "bash":
                    continue
                argv = [str(a) for a in (p.get("argv") or [])]
                m[str(n)] = ("\x00".join(argv) + "\x00").encode()
                n += 1
            studio_main._ISO_PROC_INJECT = m

    def _rpc_reached(self, pane_id: str) -> None:
        """断言本场景真的到过 RPC（真源模式专用；隔离旧判据走假 /proc 不经 hc，跳过）。"""
        if not self.iso:
            self.assertIn(pane_id, self.world.queries, "本场景必须真到过 RPC")

    # ---- 探活判据（真实现，只 mock RPC 边界）----

    def test_alive_by_name_bare_and_absolute_argv0(self):
        """目标活：argv0 裸名／绝对路径都由 name=tao-agent 识别（不经参数）。"""
        for proc in (TAO_BARE, TAO_ABS):
            with self.subTest(argv0=proc["argv"][0]):
                self._prime(TARGET, [dict(proc)])
                self.assertTrue(studio_main._tao_agent_alive(TARGET))
                self.assertEqual(studio_main.pane_fg_engine(TARGET), "tao")
                self._rpc_reached(TARGET)

    def test_substring_args_do_not_make_engine(self):
        """sh/python 参数里仅含 tao-agent 路径不认引擎——旧 /proc 子串匹配的反例。"""
        for proc, what in ((SH_SUBSTR, "sh -c '…tao-agent…'"),
                           (PY_SUBSTR, "python3 跑 tao-agent 路径")):
            with self.subTest(what=what):
                self._prime(TARGET, [dict(proc)])
                self.assertFalse(studio_main._tao_agent_alive(TARGET),
                                 f"{what} 不能算引擎活")
                self._rpc_reached(TARGET)

    def test_other_pane_alive_does_not_count(self):
        """目标 shell 但别格活：目标不算活，唤醒只查目标格。"""
        self._prime(OTHER, [dict(TAO_BARE)])
        self.assertTrue(studio_main._tao_agent_alive(OTHER))
        self._prime(TARGET, [dict(BASH)])
        self.world.fg[OTHER] = [dict(TAO_BARE)]   # world 侧保留别席活
        if self.iso:   # 旧判据 pane 盲：假 /proc 按场景定格为「别席裸名引擎」
            studio_main._ISO_PROC_INJECT = {"17371": b"tao-agent\x00--seat\x00other\x00"}
        self.assertFalse(studio_main._tao_agent_alive(TARGET))
        self._rpc_reached(TARGET)
        self.world.queries.clear()   # 只核 _ensure_awake 自己查过谁
        with self.assertRaises(Exception) as ctx:
            asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertEqual(getattr(ctx.exception, "status_code", None), 504)
        self.assertFalse([q for q in self.world.queries if q != TARGET],
                         "唤醒轮询只许查目标 pane")

    def test_missing_or_metadata_failure_not_alive(self):
        """目标不存在／元数据失败：不算活，收 504 原失败路径；空 pane 显式拒绝且零 RPC。"""
        self.world.raises = {TARGET}
        self._prime(TARGET, [])
        self.assertFalse(studio_main._tao_agent_alive(TARGET), "RPC 失败不算活")
        self.world.raises.clear()
        self._prime(TARGET, [])
        self.assertFalse(studio_main._tao_agent_alive(TARGET), "前台表为空不算活")
        self._rpc_reached(TARGET)
        self._prime("", [dict(TAO_BARE)])   # 空 pane 即使 RPC 误报 tao 也必须拒绝
        self.assertFalse(studio_main._tao_agent_alive(""), "空 pane_id 显式拒绝")
        self.assertNotIn("", self.world.queries, "空 pane 不许触发任何 RPC")
        self._prime(TARGET, [])
        self.world.raises = {TARGET}
        with self.assertRaises(Exception) as ctx:
            asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertEqual(getattr(ctx.exception, "status_code", None), 504)

    # ---- _ensure_awake 控制流 ----

    def test_alive_target_not_restarted(self):
        """目标活（裸名）：不进唤醒路径、不发键。"""
        self.world.fg = {TARGET: [dict(TAO_BARE)]}
        out = asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertEqual(out, {"awoke": False})
        self.assertEqual(self.launch_calls, [], "活席不许重启")

    def test_stale_fg_cache_not_trusted_before_first_probe(self):
        """首查前清缓存：旧前台缓存说 shell、实况是 tao-agent 时不得误杀活席。"""
        self.world.fg = {TARGET: [dict(TAO_BARE)]}
        stale = ([dict(BASH)], self.clock.monotonic() - 0.2)
        studio_main._fg_proc_cache[TARGET] = stale
        with mock.patch.object(studio_main, "_FG_PROC_TTL", 60.0):
            out = asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertEqual(out, {"awoke": False}, "陈旧缓存不得盖过实况")
        self.assertEqual(self.launch_calls, [], "活席不许因旧缓存重启")

    def test_wake_poll_ends_when_target_tao_appears(self):
        """目标唤醒后前台出现 tao-agent：首轮即判就绪（缓存已清，不吃旧快照）。"""
        self.world.fg = {TARGET: [dict(BASH)]}
        stale = ([dict(BASH)], self.clock.monotonic() - 0.2)
        studio_main._fg_proc_cache[TARGET] = stale
        self.launch_hook = lambda: self.world.fg.update({TARGET: [dict(TAO_BARE)]})
        with mock.patch.object(studio_main, "_FG_PROC_TTL", 60.0):
            out = asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertTrue(out.get("awoke"))
        self.assertEqual(out.get("agent_status"), "idle")
        self.assertEqual([p for p, _ in self.launch_calls], [TARGET])
        self.assertEqual(self.fake_asyncio.sleeps, [2.0], "首轮轮询就该看到目标格 tao")

    def test_target_never_up_still_504_and_timeout_not_extended(self):
        """目标一直没起来：仍 504，且等待上限不扩（假时钟 45s 内收敛）。"""
        self.world.fg = {TARGET: [dict(BASH)]}
        t0 = self.clock.monotonic()
        with self.assertRaises(Exception) as ctx:
            asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertEqual(getattr(ctx.exception, "status_code", None), 504)
        elapsed = self.clock.monotonic() - t0
        self.assertGreaterEqual(elapsed, studio_main.WAKE_TIMEOUT - 2.0)
        self.assertLessEqual(elapsed, studio_main.WAKE_TIMEOUT + 2.0,
                             "唤醒超时不许扩大")

    def test_launch_failure_keeps_504_path(self):
        """旧引擎退不出（发键失败）：原 504 收敛，不解除状态门。"""
        self.world.fg = {TARGET: [dict(BASH)]}
        self.launch_ret = False
        with self.assertRaises(Exception) as ctx:
            asyncio.run(studio_main._ensure_awake(_tao_meta()))
        self.assertEqual(getattr(ctx.exception, "status_code", None), 504)

    # ---- 非 Tao 原分支保持 ----

    def test_non_tao_claude_branch_preserved(self):
        """STUDIO_ENGINE≠tao：claude 判定与 pane_meta 轮询原样（探活不旁入）。"""
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STUDIO_ENGINE", None)
            self.world.fg = {TARGET: [dict(TAO_BARE)]}   # 别格有 tao-agent 也不影响 claude 判定
            # (a) claude 在跑：不动
            meta = {"pane_id": TARGET, "engine": "claude", "agent": "claude",
                    "agent_session_value": "s-1", "seat_key": ""}
            self.assertEqual(asyncio.run(studio_main._ensure_awake(meta)), {"awoke": False})
            self.assertEqual(self.launch_calls, [])
            # (b) claude 裸 shell（agent 缺、无会话）：走 pane_meta 轮询等 idle
            meta = {"pane_id": TARGET, "engine": "claude", "agent": "",
                    "agent_session_value": "", "seat_key": ""}
            with mock.patch.object(studio_main, "pane_meta",
                                   lambda pid: {"agent_status": "idle"}):
                out = asyncio.run(studio_main._ensure_awake(meta))
            self.assertTrue(out.get("awoke"))
            self.assertEqual(out.get("agent_status"), "idle")


if __name__ == "__main__":
    unittest.main()
