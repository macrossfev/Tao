#!/usr/bin/env python3
"""在容器隔离 herdr 内建精准 3 空间 7 窗体（v0.5），全部热启真引擎，零假人。

编制（v0.5：mock_agent.py 彻底退役；UX20-2b1 起 engine 值域 tao|stopped，
旧 claude 输入兼容归一 tao；
v0.7：全部席位 cwd 改指 /share/<组>，Syncthing 双向同步的用户数据区）：
- 上段 core：
  - cap1   （team）队长 cap1＝tao glm-5.4[1m] high（cwd /share/cap1）；
           footman tab 2 列分屏 footman1、footman2＝tao glm-5.3-flash[1m] max（同 /share/cap1）
  - solo1  （solo）单体 solo1＝tao glm-5.4[1m] high（cwd /share/solo1）
- 下段 utility：
  - Resident（resident）vnc、wiki、mechanics＝tao glm-5.3-flash[1m] high（cwd /share/resident）

节奏：7 个真引擎席位顺序小批拉起（每席间隔 1.5s 防瞬间 CPU 尖峰），
全部拉起后轮询最多 60s 等钩子上报就绪（agent_status==idle）。
幂等：已存在同名 workspace/tab/席位则跳过创建；对席位 pane 先 /exit 再双 Ctrl+C 再
pane run，保证可重复 reset。seats.json 以 ws_label/pane_label 为键；
workspaces.json 持久化 ws_label -> {ws_type, group}。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, "/app")
from backend import herdr_client as hc  # noqa: E402
from backend import sandbox_docs as sd  # noqa: E402
from backend import seat_foreground as sf  # noqa: E402
from backend.engine_norm import norm_engine  # noqa: E402  UX20-2b1：engine 归一唯一入口

SEATS_PATH = "/app/data/seats.json"
WORKSPACES_PATH = "/app/data/workspaces.json"

CAP4 = {"engine": "tao", "model": "glm-5.4[1m]", "effort": "high"}
FT_MAX = {"engine": "tao", "model": "glm-5.3-flash[1m]", "effort": "max"}
RES_HIGH = {"engine": "tao", "model": "glm-5.3-flash[1m]", "effort": "high"}

# 精准 3 空间 7 窗体（全部热启真引擎）；v0.7 cwd 全改指 /share/<组>（双向同步区）
# (workspace, ws_type, group, [(tab_label, seat_label, role, engine_cfg, cwd)])
CAP1_FOOTMAN_CWD = "/share/cap1"
PLAN = [
    ("cap1", "team", "core", [
        ("cap1", "cap1", "captain", CAP4, "/share/cap1"),
        ("footman", "footman1", "footman", FT_MAX, CAP1_FOOTMAN_CWD),
        ("footman", "footman2", "footman", FT_MAX, CAP1_FOOTMAN_CWD),
    ]),
    ("solo1", "solo", "core", [
        ("solo1", "solo1", "solo", CAP4, "/share/solo1"),
    ]),
    ("Resident", "resident", "utility", [
        ("vnc", "vnc", "resident", RES_HIGH, "/share/resident"),
        ("wiki", "wiki", "resident", RES_HIGH, "/share/resident"),
        ("mechanics", "mechanics", "resident", RES_HIGH, "/share/resident"),
    ]),
]

# cap1 footman tab 第 2 格：footman1 右分（2 列布局）
FOOTMAN2_SPLIT = ("footman2", "right")

# v0.7 组级说明预置：按组落 /share/<组>/Tao.md（UX20-1 改正名并幂等迁移，
# 旧名文件由写入口无损迁移；组级说明，同组席位共享一份；
# 不再在 /app/workspace/ 下建任何目录，旧目录保留不删）
DOCS = [
    ("/share/cap1", "team", "cap1"),
    ("/share/solo1", "solo", "solo1"),
    ("/share/resident", "resident", "Resident"),
]

LAUNCH_GAP = 1.5   # 每席拉起间隔（秒），防瞬间 CPU 尖峰
READY_WAIT = 60    # 全部拉起后等钩子上报就绪上限（秒）


def run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(args, capture_output=True, text=True, timeout=90)
    if check and p.returncode != 0:
        print(f"[seed] FAIL {' '.join(args[:4])}: rc={p.returncode} "
              f"out={p.stdout.strip()[:200]} err={p.stderr.strip()[:200]}", file=sys.stderr)
        sys.exit(1)
    return p


def snapshot() -> dict:
    data = json.loads(run(["herdr", "api", "snapshot"]).stdout)
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        inner = data["result"]
        data = inner.get("snapshot", inner)
    return data


def seat_cmd(engine: str, model: str = "", effort: str = "",
             role: str = "", label: str = "") -> list[str]:
    # UX20-2b1：规范 tao 与旧 claude 输入都走 tao_seat.sh（旧配置输入同样可拉起，
    # 不能只改出厂常量）；stopped／shell／其它值仍是空 bash 占位。
    if norm_engine(engine, "") == "tao":
        # 拉起器脚本转发 model/effort：pane run 拼 argv 无引号转发（实测坑）
        # DEV-TAO-3：角色/席位标签走旗标 --role/--seat-label——tao 拉起器按它们
        # ＋绑定表解析唯一座位号（--seat 传座位号不传目录名）；位置参数会与
        # 第 3 位的会话号冲突（开机新拉无会话号时整体左移）。
        # UX20-2a：拉起器改 tao_seat.sh——原生唯一拉起器，无默认/回退 exec claude。
        cmd = ["bash", "/app/scripts/tao_seat.sh", model, effort]
        if role:
            cmd += ["--role", role]
        if label:
            cmd += ["--seat-label", label]
        cmd.append("--restore-seat")
        return cmd
    # v0.5：stopped（休眠 0 内存）与 shell 都是空 bash 占位；假人彻底退役
    return ["bash"]


def fresh_pane(ws_id: str, tab_label: str) -> str | None:
    s = snapshot()
    t = next((t for t in s.get("tabs", [])
              if t.get("workspace_id") == ws_id and t.get("label") == tab_label), None)
    if not t:
        return None
    for pn in s.get("panes", []):
        if pn.get("tab_id") == t["tab_id"]:
            return pn["pane_id"]
    return None


def panes_of_tab(s: dict, tab_id: str) -> list[dict]:
    return [pn for pn in s.get("panes", []) if pn.get("tab_id") == tab_id]


def tab_id_of(s: dict, ws_id: str, tab_label: str) -> str | None:
    t = next((t for t in s.get("tabs", [])
              if t.get("workspace_id") == ws_id and t.get("label") == tab_label), None)
    return t["tab_id"] if t else None


# UX20-2a（规格 4）：判场口径唯一实现在 backend/seat_foreground（与 main.py 同源）


def launch_into(pane_id: str, cmd: list[str], what: str) -> None:
    """UX20-2a（首验补做）：启动命令只有共享判场/退场实现（seat_foreground.
    exit_and_run_once——与 backend/main 同一函数）确认安全现场后才敲；
    返回 False 只做有界重试（不另抄退场序列），三次都不成走既有 FAIL 语义：
    进程未知不发文本、活引擎没退不启动、明确裸 shell 直接敲。"""
    for attempt in range(3):
        launched = sf.exit_and_run_once(hc, pane_id, cmd, 6.0)
        if launched:
            print(f"[seed] pane {what} = {pane_id} ({' '.join(cmd[:2])}…)")
            return
        print(f"[seed] retry {what} ({attempt + 1}/3): 现场没法确认或引擎没退，未敲启动命令",
              file=sys.stderr)
        time.sleep(1)
    print(f"[seed] FAIL pane run {what}", file=sys.stderr)
    sys.exit(1)


def ensure_workspace(ws_label: str, cwd: str) -> str:
    """确保 workspace 存在并返回 ws_id（不在此关 tab：workspace 掉 0 tab 会被回收）。"""
    snap = snapshot()
    ws = next((w for w in snap.get("workspaces", []) if w.get("label") == ws_label), None)
    if ws is None:
        run(["herdr", "workspace", "create", "--label", ws_label, "--cwd", cwd])
        snap = snapshot()
        ws = next(w for w in snap["workspaces"] if w.get("label") == ws_label)
    return ws["workspace_id"]


def ensure_tab(ws_id: str, tab_label: str, cwd: str) -> None:
    if tab_id_of(snapshot(), ws_id, tab_label) is None:
        run(["herdr", "tab", "create", "--workspace", ws_id,
             "--label", tab_label, "--cwd", cwd])


def close_foreign_tabs(ws_label: str, ws_id: str, want_labels: set[str]) -> None:
    """编制齐了再关编制外 tab（含默认 "1"）；先关后建会令 workspace 掉 0 tab 被回收。"""
    for t in snapshot().get("tabs", []):
        if t.get("workspace_id") == ws_id and t.get("label") not in want_labels:
            run(["herdr", "tab", "close", t["tab_id"]], check=False)
            print(f"[seed] closed foreign tab {t.get('label')!r} in {ws_label}")


def ensure_cap1_footman2(ws_id: str) -> str:
    """cap1 footman tab 第 2 格：缺则 footman1 右分补格（幂等）。返回 footman2 pane_id。"""
    label, direction = FOOTMAN2_SPLIT
    s = snapshot()
    ft_tab_id = tab_id_of(s, ws_id, "footman")
    if ft_tab_id is None:
        print("[seed] FAIL cap1 footman tab missing", file=sys.stderr)
        sys.exit(1)
    named = {pn["pane_id"]: (pn.get("label") or "")
             for pn in panes_of_tab(s, ft_tab_id)}
    if "footman1" not in set(named.values()):
        # 首格先命名 footman1（新 pane label 为空；split 基准按名字找）
        base0 = next(iter(named), None)
        if not base0:
            print("[seed] FAIL footman tab 无初始 pane", file=sys.stderr)
            sys.exit(1)
        run(["herdr", "pane", "rename", base0, "footman1"], check=False)
        named[base0] = "footman1"
        print(f"[seed] renamed cap1/footman1 = {base0}")
    if label in named.values():
        pid = next(k for k, v in named.items() if v == label)
        print(f"[seed] cap1/{label} exists = {pid}, skip split")
        return pid
    base = next(k for k, v in named.items() if v == "footman1")
    # CLI 语法：pane split <id> --direction right|down（裸位置参数报 unknown option）
    run(["herdr", "pane", "split", base, "--direction", direction,
         "--cwd", CAP1_FOOTMAN_CWD])
    for _ in range(8):
        s = snapshot()
        fresh = [pn["pane_id"] for pn in panes_of_tab(s, ft_tab_id)
                 if pn["pane_id"] not in named]
        if fresh:
            pid = fresh[0]
            run(["herdr", "pane", "rename", pid, label], check=False)
            print(f"[seed] split cap1/{label} = {pid} ({direction})")
            return pid
        time.sleep(0.5)
    print(f"[seed] FAIL split {label}", file=sys.stderr)
    sys.exit(1)


def wait_all_idle(pids: list[str], what: dict[str, str]) -> None:
    """全部拉起后轮询最多 READY_WAIT 秒，等钩子上报 agent_status==idle。"""
    deadline = time.time() + READY_WAIT
    pending = set(pids)
    while pending and time.time() < deadline:
        s = snapshot()
        status = {pn["pane_id"]: (pn.get("agent_status") or "unknown")
                  for pn in s.get("panes", [])}
        done = {pid for pid in pending if status.get(pid) == "idle"}
        for pid in done:
            print(f"[seed] ready {what.get(pid, pid)} (idle)")
            pending.discard(pid)
        if pending:
            time.sleep(2.0)
    for pid in sorted(pending):
        print(f"[seed] WARN not idle within {READY_WAIT}s: {what.get(pid, pid)}", file=sys.stderr)


def main() -> None:
    for d, _k, _n in DOCS:
        os.makedirs(d, exist_ok=True)
    for path, kind, name in DOCS:
        written = sd.write_tao_md(path, kind, name)
        if written:
            print(f"[seed] Tao.md -> {written}")

    registry: dict[str, dict] = {}
    ws_meta: dict[str, dict] = {}
    launched: list[str] = []
    what: dict[str, str] = {}

    for ws_label, ws_type, group, tabs in PLAN:
        ws_id = ensure_workspace(ws_label, f"/share/{ws_label.lower()}")
        ws_meta[ws_label] = {"ws_type": ws_type, "group": group}
        want_labels = sorted({t[0] for t in tabs})
        for tab_label in want_labels:
            cwd = next(c for l, _, _, _, c in tabs if l == tab_label)
            ensure_tab(ws_id, tab_label, cwd)

        if ws_label == "cap1":
            ft2 = ensure_cap1_footman2(ws_id)

        close_foreign_tabs(ws_label, ws_id, {t[0] for t in tabs} |
                           ({ws_label} if ws_type == "team" else set()))

        for tab_label, seat_label, role, cfg, cwd in tabs:
            pid = fresh_pane(ws_id, tab_label)
            if seat_label == "footman2":
                pid = ft2
            if not pid:
                print(f"[seed] FAIL no pane for {ws_label}/{seat_label}", file=sys.stderr)
                sys.exit(1)
            if (pn_label(pid) or "") != seat_label:
                run(["herdr", "pane", "rename", pid, seat_label], check=False)
            launch_into(pid, seat_cmd(cfg["engine"], cfg["model"], cfg["effort"], role, seat_label),
                        f"{ws_label}/{seat_label}")
            launched.append(pid)
            what[pid] = f"{ws_label}/{seat_label}"
            time.sleep(LAUNCH_GAP)
            registry[f"{ws_label}/{seat_label}"] = {
                "role_type": role, "engine": cfg["engine"], "model": cfg["model"],
                "effort": cfg["effort"], "permission_mode": "acceptEdits",
                "cwd": cwd, "pane_id": pid,
            }
        print(f"[seed] workspace {ws_label} = {ws_id} ready ({ws_type})")

    print(f"[seed] {len(launched)} seats launching, waiting up to {READY_WAIT}s for idle…")
    wait_all_idle(launched, what)

    with open(SEATS_PATH, "w", encoding="utf-8") as f:
        json.dump(registry, f, ensure_ascii=False, indent=1)
    with open(WORKSPACES_PATH, "w", encoding="utf-8") as f:
        json.dump(ws_meta, f, ensure_ascii=False, indent=1)
    print(f"[seed] seats registry -> {SEATS_PATH}")
    print(f"[seed] workspaces meta -> {WORKSPACES_PATH}")
    print(f"[seed] done: {len(ws_meta)} workspaces, {len(registry)} seats "
          "(v0.5 精准编制：cap1=队长+2兵全真引擎；solo1=独狼真引擎；"
          "Resident=vnc+wiki+mechanics 真引擎；UX20-2b1 起落库 engine=tao；零假人)")


def pn_label(pid: str) -> str:
    s = snapshot()
    for pn in s.get("panes", []):
        if pn.get("pane_id") == pid:
            return pn.get("label") or ""
    return ""


if __name__ == "__main__":
    main()
