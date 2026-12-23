"""隔离 herdr 封装（v0.3）：Unix Socket JSON-RPC 直连（异常回落 CLI）。

所有调用都只针对容器内沙箱 socket /tmp/herdr-sandbox-home/herdr.sock，
绝不触碰宿主 herdr。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess

HERDR_BIN = os.environ.get("HERDR_BIN", "herdr")
SANDBOX_SOCKET = "/tmp/herdr-sandbox-home/herdr.sock"
_RPC_SEQ = 0


class HerdrError(RuntimeError):
    """herdr 调用失败。"""


def _run(args: list[str], timeout: float = 20.0) -> str:
    try:
        p = subprocess.run(
            [HERDR_BIN, *args], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        raise HerdrError(f"herdr 调用超时: {args}") from e
    except FileNotFoundError as e:
        raise HerdrError(f"herdr 二进制不可用: {HERDR_BIN}") from e
    if p.returncode != 0:
        msg = (p.stderr or p.stdout or "").strip().replace("\n", " ")[:300]
        raise HerdrError(f"herdr {' '.join(args[:3])} 失败 rc={p.returncode}: {msg}")
    out = p.stdout
    # herdr CLI 部分错误仍 exit 0，只在输出体里带 {"error": {...}}（实测坑）
    stripped = out.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            msg = json.dumps(data["error"], ensure_ascii=False)[:300]
            raise HerdrError(f"herdr {' '.join(args[:3])} 返回 error: {msg}")
    return out


# ---------------------------------------------------------------- Socket 直连

def socket_path() -> str:
    return os.environ.get("HERDR_SOCKET_PATH", SANDBOX_SOCKET)


def socket_is_sandbox() -> bool:
    sp = socket_path()
    return sp == SANDBOX_SOCKET and "herdr-sandbox-home" in sp


def rpc(method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
    """newline-delimited JSON-RPC 直连沙箱 socket；失败抛 HerdrError（由调用方回落 CLI）。"""
    global _RPC_SEQ
    _RPC_SEQ += 1
    payload = json.dumps({"id": str(_RPC_SEQ), "method": method, "params": params or {}})
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(socket_path())
        s.sendall(payload.encode() + b"\n")
        buf = b""
        while b"\n" not in buf:
            d = s.recv(65536)
            if not d:
                break
            buf += d
    except (OSError, socket.timeout) as e:
        raise HerdrError(f"socket rpc {method} 失败: {e}") from e
    finally:
        s.close()
    line = buf.split(b"\n")[0].decode("utf-8", "replace").strip()
    if not line:
        raise HerdrError(f"socket rpc {method} 空响应")
    try:
        resp = json.loads(line)
    except ValueError as e:
        raise HerdrError(f"socket rpc {method} 响应非 JSON") from e
    if isinstance(resp, dict) and resp.get("error"):
        raise HerdrError(f"socket rpc {method} error: {json.dumps(resp['error'], ensure_ascii=False)[:200]}")
    return resp.get("result", {}) if isinstance(resp, dict) else {}


def _rpc_or_cli(socket_method: str, params: dict, cli_args: list[str], timeout: float = 15.0) -> dict | str:
    """优先 socket 直连；失败回落 CLI。"""
    try:
        return rpc(socket_method, params, timeout=timeout)
    except HerdrError:
        out = _run(cli_args, timeout=timeout)
        stripped = out.strip()
        if stripped.startswith("{"):
            try:
                data = json.loads(stripped)
                if isinstance(data, dict) and isinstance(data.get("result"), dict):
                    inner = data["result"]
                    return inner.get("snapshot", inner) if "snapshot" in inner else inner
            except ValueError:
                pass
        return out


def version() -> str:
    out = _run(["--version"], timeout=10)
    return out.strip().splitlines()[0].strip()


def snapshot() -> dict:
    try:
        res = rpc("session.snapshot", {}, timeout=10)
        snap = res.get("snapshot", res) if isinstance(res, dict) else {}
        if isinstance(snap, dict) and snap:
            return snap
    except (HerdrError, ValueError):
        pass
    data = json.loads(_run(["api", "snapshot"]))
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        inner = data["result"]
        data = inner.get("snapshot", inner)
    return data


def read_pane(pane_id: str, lines: int = 150, fmt: str = "ansi", source: str = "recent") -> str:
    """读取 pane 回显。fmt: ansi|text；source: visible(当前屏)|recent(回卷)。
    返回 ANSI 正文文本。"""
    res = _rpc_or_cli(
        "pane.read",
        {"pane_id": pane_id, "lines": max(1, min(lines, 1000)), "format": fmt, "source": source},
        ["pane", "read", "--lines", str(lines), "--format", fmt, pane_id],
    )
    if isinstance(res, dict):
        body = res.get("read")
        if isinstance(body, dict):
            return str(body.get("text") or body.get("content") or body.get("data") or "")
        if isinstance(res.get("text"), str):
            return res["text"]
        return json.dumps(res, ensure_ascii=False)
    return str(res)


def pane_process_info(pane_id: str) -> dict:
    """pane 前台进程信息（DEV-TAO-2）：tao 引擎席位 herdr 不上报会话号，
    靠它拿前台 tao-agent 进程的 argv（--session-file）做会话精确定位。"""
    return _rpc_or_cli("pane.process_info", {"pane_id": pane_id},
                       ["pane", "process-info", "--pane", pane_id])


def send_text(pane_id: str, text: str) -> None:
    _rpc_or_cli("pane.send_text", {"pane_id": pane_id, "text": text},
                ["pane", "send-text", pane_id, text])


def send_keys(pane_id: str, *keys: str) -> None:
    _rpc_or_cli("pane.send_keys", {"pane_id": pane_id, "keys": list(keys)},
                ["pane", "send-keys", pane_id, *keys])


def send_input(pane_id: str, text: str | None = None, keys: list[str] | None = None) -> None:
    """直接键入：text 为文本，keys 为控制键列表（如 ['tab','shift+tab','enter']）。"""
    if text is not None and text != "":
        try:
            rpc("pane.send_input", {"pane_id": pane_id, "text": text})
            return
        except HerdrError:
            send_text(pane_id, text)
            return
    if keys:
        wire = [k.replace("ctrl-", "ctrl+") for k in keys]  # wire 键名规范 ctrl+c
        try:
            rpc("pane.send_input", {"pane_id": pane_id, "keys": wire})
            return
        except HerdrError:
            pass
        wire2 = [k.replace("ctrl-c", "ctrl+c") for k in keys]
        _run(["pane", "send-keys", pane_id, *wire2])


def scroll_pane(pane_id: str, direction: str = "up", lines: int = 10) -> None:
    try:
        rpc("pane.scroll", {"pane_id": pane_id, "direction": direction, "lines": lines})
        return
    except HerdrError:
        pass
    _run(["pane", "scroll", pane_id, direction, str(lines)], timeout=10)


def clear_pane(pane_id: str) -> None:
    try:
        rpc("pane.clear", {"pane_id": pane_id})
        return
    except HerdrError:
        pass
    p = subprocess.run(
        [HERDR_BIN, "pane", "clear", pane_id], capture_output=True, text=True, timeout=10
    )
    if p.returncode == 0:
        return
    _run(["pane", "send-text", pane_id, "\x1b[2J\x1b[H"])


# ---------------------------------------------------------------- 拓扑管理

def create_workspace(label: str, cwd: str = "/app/workspace") -> str:
    res = _rpc_or_cli("workspace.create", {"label": label, "cwd": cwd},
                      ["workspace", "create", "--label", label, "--cwd", cwd])
    if isinstance(res, dict):
        wid = (res.get("workspace") or {}).get("workspace_id") or res.get("workspace_id")
        if wid:
            return str(wid)
    raise HerdrError(f"workspace.create 未返回 workspace_id: {json.dumps(res, ensure_ascii=False)[:200]}")


def rename_workspace(ws_id: str, label: str) -> None:
    _rpc_or_cli("workspace.rename", {"workspace_id": ws_id, "label": label},
                ["workspace", "rename", ws_id, label])


def close_workspace(ws_id: str) -> None:
    _rpc_or_cli("workspace.close", {"workspace_id": ws_id}, ["workspace", "close", ws_id])


def create_tab(ws_id: str, label: str, cwd: str | None = None) -> str:
    args = ["tab", "create", "--workspace", ws_id, "--label", label]
    params: dict = {"workspace_id": ws_id, "label": label}
    if cwd:
        args += ["--cwd", cwd]
        params["cwd"] = cwd
    res = _rpc_or_cli("tab.create", params, args)
    if isinstance(res, dict):
        tid = (res.get("tab") or {}).get("tab_id") or res.get("tab_id")
        if tid:
            return str(tid)
    raise HerdrError(f"tab.create 未返回 tab_id: {json.dumps(res, ensure_ascii=False)[:200]}")


def rename_tab(tab_id: str, label: str) -> None:
    _rpc_or_cli("tab.rename", {"tab_id": tab_id, "label": label}, ["tab", "rename", tab_id, label])


def close_tab(tab_id: str) -> None:
    _rpc_or_cli("tab.close", {"tab_id": tab_id}, ["tab", "close", tab_id])


def split_pane(pane_id: str, direction: str = "down", cwd: str | None = None,
               label: str | None = None) -> str:
    """分屏（2 列网格规则由调用方保证：右→左下→右下）。返回新 pane_id。

    wire 键名是 target_pane_id（0.9.5 实测）：传 pane_id 服务端不报错但会去分
    当前焦点 pane（静默错靶，v0.4 第 5 班实测坑），必须用 target_pane_id。
    """
    params: dict = {"target_pane_id": pane_id, "direction": direction}
    args = ["pane", "split", pane_id, "--direction", direction]
    if cwd:
        params["cwd"] = cwd
        args += ["--cwd", cwd]
    res = _rpc_or_cli("pane.split", params, args)
    if isinstance(res, dict):
        pid = (res.get("pane") or {}).get("pane_id") or res.get("pane_id")
        if pid:
            if label:
                try:
                    rename_pane(str(pid), label)
                except HerdrError:
                    pass
            return str(pid)
    raise HerdrError(f"pane.split 未返回 pane_id: {json.dumps(res, ensure_ascii=False)[:200]}")


def rename_pane(pane_id: str, label: str) -> None:
    _rpc_or_cli("pane.rename", {"pane_id": pane_id, "label": label}, ["pane", "rename", pane_id, label])


def agent_rename(pane_id: str, name: str) -> None:
    _rpc_or_cli("agent.rename", {"pane_id": pane_id, "name": name}, ["agent", "rename", pane_id, name])


def close_pane(pane_id: str) -> None:
    _rpc_or_cli("pane.close", {"pane_id": pane_id}, ["pane", "close", pane_id])


def focus_pane(pane_id: str) -> None:
    _rpc_or_cli("pane.focus", {"pane_id": pane_id}, ["pane", "focus", pane_id])


def pane_run(pane_id: str, cmd: list[str], timeout: float = 30.0) -> None:
    _rpc_or_cli("pane.run", {"pane_id": pane_id, "command": cmd},
                ["pane", "run", pane_id, *cmd], timeout=timeout)


def report_agent(
    pane_id: str, agent: str, state: str, seq: int, message: str = "", source: str = "ntd-studio-sandbox"
) -> None:
    args = [
        "pane", "report-agent", "--source", source, "--agent", agent,
        "--state", state, "--seq", str(seq),
    ]
    if message:
        args += ["--message", message[:200]]
    args.append(pane_id)
    _run(args, timeout=10)
