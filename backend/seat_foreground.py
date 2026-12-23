#!/usr/bin/env python3
"""席位前台判场与退场/启动序列（UX20-2a 规格 4 的唯一实现）。

backend/main.py 与 scripts/seed_sandbox.py 共用：实时前台进程表（pane.process_info）
是动作前判断的唯一依据——只有确认前台是活引擎（tao-agent／claude）才发 /exit；
已明确裸 shell（前台全部是 shell 进程）时跳过 /exit 与多余 Ctrl+C，即使快照还残留
agent 标记也不向 shell 打斜杠；前台是别的程序、空表或进程表读不到时不盲发退出或
启动命令；引擎退出后必须读到明确裸 shell 才敲新命令，等待用有界条件，不靠固定
睡眠认成功。

零 fastapi／零网络依赖（只用到传入的 herdr 客户端模块与 time），宿主单测可直接
导入验证（backend.main 需 fastapi，宿主跑不了属预期）。herdr 客户端模块由调用方
传入（生产传 backend.herdr_client，单测传打桩对象），本模块不做任何全局打桩。
"""

from __future__ import annotations

import time

ENGINE_NAMES = ("tao-agent", "claude")
SHELL_NAMES = {"bash", "sh", "dash", "ash", "zsh", "-bash", "-sh"}


def fg_names_fresh(hc, pane_id: str) -> list[str] | None:
    """前台进程表的进程名列表，每次新鲜读（不走 2 秒缓存那条）。
    读不到回 None——调用方按「没法确认现场」处理，不许向这一格发任何文本。"""
    try:
        info = hc.pane_process_info(pane_id)
    except Exception:  # noqa: BLE001 — 进程信息读不到＝没法确认
        return None
    procs = ((info or {}).get("process_info") or {}).get("foreground_processes")
    if not isinstance(procs, list):
        return None
    return [((p.get("name") or "").strip()) if isinstance(p, dict) else ""
            for p in procs]


def is_bare_shell(names: list[str] | None) -> bool:
    """明确裸 shell：前台进程表非空、且全部是 shell 进程。
    引擎在跑、别的程序在前台、空表（引擎刚退 shell 还没回）都不算。"""
    return bool(names) and all(n in SHELL_NAMES for n in names)


def engine_alive(names: list[str] | None) -> bool:
    """前台进程表里看得到活引擎吗（只看本函数入参，不看快照）。"""
    return bool(names) and any(n in ENGINE_NAMES for n in names)


def wait_bare_shell(hc, pane_id: str, timeout: float,
                    _sleep=time.sleep) -> bool:
    """有界条件等待：直到前台读到明确裸 shell 才算退净；进程表读不到（None）当
    没退；超时回 False。不靠固定睡眠认成功。"""
    deadline = time.monotonic() + timeout
    while True:
        if is_bare_shell(fg_names_fresh(hc, pane_id)):
            return True
        if time.monotonic() >= deadline:
            return False
        _sleep(0.4)


def exit_engine_confirmed(hc, pane_id: str, exit_wait: float,
                          _sleep=time.sleep) -> bool:
    """确认活引擎并送退场序列，直到前台明确回裸 shell。回 True＝已明确裸 shell
    （本来就在 shell 或引擎确认退出）；False＝现场没法确认／前台是别的程序／
    退不掉——调用方不许再向这一格发任何文本。

    每一轮动作前都新鲜重判现场（UX20-2a 首验补做）：强退各步前确认引擎仍在；
    等待超时后若已变裸 shell 不再发强退键；已变未知/其它程序则失败退出。
    第 1 轮 /exit＋回车；第 2 轮（重判确认引擎仍在才执行）回车确认＋双 Ctrl+C 强退。
    """
    for attempt in (0, 1):
        fg = fg_names_fresh(hc, pane_id)
        if fg is None:
            return False          # 进程表读不到：不发任何文本，真实未知不作成功
        if is_bare_shell(fg):
            return True           # 已明确裸 shell：不再发任何键
        if not engine_alive(fg):
            return False          # 前台是别的程序：不盲发退出
        if attempt == 0:
            hc.send_text(pane_id, "/exit")
            hc.send_keys(pane_id, "enter")
        else:
            # 没退：多半弹了「还有后台任务，确认退出」的框（第一项就是退出并停掉
            # 后台任务）——回车确认，再按两次 Ctrl+C 强制退出。
            # 复验窄补（2026-12-20）：每一次按键（回车后、两次 Ctrl+C 各自）前都
            # 新鲜重判现场——引擎已退（裸 shell）立即收手不再发后续键，不许把强退
            # 键打进已退的 shell；已变未知/其它程序则失败退出。
            hc.send_keys(pane_id, "enter")
            for _ in range(2):
                fg2 = fg_names_fresh(hc, pane_id)
                if fg2 is None or not engine_alive(fg2):
                    if is_bare_shell(fg2):
                        return True    # 引擎已退：不打 Ctrl+C，已是裸 shell
                    return False       # 未知/其它程序：失败退出，不再发键
                hc.send_keys(pane_id, "ctrl+c")
                _sleep(0.6)
        if wait_bare_shell(hc, pane_id, exit_wait, _sleep=_sleep):
            return True
    return False


def exit_and_run_once(hc, pane_id: str, cmd: list[str], exit_wait: float,
                      _sleep=time.sleep) -> bool:
    """让这一格的旧引擎退出，再在裸 shell 里敲新命令。回 True＝命令已敲进去；
    False＝没法确认安全现场或没退、没敲。与关席共用 exit_engine_confirmed 一条
    判场/退场路径。任何情况下启动命令不许被敲进还活着的引擎、也不许敲进
    没核实过的前台。"""
    if not exit_engine_confirmed(hc, pane_id, exit_wait, _sleep=_sleep):
        return False
    hc.pane_run(pane_id, cmd, timeout=30)
    return True
