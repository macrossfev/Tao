#!/usr/bin/env python3
"""feishu.py 离线单测：fake 传输层，不打真飞书（README 第二十二节 7-4）。

跑法（容器内）：python3 tests/test_feishu.py   （标准库 unittest，零新增依赖）
覆盖：text/file/card 三类请求体结构；/share 外路径拒发；未绑定 send 409；
绑定码校验/过期/同时只一个；ask pending→answered/expired；出站限流生效；入站去重。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import feishu  # noqa: E402


class FakeResp:
    def __init__(self, mid="om_fake_1", fid="file_v3_fake"):
        self._ok = True
        self.msg = "ok"
        self.data = SimpleNamespace(message_id=mid, file_id=fid)

    def success(self):
        return self._ok


class FakeClient:
    """fake 传输层：记录全部调用并返回成功响应。"""

    def __init__(self):
        self.calls: list[tuple[str, object]] = []
        self._lock = threading.Lock()
        self.im = SimpleNamespace(v1=SimpleNamespace(
            message=SimpleNamespace(
                create=lambda req: self._rec("message.create", req),
                reply=lambda req: self._rec("message.reply", req),
                patch=lambda req: self._rec("message.patch", req),
            ),
            file=SimpleNamespace(create=lambda req: self._rec("file.create", req)),
        ))

    def _rec(self, kind, req):
        with self._lock:
            self.calls.append((kind, req))
        return FakeResp()


class _FakeTime:
    """只对被测路径生效的假时钟（避免测试真等 60 秒限流）。"""

    def __init__(self, start=1000.0):
        self.now = start
        self.sleeps: list[float] = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def strftime(self, *a, **k):
        return time.strftime(*a, **k)


def _bind_master():
    feishu.bind_master("ou_test_master", "主人")


class FeishuTestBase(unittest.TestCase):
    def setUp(self):
        # v0.13.1：配置落盘一律指到本用例独立临时文件（宿主与容器内都隔离）。
        # 旧版「容器内备份/恢复真实 feishu.json」不抗中断，曾把测试配置写进真实
        # /share/config/——红线：测试任何情况下不读不写真实 /share/config/。
        feishu.CONFIG_PATH = Path(tempfile.mkdtemp(prefix="feishu_cfg_test_")) / "feishu.json"
        # 审计同样隔离：测试事件（feishu.bind 等）不得写进真实 data/audit.jsonl，
        # 否则假绑定记录会污染真实取证（2026-12-05 教训）。
        feishu.AUDIT_PATH = feishu.CONFIG_PATH.parent / "audit.jsonl"
        with feishu._lock:
            feishu._config = dict(feishu._default_config)
            feishu._asks.clear()
            feishu._outbound_ts.clear()
            feishu._bind_code.update({"code": "", "expires_at": 0.0})
            feishu._seen_events.clear()
            feishu._rest_client = None
        self.client = FakeClient()
        feishu.rest_factory = lambda: self.client
        feishu._app_id = "cli_test"
        feishu._app_secret = "secret_test"

    def tearDown(self):
        with feishu._lock:
            feishu._config = dict(feishu._default_config)
            feishu._rest_client = None
        # 临时目录留待系统清理；CONFIG_PATH 指向隔离文件，不回指真实路径


class TestOutbound(FeishuTestBase):
    def test_send_text_structure(self):
        _bind_master()
        mid = feishu.send_text("你好")
        self.assertEqual(mid, "om_fake_1")
        kind, req = self.client.calls[-1]
        self.assertEqual(kind, "message.create")
        self.assertEqual(req.receive_id_type, "open_id")
        self.assertEqual(req.request_body.msg_type, "text")
        self.assertEqual(req.request_body.receive_id, "ou_test_master")
        self.assertEqual(json.loads(req.request_body.content), {"text": "你好"})

    def test_send_card_structure(self):
        _bind_master()
        card = {"config": {"wide_screen_mode": True}, "elements": [{"tag": "div"}]}
        feishu.send_card(card)
        kind, req = self.client.calls[-1]
        self.assertEqual(kind, "message.create")
        self.assertEqual(req.request_body.msg_type, "interactive")
        self.assertEqual(json.loads(req.request_body.content), card)

    @unittest.skipUnless(Path("/share").exists(), "需要容器内 /share")
    def test_send_file_structure_and_reject(self):
        _bind_master()
        with tempfile.NamedTemporaryFile(suffix=".pdf", dir="/share", delete=False) as f:
            f.write(b"%PDF-1.4 test")
            tmp = f.name
        try:
            feishu.send_file(tmp, caption="测试件")
            kinds = [k for k, _ in self.client.calls]
            self.assertEqual(kinds, ["file.create", "message.create", "message.create"])
            fk, freq = self.client.calls[0]
            self.assertEqual(fk, "file.create")
            self.assertEqual(freq.request_body.file_type, "pdf")
            self.assertEqual(freq.request_body.file_name, Path(tmp).name)
            mk, mreq = self.client.calls[1]
            self.assertEqual(mk, "message.create")
            self.assertEqual(mreq.request_body.msg_type, "file")
            self.assertEqual(json.loads(mreq.request_body.content),
                             {"file_id": "file_v3_fake"})
            ck, creq = self.client.calls[2]
            self.assertEqual(ck, "message.create")
            self.assertEqual(json.loads(creq.request_body.content), {"text": "测试件"})
        finally:
            os.unlink(tmp)
        # /share 外路径拒发（400）；映射外扩展名拒发（400）
        with self.assertRaises(feishu.FeishuError) as ctx:
            feishu.send_file("/etc/passwd")
        self.assertEqual(ctx.exception.status, 400)
        outside = str(Path(tempfile.gettempdir()) / "x.txt")
        with open(outside, "w") as f:
            f.write("x")
        try:
            with self.assertRaises(feishu.FeishuError) as ctx2:
                feishu.send_file(outside)
            self.assertEqual(ctx2.exception.status, 400)
        finally:
            os.unlink(outside)

    @unittest.skipUnless(Path("/share").exists(), "需要容器内 /share")
    def test_send_file_unknown_ext_rejected(self):
        _bind_master()
        with tempfile.NamedTemporaryFile(suffix=".xyzzy", dir="/share", delete=False) as f:
            f.write(b"x")
            tmp = f.name
        try:
            with self.assertRaises(feishu.FeishuError) as ctx:
                feishu.send_file(tmp)
            self.assertEqual(ctx.exception.status, 400)
        finally:
            os.unlink(tmp)

    def test_unbound_send_409(self):
        with self.assertRaises(feishu.FeishuError) as ctx:
            feishu.send_text("还没绑定")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.client.calls, [])


class TestBindCode(FeishuTestBase):
    def test_code_shape(self):
        rec = feishu.new_bind_code()
        self.assertRegex(rec["code"], r"^\d{6}$")
        self.assertEqual(rec["expires_in_s"], 600)

    def test_valid_then_expiry_and_single_active(self):
        rec1 = feishu.new_bind_code()
        self.assertTrue(feishu._bind_code_valid(rec1["code"]))
        # 同时只一个有效：新码生成后旧码作废
        rec2 = feishu.new_bind_code()
        self.assertFalse(feishu._bind_code_valid(rec1["code"]))
        self.assertTrue(feishu._bind_code_valid(rec2["code"]))
        # 过期：把过期时间拨到过去
        feishu._bind_code["expires_at"] = time.time() - 1
        self.assertFalse(feishu._bind_code_valid(rec2["code"]))
        # 错码一律无效
        self.assertFalse(feishu._bind_code_valid("000000" if rec2["code"] != "000000" else "111111"))

    @unittest.skipUnless(Path("/share").exists(), "需要容器内 /share")
    def test_bind_persists_and_unbind_idempotent(self):
        feishu.new_bind_code()
        _bind_master()
        self.assertEqual(feishu.config_snapshot()["bound_open_id"], "ou_test_master")
        self.assertTrue(Path("/share/config/feishu.json").exists())
        feishu.unbind()
        self.assertEqual(feishu.config_snapshot()["bound_open_id"], "")
        feishu.unbind()  # 幂等


class TestAsk(FeishuTestBase):
    def test_ask_pending_then_answered(self):
        _bind_master()
        rec = feishu.create_ask("走哪条路？", ["甲", "乙"], timeout_s=60)
        ask_id = rec["ask_id"]
        snap = feishu.ask_snapshot(ask_id)
        self.assertEqual(snap["status"], "pending")
        self.assertEqual(snap["expires_at"], rec["expires_at"])
        # 卡片发到主人（interactive，按钮 value 带 ask_id/opt）
        kind, req = self.client.calls[-1]
        self.assertEqual(kind, "message.create")
        self.assertEqual(req.request_body.msg_type, "interactive")
        card = json.loads(req.request_body.content)
        values = [a["value"] for a in card["elements"][1]["actions"]]
        self.assertEqual(values, [{"ask_id": ask_id, "opt": "甲"},
                                  {"ask_id": ask_id, "opt": "乙"}])
        # 主人点按钮 → answered
        got = feishu._answer_ask(ask_id, "乙", "ou_test_master")
        self.assertEqual(got["answer"], "乙")
        snap = feishu.ask_snapshot(ask_id)
        self.assertEqual(snap["status"], "answered")
        self.assertEqual(snap["answered_by"], "ou_test_master")
        # 已回答再点 → None（状态机单向）
        self.assertIsNone(feishu._answer_ask(ask_id, "甲", "ou_test_master"))

    def test_ask_expired(self):
        _bind_master()
        rec = feishu.create_ask("问题", ["甲"], timeout_s=5)
        feishu._asks[rec["ask_id"]]["expires_at"] = time.time() - 1
        snap = feishu.ask_snapshot(rec["ask_id"])
        self.assertEqual(snap["status"], "expired")
        self.assertIsNone(feishu._answer_ask(rec["ask_id"], "甲", "ou_test_master"))

    def test_ask_rejects_non_master(self):
        _bind_master()
        rec = feishu.create_ask("问题", ["甲"])
        self.assertIsNone(feishu._answer_ask(rec["ask_id"], "甲", "ou_stranger"))
        with self.assertRaises(feishu.FeishuError):
            feishu.create_ask("问题", ["甲", "乙", "丙", "丁", "戊"])  # 超过 4 项


class TestRateLimit(FeishuTestBase):
    def test_rate_limit_queues_to_next_minute(self):
        _bind_master()
        ft = _FakeTime()
        real_time = feishu.time
        feishu.time = ft
        try:
            feishu.SEND_RATE_PER_MIN = 2
            feishu.send_text("一")
            feishu.send_text("二")
            self.assertEqual(feishu._outbound_count(), 2)
            feishu.send_text("三")  # 满员 → 排队到下一分钟（假时钟瞬移）
            self.assertEqual(feishu._outbound_count(), 1)  # 窗口滚动后只剩最新一条
            self.assertTrue(ft.sleeps and ft.sleeps[0] > 0)
            self.assertEqual(len(self.client.calls), 3)
        finally:
            feishu.time = real_time
            feishu.SEND_RATE_PER_MIN = 30


class TestInbound(FeishuTestBase):
    @staticmethod
    def _fake_event(open_id, message_id, chat_type="p2p", text="你好",
                    content=None, mentions=None):
        # SDK 事件层级：data.header / data.event.{sender,message}
        return SimpleNamespace(
            header=SimpleNamespace(event_id=f"evt_{message_id}"),
            event=SimpleNamespace(
                sender=SimpleNamespace(sender_id=SimpleNamespace(open_id=open_id)),
                message=SimpleNamespace(
                    message_id=message_id, chat_type=chat_type, message_type="text",
                    content=content if content is not None else json.dumps({"text": text}),
                    mentions=mentions or []),
            ),
        )

    def test_dedup_enqueues_once(self):
        ev = self._fake_event("ou_x", "om_1")
        feishu._on_event_message(ev)
        feishu._on_event_message(ev)  # 同一事件重复推送
        feishu._on_event_message(self._fake_event("ou_x", "om_1"))  # 同 message_id
        self.assertEqual(feishu._inbound.qsize(), 1)

    def test_group_without_mention_ignored(self):
        feishu.bind_master("ou_master", "主人")
        item = {"open_id": "ou_master", "message_id": "om_g1", "chat_type": "group",
                "msg_type": "text", "content": json.dumps({"text": "状态"}),
                "mentions": [], "event_id": "e1"}
        feishu._process_inbound(item)
        self.assertEqual(self.client.calls, [])  # 群聊未 @机器人：不理

    def test_unbound_reject_then_bind_by_code(self):
        code_rec = feishu.new_bind_code()
        item = {"open_id": "ou_new", "message_id": "om_u1", "chat_type": "p2p",
                "msg_type": "text", "content": json.dumps({"text": "在吗"}),
                "mentions": [], "event_id": "e2"}
        feishu._process_inbound(item)
        kinds = [k for k, _ in self.client.calls]
        self.assertIn("message.reply", kinds)  # 提醒去网页取码
        # 错码不解绑
        bad = dict(item, message_id="om_u2", content=json.dumps({"text": "000000"}))
        feishu._process_inbound(bad)
        self.assertEqual(feishu.config_snapshot()["bound_open_id"], "")
        # 对码 → 绑定并回「绑定成功」
        good = dict(item, message_id="om_u3",
                    content=json.dumps({"text": code_rec["code"]}))
        feishu._process_inbound(good)
        self.assertEqual(feishu.config_snapshot()["bound_open_id"], "ou_new")
        texts = [json.loads(r.request_body.content)["text"]
                 for k, r in self.client.calls if k == "message.reply"]
        self.assertTrue(any("绑定成功" in t for t in texts))

    def test_master_status_and_mention_strip(self):
        feishu.bind_master("ou_master", "主人")
        item = {"open_id": "ou_master", "message_id": "om_m1", "chat_type": "p2p",
                "msg_type": "text", "content": json.dumps({"text": "@_user_1 状态"}),
                "mentions": [{"key": "@_user_1", "name": "bot"}], "event_id": "e3"}
        # 状态接口走本机回环（这里打不到真控制面，期待 FeishuError 分支的兜底回复）
        feishu._process_inbound(item)
        texts = [json.loads(r.request_body.content)["text"]
                 for k, r in self.client.calls if k == "message.reply"]
        self.assertTrue(texts and ("各席位状态" in texts[-1] or "查状态失败" in texts[-1]))


class TestNotify(FeishuTestBase):
    """v0.12 提醒线程（README 第二十三节 3-3）：fake snapshot 序列喂 _notify_tick，
    不起真线程、不打真飞书。配置落盘文件的备份/恢复在基类统一做。"""

    def _pane(self, pid="p_solo1", status="idle", label="solo1", ws="Repair"):
        return {"pane_id": pid, "agent_status": status, "label": label, "ws_label": ws}

    def setUp(self):
        super().setUp()
        with feishu._lock:
            feishu._notify_first = True
            feishu._last_statuses = {}
            feishu._last_blocked_notify = {}

    def tearDown(self):
        with feishu._lock:
            feishu._notify_first = True
            feishu._last_statuses = {}
            feishu._last_blocked_notify = {}
        super().tearDown()

    def _bind_and_base(self):
        _bind_master()
        feishu._notify_tick([self._pane("p_solo1", "idle")])  # 首拍：只建基线
        self.assertEqual(self.client.calls, [])

    def test_first_tick_baseline_only(self):
        # 首拍基线不发：即使第一拍就已经 blocked 也不发卡
        _bind_master()
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        self.assertEqual(self.client.calls, [])
        # 第二拍仍是 blocked：无「非 blocked→blocked」转换，不发
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        self.assertEqual(self.client.calls, [])

    def test_transition_triggers_once_and_steady_no_repeat(self):
        # 非 blocked→blocked 触发一次；持续 blocked 不重复
        self._bind_and_base()
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        self.assertEqual(len(self.client.calls), 1)
        kind, req = self.client.calls[-1]
        self.assertEqual(kind, "message.create")
        self.assertEqual(req.request_body.msg_type, "interactive")
        card = json.loads(req.request_body.content)
        self.assertIn("等待确认", card["header"]["title"]["content"])
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        self.assertEqual(len(self.client.calls), 1)

    def test_reenter_within_10min_no_resend_then_resend_after(self):
        ft = _FakeTime(1000.0)
        real_time = feishu.time
        feishu.time = ft
        try:
            self._bind_and_base()
            feishu._notify_tick([self._pane("p_solo1", "blocked")])  # 第 1 次提醒
            self.assertEqual(len(self.client.calls), 1)
            feishu._notify_tick([self._pane("p_solo1", "idle")])     # 解除
            ft.now += 60.0
            feishu._notify_tick([self._pane("p_solo1", "blocked")])  # 10 分钟内再进：不发
            self.assertEqual(len(self.client.calls), 1)
            ft.now += 541.0  # 距上次提醒 601 秒 > 10 分钟
            feishu._notify_tick([self._pane("p_solo1", "idle")])
            ft.now += 5.0
            feishu._notify_tick([self._pane("p_solo1", "blocked")])  # 过了 10 分钟：再发
            self.assertEqual(len(self.client.calls), 2)
        finally:
            feishu.time = real_time

    def test_notify_blocked_false_no_send(self):
        self._bind_and_base()
        feishu.set_config({"notify_blocked": False})
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        self.assertEqual(self.client.calls, [])

    def test_unbound_no_send(self):
        # 未绑定主人：转换条件不满足，不发（也不该在出站层报错）
        feishu._notify_tick([self._pane("p_solo1", "idle")])  # 基线拍
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        self.assertEqual(self.client.calls, [])

    def test_card_button_depends_on_public_base_url(self):
        self._bind_and_base()
        feishu._notify_tick([self._pane("p_solo1", "blocked")])  # public_base_url 空 → 无按钮
        card = json.loads(self.client.calls[-1][1].request_body.content)
        self.assertEqual([e["tag"] for e in card["elements"]], ["div"])
        # 配置了 public_base_url → 附「打开网页」按钮，链接带 ?pane=
        feishu.set_config({"public_base_url": "https://studio.example.com/"})
        with feishu._lock:
            feishu._last_statuses["p_solo1"] = "idle"  # 复位上一拍，构造新一次转换
            feishu._last_blocked_notify.clear()
        feishu._notify_tick([self._pane("p_solo1", "blocked")])
        card2 = json.loads(self.client.calls[-1][1].request_body.content)
        btn = card2["elements"][-1]["actions"][0]
        self.assertEqual(btn["text"]["content"], "打开网页")
        # base 尾部斜杠被 rstrip，链接形如 {base}?pane={pane_id}
        self.assertEqual(btn["url"], "https://studio.example.com?pane=p_solo1")


class _FakeWsClient:
    """fake SDK ws 客户端：start() 阻塞姿势同真客户端（阻塞在循环里），
    靠 _running 标志退出（fake 非 lark_ws.Client，不走 SDK loop 停令）。"""

    def __init__(self):
        self.started = threading.Event()
        self.start_returned = threading.Event()

    def start(self):
        self.started.set()
        while feishu._running:
            time.sleep(0.02)
        self.start_returned.set()


class TestWsLifecycle(unittest.TestCase):
    """v0.14 补做 F2：上锁→解锁连做三轮，feishu-ws 线程数回到基线、
    fake 客户端的 start() 均返回（stop() 真停＋start() 不攒线程）。"""

    def setUp(self):
        feishu.CONFIG_PATH = Path(tempfile.mkdtemp(prefix="feishu_ws_test_")) / "feishu.json"
        feishu.AUDIT_PATH = feishu.CONFIG_PATH.parent / "audit.jsonl"
        with feishu._lock:
            feishu._config = dict(feishu._default_config)
        feishu._app_id = "cli_test"
        feishu._app_secret = "secret_test"
        feishu._started = False
        feishu._running = False
        feishu._ws_thread = None
        feishu._worker_thread = None
        feishu._ws_client = None
        self._old_factory = feishu.ws_factory
        self._old_notify = feishu.start_notify
        feishu.start_notify = lambda: None  # 提醒线程单例不进本测

    def tearDown(self):
        feishu.stop()
        feishu.ws_factory = self._old_factory
        feishu.start_notify = self._old_notify
        with feishu._lock:
            feishu._config = dict(feishu._default_config)

    @staticmethod
    def _named(name):
        return [t for t in threading.enumerate() if t.name == name]

    def _wait_worker_back_to(self, baseline, timeout=4.0):
        deadline = time.time() + timeout
        while len(self._named("feishu-worker")) > baseline and time.time() < deadline:
            time.sleep(0.02)

    def test_three_lock_unlock_rounds(self):
        clients = []

        def factory():
            c = _FakeWsClient()
            clients.append(c)
            return c

        feishu.ws_factory = factory
        baseline_ws = len(self._named("feishu-ws"))
        baseline_worker = len(self._named("feishu-worker"))
        for rnd in range(3):
            feishu.start()  # 解锁（起新连接）
            self.assertTrue(clients[rnd].started.wait(5),
                            f"第 {rnd + 1} 轮 fake start() 未被调")
            self.assertEqual(len(self._named("feishu-ws")), baseline_ws + 1,
                             f"第 {rnd + 1} 轮 feishu-ws 线程没起来")
            feishu.stop()   # 上锁（真停）
            self.assertTrue(clients[rnd].start_returned.wait(5),
                            f"第 {rnd + 1} 轮 fake start() 未返回（停不掉）")
            self.assertEqual(len(self._named("feishu-ws")), baseline_ws,
                             f"第 {rnd + 1} 轮 feishu-ws 线程未回收")
            self._wait_worker_back_to(baseline_worker)
            self.assertEqual(len(self._named("feishu-worker")), baseline_worker,
                             f"第 {rnd + 1} 轮 feishu-worker 线程攒了")
        # 三轮之后再解锁一次：仍能起新连接（模块级 loop 复用、不撞 already running）
        feishu.start()
        self.assertTrue(clients[3].started.wait(5), "三轮之后再解锁起不来")
        self.assertEqual(len(self._named("feishu-ws")), baseline_ws + 1)
        feishu.stop()
        self.assertTrue(clients[3].start_returned.wait(5))
        self.assertEqual(len(self._named("feishu-ws")), baseline_ws)


class TestNotifyThreadRebuild(unittest.TestCase):
    """v0.15 顺带修复（README 27 排班第 21 班顺带项）：上锁→解锁后提醒线程能重建。

    v0.12 起的「提醒线程一次性」：stop() 后 _notify_loop 随 _running 退出，
    但 start_notify() 见 _notify_thread 句柄非空不再重建——修复后线程退出时自清
    句柄，再解锁即重建（feishu-notify 存活）。"""

    def setUp(self):
        feishu.CONFIG_PATH = Path(tempfile.mkdtemp(prefix="feishu_nt_test_")) / "feishu.json"
        feishu.AUDIT_PATH = feishu.CONFIG_PATH.parent / "audit.jsonl"
        with feishu._lock:
            feishu._config = dict(feishu._default_config)
        self._old_api = feishu._api
        self._old_poll = feishu.NOTIFY_POLL_INTERVAL_S
        feishu._api = lambda *a, **k: {"panes": []}   # 打桩：线程循环零网络、零审计
        feishu.NOTIFY_POLL_INTERVAL_S = 0.02
        self._old = (feishu._notify_thread, feishu._running, feishu._started,
                     feishu._ws_thread, feishu._worker_thread, feishu._ws_client,
                     feishu._app_id, feishu._app_secret, feishu.ws_factory)
        feishu._notify_thread = None
        feishu._app_id = "cli_test"
        feishu._app_secret = "secret_test"
        feishu._started = False
        feishu._running = False
        feishu._ws_thread = None
        feishu._worker_thread = None
        feishu._ws_client = None

    def tearDown(self):
        feishu._running = False
        th = feishu._notify_thread
        if th is not None:
            th.join(timeout=2)
        feishu.stop()
        (feishu._notify_thread, feishu._running, feishu._started,
         feishu._ws_thread, feishu._worker_thread, feishu._ws_client,
         feishu._app_id, feishu._app_secret, feishu.ws_factory) = self._old
        feishu._api = self._old_api
        feishu.NOTIFY_POLL_INTERVAL_S = self._old_poll
        with feishu._lock:
            feishu._config = dict(feishu._default_config)

    @staticmethod
    def _alive():
        return [t for t in threading.enumerate()
                if t.name == "feishu-notify" and t.is_alive()]

    def _wait_alive(self, want, timeout=4.0):
        deadline = time.time() + timeout
        while len(self._alive()) != want and time.time() < deadline:
            time.sleep(0.02)
        return len(self._alive())

    def test_lock_unlock_rebuilds_notify_thread(self):
        feishu._running = True
        feishu.start_notify()
        self.assertEqual(self._wait_alive(1), 1, "首次 start_notify 未起线程")
        self.assertIsNotNone(feishu._notify_thread)
        # 上锁（stop() 同款：翻 _running）→ 线程退出且句柄自清
        feishu._running = False
        self.assertEqual(self._wait_alive(0), 0, "线程没退")
        self.assertIsNone(feishu._notify_thread, "_notify_thread 未自清——重建会被挡")
        # 再解锁：能重建（本班修复点）
        feishu._running = True
        feishu.start_notify()
        self.assertEqual(self._wait_alive(1), 1, "上锁再解锁后提醒线程未重建（一次性 bug）")

    def test_full_start_stop_start_cycle(self):
        """产品路径：start()（ws＋notify）→ stop() → start()，feishu-notify 重建且存活."""
        clients = []

        def factory():
            c = _FakeWsClient()
            clients.append(c)
            return c

        feishu.ws_factory = factory
        feishu.start()   # 解锁：起 ws＋worker＋notify
        self.assertTrue(clients[0].started.wait(5), "fake ws start() 未被调")
        self.assertEqual(self._wait_alive(1), 1, "start() 未起提醒线程")
        feishu.stop()    # 上锁：ws 真停，notify 随 _running 退出
        self.assertTrue(clients[0].start_returned.wait(5), "fake ws start() 未返回")
        self.assertEqual(self._wait_alive(0), 0, "stop() 后提醒线程没退")
        self.assertIsNone(feishu._notify_thread, "提醒线程句柄未自清")
        feishu.start()   # 再解锁：notify 重建（修复点）
        self.assertTrue(clients[1].started.wait(5), "再解锁 ws 起不来")
        self.assertEqual(self._wait_alive(1), 1, "再解锁后提醒线程未重建")
        self.assertTrue(feishu._notify_thread.is_alive())
        feishu.stop()
        self.assertTrue(clients[1].start_returned.wait(5))


if __name__ == "__main__":
    unittest.main(verbosity=2)
