#!/usr/bin/env python3
"""网络与代理 r2 隔离真拉起测试（review-r1 验收点）：

1. 真拉起脚本（scripts/tao_seat.sh）隔离测试：真 route CLI＋真 network_proxy，只用
   替身 tao-agent（dump 环境）与替身 vault（喂假凭据）——验证策略导出语义：
     direct          → 不导 TAO_PROXY_URL／TAO_PROXY_REQUIRED；
     reuse（已确认）  → 导 TAO_PROXY_URL；
     mihomo 没在跑    → 导 TAO_PROXY_REQUIRED=1 且不导 URL（fail-closed）。
2. 真 tao-agent 二进制＋假模型服务端：TAO_PROXY_REQUIRED=1 且无代理时请求被阻止，
   假服务端直连计数＝0（验收原话「直连计数0」）。
3. 真 tao-agent 经假 HTTP 代理打假服务端：每个请求都经代理（server_count ==
   proxy_hits ≥ 1），证明请求路径真走代理。

全程 127.0.0.1 本机回环合成服务，零真实网络、零真实订阅；内核与 mihomo 不参与。

跑法：python3 tests/test_network_launch_r2.py   （需要已 cargo build 的 tao-agent 调试二进制，缺则跳过）
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEAT_SH = ROOT / "scripts" / "tao_seat.sh"
AGENT_BIN = ROOT / "tao-agent" / "target" / "debug" / "tao-agent"

sys.path.insert(0, str(ROOT))


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class _FakeModel:
    """假模型服务端：数 /v1/messages 的直连命中，回合法非流式 anthropic JSON."""

    def __init__(self):
        self.count = 0
        self.paths: list[str] = []
        self.port = _free_port()
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                outer.count += 1
                outer.paths.append(self.path)
                body = json.dumps({
                    "id": "msg_synth", "type": "message", "role": "assistant",
                    "content": [{"type": "text", "text": "好"}],
                    "stop_reason": "end_turn", "model": "synth-m",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):  # 静音
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


class _FakeProxy:
    """假 HTTP 代理：收绝对 URI 请求，转发到目标，字节级回传；记录命中."""

    def __init__(self):
        self.hits = 0
        self.lines: list[str] = []
        self.port = _free_port()
        outer = self
        import socketserver

        class H(socketserver.BaseRequestHandler):
            def handle(self):
                req = b""
                while b"\r\n\r\n" not in req:
                    chunk = self.request.recv(65536)
                    if not chunk:
                        return
                    req += chunk
                head, rest = req.split(b"\r\n\r\n", 1)
                lines = head.split(b"\r\n")
                outer.lines.append(lines[0].decode("utf-8", "replace"))
                outer.hits += 1
                clen = 0
                for ln in lines[1:]:
                    if ln.lower().startswith(b"content-length:"):
                        clen = int(ln.split(b":", 1)[1].strip() or 0)
                while len(rest) < clen:
                    more = self.request.recv(65536)
                    if not more:
                        break
                    rest += more
                target = lines[0].split(b" ")[1].decode()       # 绝对 URI
                tu = target.split("/", 3)
                hostport = tu[2]
                host, _, port = hostport.partition(":")
                port = int(port or 80)
                with socket.create_connection((host, port), timeout=10) as up:
                    up.sendall(req)
                    up.settimeout(10)
                    while True:
                        try:
                            data = up.recv(65536)
                        except socket.timeout:
                            break
                        if not data:
                            break
                        self.request.sendall(data)

        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", self.port), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def _agent_env(sandbox: Path, base: str, extra: dict) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(sandbox),
        "TAO_BASE_URL": base,
        "TAO_API_KEY": "sk-synth",
        "TAO_MODEL": "synth-m",
        "APP_DIR": str(sandbox),
    }
    env.update(extra)
    return env


class TestSeatScriptExports(unittest.TestCase):
    """真拉起脚本 × 真 route CLI，替身引擎：导出语义三种态."""

    def setUp(self):
        self.sandbox = Path(__file__).parent / "_net_launch_ws"
        self.sandbox.mkdir(exist_ok=True)
        stub = self.sandbox / "stub-bin"
        stub.mkdir(exist_ok=True)
        (stub / "tao-agent").write_text(
            "#!/bin/sh\necho \"PROXY_URL=${TAO_PROXY_URL-}\"\necho \"PROXY_REQUIRED=${TAO_PROXY_REQUIRED-}\"\nexit 0\n",
            encoding="utf-8")
        (stub / "vault").write_text(
            "#!/bin/sh\n"
            'if [ "$1" = resolve ] && [ "$2" = llm_base_url ]; then echo https://api.anthropic.com; fi\n'
            'if [ "$1" = resolve ] && [ "$2" = llm_api_key ]; then echo sk-stub; fi\n'
            "exit 0\n",
            encoding="utf-8")
        for f in (stub / "tao-agent", stub / "vault"):
            f.chmod(0o755)
        self.stub = stub
        self.cfg_dir = self.sandbox / "app"
        (self.cfg_dir / "data").mkdir(parents=True, exist_ok=True)

    def _run_seat(self, mode: str) -> tuple[int, dict, str, str]:
        # r3：预设分桶＝内置真实地址表，无导入依赖——api.anthropic.com 走真桶
        # （foreign→proxy），unknown 恢复默认 direct；与生产配置一致。
        cfg = {"mode": mode, "reuse": {"host": "127.0.0.1", "port": 7890, "confirmed": True},
               "mihomo": {"bin": "", "select_group": "TaoExit", "select_node": ""},
               "routing": {"foreign": "proxy", "cn": "direct", "unknown": "direct"},
               "overrides": {}, "sub": {"update_interval_hours": 0}}
        (self.cfg_dir / "data" / "network-proxy.json").write_text(
            json.dumps(cfg), encoding="utf-8")
        env = {
            "PATH": f"{self.stub}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.sandbox),
            "APP_DIR": str(self.cfg_dir),
            "TAO_DOC_OUTPUT_ROOT": str(self.sandbox),   # 隔离：doc-prep 输出根指沙箱
        }
        p = subprocess.run(["bash", str(SEAT_SH), "synth-m[1m]", "max"],
                           capture_output=True, text=True, timeout=60,
                           cwd=str(self.sandbox), env=env)
        dump = {}
        for line in p.stdout.splitlines():
            if "=" in line and line.startswith("PROXY_"):
                k, v = line.split("=", 1)
                dump[k] = v
        return p.returncode, dump, p.stdout, p.stderr

    def test_direct_exports_nothing(self):
        rc, dump, out, err = self._run_seat("direct")
        self.assertEqual(rc, 0, err[-400:])
        self.assertEqual(dump.get("PROXY_URL", ""), "")
        self.assertEqual(dump.get("PROXY_REQUIRED", ""), "")

    def test_reuse_confirmed_exports_proxy_url(self):
        rc, dump, out, err = self._run_seat("reuse")
        self.assertEqual(rc, 0, err[-400:])
        self.assertEqual(dump.get("PROXY_URL"), "http://127.0.0.1:7890")
        self.assertEqual(dump.get("PROXY_REQUIRED", ""), "")

    def test_mihomo_without_runtime_exports_required(self):
        # r2 核心：策略要代理而代理不在 → REQUIRED=1、无 URL（引擎据此阻止请求）
        rc, dump, out, err = self._run_seat("mihomo")
        self.assertEqual(rc, 0, err[-400:])
        self.assertEqual(dump.get("PROXY_URL", ""), "")
        self.assertEqual(dump.get("PROXY_REQUIRED"), "1")


@unittest.skipUnless(AGENT_BIN.is_file(), "缺 tao-agent 调试二进制（先 cargo build）")
class TestRealAgentFailClosed(unittest.TestCase):
    """真引擎 × 假服务端：REQUIRED 无代理直连计数 0；经代理计数＝代理命中."""

    def setUp(self):
        self.sandbox = Path(__file__).parent / "_net_launch_ws2"
        self.sandbox.mkdir(exist_ok=True)
        self.model = _FakeModel()

    def tearDown(self):
        self.model.stop()

    def _run_agent(self, extra: dict) -> subprocess.CompletedProcess:
        env = _agent_env(self.sandbox, f"http://127.0.0.1:{self.model.port}", extra)
        return subprocess.run([str(AGENT_BIN), "-p", "回一个字", "--effort", "low"],
                              capture_output=True, text=True, timeout=90,
                              cwd=str(self.sandbox), env=env)

    def test_required_without_proxy_zero_direct_hits(self):
        p = self._run_agent({"TAO_PROXY_REQUIRED": "1"})
        self.assertEqual(self.model.count, 0,
                         f"策略要代理而代理缺失时服务端竟收到直连请求：{self.model.paths}")
        blob = p.stdout + p.stderr
        self.assertTrue(p.returncode != 0 or "阻止" in blob or "代理" in blob,
                        f"应报错阻止（rc={p.returncode}）而不是装没事：{blob[-300:]}")

    def test_proxy_url_routes_every_request_via_proxy(self):
        proxy = _FakeProxy()
        try:
            p = self._run_agent({"TAO_PROXY_URL": f"http://127.0.0.1:{proxy.port}"})
            self.assertGreaterEqual(proxy.hits, 1, f"代理没收到请求：{p.stdout[-200:]}{p.stderr[-200:]}")
            self.assertEqual(self.model.count, proxy.hits,
                             "有请求绕开代理直连了服务端（server≠proxy 命中数）")
            self.assertTrue(any("/v1/messages" in ln for ln in proxy.lines),
                             f"代理收到的不是模型请求：{proxy.lines[:3]}")
        finally:
            proxy.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
