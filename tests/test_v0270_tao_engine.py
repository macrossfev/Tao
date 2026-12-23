#!/usr/bin/env python3
"""v0.27.0 单测：tao-agent 引擎接入产品（T-RUST-3 班，2026-12-13）.

三件事：
① 静态钉：Dockerfile.product 把 tao-agent 打进 /usr/local/bin/tao-agent；
   product_assets.py 9 项资产含 tao-engine（默认源＝tao-agent/target/release/tao-agent）；
   claude_seat.sh 有 STUDIO_ENGINE=tao 分支且默认 exec claude 两行原样（test_v0210 同源钉不破）；
② 全链路集成（真二进制＋Mock SSE API，不连付费模型）：tao-agent -p 一次问答里模型先调
   Bash 工具再给最终回复 → JSONL 落 projects/<munged-cwd>/<sid>.jsonl →
   backend.transcript 按同一约定 list_sessions / read_session_by_id 读出，
   断言 user 气泡、Bash 工具卡（含工具结果）、assistant 气泡、telemetry 模型名；
③ 提问卡 JSONL 兼容：tao 口径的 AskUserQuestion（questions 数组）记录经
   transcript._norm_ask_questions 搬运成画卡结构，toolUseResult.answers 回填。

跑法（容器内或宿主）：python3 -I -B tests/test_v0270_tao_engine.py   （标准库 unittest）
tao-agent 未编译时②自动跳过（静态钉①照跑）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import transcript as tr  # noqa: E402

DOCKERFILE_PRODUCT = (ROOT / "Dockerfile.product").read_text(encoding="utf-8")
ASSETS_PY = (ROOT / "scripts" / "product_assets.py").read_text(encoding="utf-8")
SEAT_SH = (ROOT / "scripts" / "tao_seat.sh").read_text(encoding="utf-8")
TAO_BIN = ROOT / "tao-agent" / "target-musl" / "x86_64-unknown-linux-musl" / "release" / "tao-agent"


class StaticPins(unittest.TestCase):
    """① 接线静态钉。"""

    def test_dockerfile_product_copies_tao_agent(self):
        self.assertIn("COPY --chmod=0755 engine/tao-agent /usr/local/bin/tao-agent",
                      DOCKERFILE_PRODUCT)

    def test_assets_have_tao_engine(self):
        self.assertIn('"name": "tao-engine"', ASSETS_PY)
        self.assertIn('"ctx": "engine/tao-agent"', ASSETS_PY)
        self.assertIn('APP_DIR / "tao-agent" / "target-musl" / "x86_64-unknown-linux-musl" / "release" / "tao-agent"', ASSETS_PY)

    def test_seat_sh_tao_branch(self):
        # UX20-2a：唯一原生拉起器——只 exec tao-agent，无 STUDIO_ENGINE 门、无 claude 分支
        self.assertNotIn("exec claude", SEAT_SH)
        self.assertNotIn("STUDIO_ENGINE", SEAT_SH, "拉起器不再按引擎分支，只有原生一条路")
        self.assertIn("exec tao-agent --effort", SEAT_SH)
        self.assertIn("--session-file", SEAT_SH)
        # 会话文件写进 projects/<munged-cwd>/（session_reader 同源约定）
        self.assertIn("/projects/", SEAT_SH)

    def test_seat_sh_default_claude_untouched(self):
        # UX20-2a（J 2026-12-20 定）：旧「默认 exec claude」断言已被原生契约取代——
        # 钉「无 claude 分支可掉」＋守卫保留（会话号以 - 开头一律置空）
        self.assertNotIn("exec claude", SEAT_SH)
        self.assertIn('case "$RESUME_SID" in -*) RESUME_SID="" ;; esac', SEAT_SH)


# ---- Mock SSE API（两段脚本：先 Bash 工具，后最终文本） ----

def _sse(events: list[dict]) -> bytes:
    payload = ""
    for e in events:
        payload += f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
    return payload.encode()


def _final_events(text: str, input_tokens: int) -> list[dict]:
    return [
        {"type": "message_start", "message": {"model": "glm-5.3-flash", "usage": {"input_tokens": input_tokens, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}},
        {"type": "message_stop"},
    ]


def _tool_events() -> list[dict]:
    return [
        {"type": "message_start", "message": {"model": "glm-5.3-flash", "usage": {"input_tokens": 88, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t-bash", "name": "Bash", "input": {}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": "{\"command\": \"echo tao-bubble-ok\"}"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 6}},
        {"type": "message_stop"},
    ]


class _MockApi(BaseHTTPRequestHandler):
    plan = [_tool_events(), _final_events("链路通了", 120)]
    seen = 0

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        i = min(_MockApi.seen, len(_MockApi.plan) - 1)
        data = _sse(_MockApi.plan[i])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        _MockApi.seen += 1

    def log_message(self, *a):  # 静默
        pass


class FullChainBubble(unittest.TestCase):
    """② 真二进制全链路：tao-agent → JSONL → transcript 读气泡。"""

    @unittest.skipUnless(TAO_BIN.is_file(), "tao-agent musl 静态二进制未编译（cargo build --release --target x86_64-unknown-linux-musl）")
    def test_run_tool_write_jsonl_read_bubbles(self):
        srv = HTTPServer(("127.0.0.1", 0), _MockApi)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cwd = str(Path(td) / "work")
                Path(cwd).mkdir(parents=True, exist_ok=True)
                projects = Path(td) / "claude-home" / "projects"
                munged = projects / tr._munge_cwd(cwd)  # noqa: SLF001
                munged.mkdir(parents=True)
                sid = "20261213T000000-tao"
                session_file = munged / f"{sid}.jsonl"

                env = dict(os.environ)
                env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}"
                env["ANTHROPIC_AUTH_TOKEN"] = "test-key"
                r = subprocess.run(
                    [str(TAO_BIN), "--model", "glm-5.3-flash[1m]", "--effort", "high",
                     "--session-file", str(session_file), "-p", "跑个命令看看"],
                    env=env, capture_output=True, text=True, timeout=60, cwd=cwd,
                )
                self.assertEqual(r.returncode, 0, f"tao-agent 退出非 0：{r.stderr}")
                self.assertIn("链路通了", r.stdout)
                self.assertTrue(session_file.is_file(), "会话文件应落在 projects/<munged>/ 下")

                # 后端按同一约定读
                _MockApi.seen = 0
                listed = tr.list_sessions(cwd)
                # list_sessions 用 tr.PROJECTS——临时指过去
                old_projects = tr.PROJECTS
                tr.PROJECTS = projects
                try:
                    listed = tr.list_sessions(cwd)
                    self.assertTrue(any(s.get("session_id") == sid for s in listed),
                                    f"历史列表应含 {sid}：{listed}")
                    doc = tr.read_session_by_id(cwd, sid)
                    self.assertIsNotNone(doc)
                    self.assertEqual(doc.get("session_id"), sid)
                finally:
                    tr.PROJECTS = old_projects

                # parse_session 直接解析：气泡结构
                messages, telemetry, pending = tr.parse_session(session_file)
                self.assertIsNone(pending)
                roles = [m["role"] for m in messages]
                self.assertIn("user", roles)
                self.assertIn("tool", roles)
                self.assertIn("assistant", roles)
                tool_card = next(m for m in messages if m["role"] == "tool")
                self.assertEqual(tool_card["tool_name"], "Bash")
                self.assertIn("echo tao-bubble-ok", tool_card["tool_input"])
                self.assertIn("tao-bubble-ok", tool_card.get("tool_result") or "")
                final = messages[-1]
                self.assertEqual(final["role"], "assistant")
                self.assertEqual(final["text"], "链路通了")
                # telemetry：模型名保留 [1m]（窗口档判定），上下文 token 有值
                self.assertTrue(telemetry.get("actual_model", "").endswith("[1m]"),
                                f"actual_model: {telemetry.get('actual_model')}")
                self.assertGreater(telemetry.get("context_tokens", 0), 0)
        finally:
            srv.shutdown()


class AskCardCompat(unittest.TestCase):
    """③ 提问卡 JSONL 兼容（tao 口径 → 画卡结构 → answers 回填）。"""

    def test_questions_array_and_answers(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "s.jsonl"
            tool_use_block = {
                "type": "tool_use", "id": "tq", "name": "AskUserQuestion",
                "input": {"questions": [{
                    "header": "路线", "question": "走哪条路？", "multiSelect": False,
                    "options": [
                        {"label": "东路", "description": "看日出"},
                        {"label": "西路", "description": ""},
                    ],
                }]},
            }
            recs = [
                {"type": "user", "timestamp": "2026-12-13T04:00:00.000Z",
                 "message": {"role": "user", "content": [{"type": "text", "text": "出发前问我"}]}},
                {"type": "assistant", "timestamp": "2026-12-13T04:00:01.000Z",
                 "message": {"role": "assistant", "model": "glm-5.3-flash[1m]",
                             "content": [tool_use_block]}},
                {"type": "user", "timestamp": "2026-12-13T04:00:02.000Z",
                 "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tq",
                                                          "content": "东路"}]},
                 "toolUseResult": {"answers": {"走哪条路？": "东路"}}},
                {"type": "assistant", "timestamp": "2026-12-13T04:00:03.000Z",
                 "message": {"role": "assistant", "model": "glm-5.3-flash[1m]", "usage": {"input_tokens": 50, "output_tokens": 5},
                             "content": [{"type": "text", "text": "好的，走东路"}]}},
            ]
            f.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs), encoding="utf-8")
            messages, _t, pending = tr.parse_session(f)
            self.assertIsNone(pending, "已答的提问卡不应再算待答")
            tool_card = next(m for m in messages if m["role"] == "tool")
            ask = tool_card.get("ask") or {}
            self.assertEqual(ask.get("kind"), "question")
            q = (ask.get("questions") or [{}])[0]
            self.assertEqual(q.get("question"), "走哪条路？")
            self.assertEqual(q.get("header"), "路线")
            self.assertEqual([o["label"] for o in q.get("options") or []], ["东路", "西路"])
            self.assertEqual(q.get("options")[0]["description"], "看日出")
            self.assertEqual(ask.get("answers"), {"走哪条路？": "东路"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
