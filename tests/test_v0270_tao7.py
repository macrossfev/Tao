#!/usr/bin/env python3
"""v0.27.0 单测：T-RUST-7 tao-agent 三能力接线钉（2026-12-13）.

① 静态钉：
   - claude_seat.sh tao 分支默认传 --skills-dir /app/tao-skills 与 --seat（席位名）；
   - Dockerfile.product.tao 打入 tao-skills、建 /usr/local/bin/tao-msg 软链、ENV STUDIO_ENGINE=tao；
   - tao-skills/ 五套技能（captain／footman／wiki／desktop-browser／wiki-triage）各带 name frontmatter；
   - tao-agent 侧接线：msg.rs／wiki.rs 模块、cron 持久化默认文件、cli 四个新参数、
     tools 三个 Wiki 工具名；
   - product_assets.py 资产表含 tao-skills（第 10 项）。
② 真二进制 msg 子命令往返（musl 二进制已编译才跑，否则跳过）：
   tao-msg msg send ×2 → msg list 见 2 条（from/text 保序），不消费。

跑法（容器内或宿主）：python3 -I -B tests/test_v0270_tao7.py   （标准库 unittest）
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SEAT_SH = (ROOT / "scripts" / "tao_seat.sh").read_text(encoding="utf-8")
DOCKERFILE_TAO = (ROOT / "Dockerfile.product.tao").read_text(encoding="utf-8")
ASSETS_PY = (ROOT / "scripts" / "product_assets.py").read_text(encoding="utf-8")
MAIN_RS = (ROOT / "tao-agent" / "src" / "main.rs").read_text(encoding="utf-8")
CLI_RS = (ROOT / "tao-agent" / "src" / "cli.rs").read_text(encoding="utf-8")
CRON_RS = (ROOT / "tao-agent" / "src" / "cron.rs").read_text(encoding="utf-8")
TOOLS_RS = (ROOT / "tao-agent" / "src" / "tools.rs").read_text(encoding="utf-8")
TAO_SKILLS = ROOT / "tao-skills"
TAO_BIN = ROOT / "tao-agent" / "target-musl" / "x86_64-unknown-linux-musl" / "release" / "tao-agent"


class StaticPins(unittest.TestCase):
    """① 接线静态钉。"""

    def test_seat_sh_tao_branch_passes_skills_and_seat(self):
        # DEV-TAO-3 对齐：--seat 传解析到的唯一座位号（$_seat_id），解析不到才
        # 退回目录尾段（$_tao_seat）；角色/座位标签走 --role/--seat-label 旗标
        # （位置参数与第 3 位的会话号冲突，开机新拉时整体左移——T-RUST-9 缺陷）。
        self.assertIn("--skills-dir /app/tao-skills", SEAT_SH)
        self.assertIn('--seat "$_seat_id"', SEAT_SH)
        self.assertIn('_seat_id="${_tao_resolved:-$_tao_seat}"', SEAT_SH)
        self.assertIn('_tao_seat="$(basename "$(pwd)")"', SEAT_SH)
        self.assertIn('--seat-label)', SEAT_SH)

    def test_dockerfile_tao_has_skills_and_symlink(self):
        self.assertIn("ENV STUDIO_ENGINE=tao", DOCKERFILE_TAO)
        self.assertIn("COPY tao-skills/ /app/tao-skills/", DOCKERFILE_TAO)
        self.assertIn("RUN ln -sfn tao-agent /usr/local/bin/tao-msg", DOCKERFILE_TAO)
        self.assertIn("COPY --chmod=0755 engine/tao-agent /usr/local/bin/tao-agent",
                      DOCKERFILE_TAO)

    def test_tao_skills_five_entries_with_frontmatter(self):
        # DEV-TAO-4（五）对齐：职能技能根目录四套（wiki 挂 warden 职能）＋
        # persona/ 三个人格技能容器（wiki 容器里带专属 wiki-triage）。
        for skill, must in (("captain", "tao-msg msg send"),
                            ("footman", "tao-msg msg send"),
                            ("wiki", "WikiRawPut"),
                            ("desktop-browser", "DISPLAY=:99"),
                            ("persona/cap1", "cap1"),
                            ("persona/mechanics", "mechanics"),
                            ("persona/wiki", "wiki"),
                            ("persona/wiki/wiki-triage", "_meta/commit.sh")):
            p = TAO_SKILLS / skill / "SKILL.md"
            self.assertTrue(p.is_file(), f"缺技能 {p}")
            text = p.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), f"{skill} 缺 frontmatter")
            self.assertIn("description: ", text, f"{skill} frontmatter 缺 description")
            desc = next(ln for ln in text.splitlines() if ln.startswith("description:"))
            self.assertRegex(desc, r"^description: \S.*\S$", f"{skill} 的 description 应是单行（引擎只认单行，折叠写法在技能清单里显示成一个 >）")
            if "/" not in skill:
                self.assertIn(f"name: {skill}", text, f"{skill} frontmatter 缺 name")
            self.assertIn(must, text, f"{skill} 正文缺关键串 {must}")
        # 人格技能不再空绑：绑定表出厂 skills_dir 指 persona 容器（seats.rs 默认值，
        # 用 ps() 模板生成 /app/tao-skills/persona/<人>）
        seats_rs = (ROOT / "tao-agent" / "src" / "seats.rs").read_text(encoding="utf-8")
        self.assertIn('"/app/tao-skills/persona/{}"', seats_rs)
        self.assertIn('&ps("cap1")', seats_rs)
        self.assertIn('&ps("mechanics")', seats_rs)
        self.assertIn('&ps("wiki")', seats_rs)

    def test_agent_source_wiring(self):
        self.assertIn("mod msg;", MAIN_RS)
        self.assertIn("mod wiki;", MAIN_RS)
        self.assertIn('Some("msg")', MAIN_RS)  # msg 子命令路由
        self.assertIn("BusInbox::maybe_start", MAIN_RS)
        self.assertIn("Scheduler::with_persist", MAIN_RS)
        # cli 四个新参数
        for flag in ('"--seat"', '"--bus-dir"', '"--cron-file"', '"--wiki-dir"'):
            self.assertIn(flag, CLI_RS)
        # cron 持久化默认文件
        self.assertIn('"/app/data/tao-cron.json"', CRON_RS)
        self.assertIn("load_and_restore", CRON_RS)
        # 三个 Wiki 工具
        for tool in ('"WikiSearch"', '"WikiRead"', '"WikiRawPut"'):
            self.assertIn(tool, TOOLS_RS)
        self.assertIn("pub fn wiki_tools", TOOLS_RS)

    def test_assets_have_tao_skills(self):
        self.assertIn('"name": "tao-skills"', ASSETS_PY)
        self.assertIn('"ctx": "tao-skills"', ASSETS_PY)
        self.assertIn('APP_DIR / "tao-skills"', ASSETS_PY)


@unittest.skipUnless(TAO_BIN.is_file(), "tao-agent musl 二进制未编译，跳过真二进制钉")
class RealBinMsgRoundtrip(unittest.TestCase):
    """② 真二进制 msg 子命令往返（不依赖 API key）。"""

    def test_send_and_list_roundtrip(self):
        # DEV-TAO-3 对齐：T-RUST-9 起 msg send 默认「新单」语义——投递文本带
        # <tao:message … mode="new"> 包装（收方据此先清场再接，正文在收方剥壳后
        # 才进模型，系统提示词已声明该格式，技能说明与之无冲突）。故文件队列
        # 落盘与 msg list 展示的都是包装文本——测试与实际行为对齐。
        with tempfile.TemporaryDirectory(prefix="tao7-bus-") as td:
            bus = str(Path(td) / "bus")
            r1 = subprocess.run(
                [str(TAO_BIN), "msg", "send", "--bus-dir", bus, "--from", "cap1",
                 "w1:p2", "第一条任务"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            r2 = subprocess.run(
                [str(TAO_BIN), "msg", "send", "--bus-dir", bus, "--from", "relena",
                 "w1:p2", "第二条任务"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            # list 两次都是 2 条（只看不消费）；正文带新单包装
            for _ in range(2):
                rl = subprocess.run(
                    [str(TAO_BIN), "msg", "list", "--bus-dir", bus, "w1:p2"],
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(rl.returncode, 0, rl.stdout + rl.stderr)
                self.assertIn("2 条待收消息", rl.stdout)
                self.assertIn('from=cap1 <tao:message from="cap1" mode="new">第一条任务</tao:message>',
                              rl.stdout)
                self.assertIn('from=relena <tao:message from="relena" mode="new">第二条任务</tao:message>',
                              rl.stdout)
            # 队列文件确实落盘（JSON 含 from/text；text＝包装文本，收方 parse_wrap 剥壳）
            inbox = Path(bus) / "w1:p2"
            files = sorted(inbox.glob("*.json"))
            self.assertEqual(len(files), 2)
            body = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(body["from"], "cap1")
            self.assertEqual(body["text"],
                             '<tao:message from="cap1" mode="new">第一条任务</tao:message>')


if __name__ == "__main__":
    unittest.main(verbosity=2)
