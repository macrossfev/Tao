#!/usr/bin/env python3
"""v0.27.0 单测：T-RUST-9 四件能力接线钉（2026-12-14）.

① 座位绑定表 seats.rs：座位永不变、绑定可改
② 两类技能自动装配 runtime.rs + skill.rs：职能跟座位、人格跟人
③ 派单清场与排队 msg.rs + dispatch.rs + main.rs：先清场再投递、忙时入队、交回执后接
④ 上下文换手 handover.rs：450k 准备 / 500k 优先 / 550k 仅提醒、存档失败不换、加载失败停下

跑法：python3 -I -B tests/test_v0270_rust9.py   （标准库 unittest）
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "tao-agent" / "src"


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


SEATS_RS = read(SRC / "seats.rs")
RUNTIME_RS = read(SRC / "runtime.rs")
MSG_RS = read(SRC / "msg.rs")
DISPATCH_RS = read(SRC / "dispatch.rs")
HANDOVER_RS = read(SRC / "handover.rs")
MAIN_RS = read(SRC / "main.rs")
CLI_RS = read(SRC / "cli.rs")
SAVE_RS = read(SRC / "save.rs")
SKILL_RS = read(SRC / "skill.rs")
UTIL_RS = read(SRC / "util.rs")
SKILL_CAPTAIN = read(ROOT / "tao-skills" / "captain" / "SKILL.md")
SKILL_FOOTMAN = read(ROOT / "tao-skills" / "footman" / "SKILL.md")
LAUNCHER = read(ROOT / "scripts" / "tao_seat.sh")
BACKEND = read(ROOT / "backend" / "main.py")


class SeatsPins(unittest.TestCase):
    """① 座位绑定表。"""

    def test_default_file_and_fields(self):
        self.assertIn('"/app/data/tao-seats.json"', SEATS_RS)
        for f in ("person", "skills_dir", "persona", "display_name", "handover"):
            self.assertIn(f, SEATS_RS)

    def test_seat_classes_immutable_grammar(self):
        for cls in ("cap", "footman", "solo", "warden"):
            self.assertIn(cls, SEATS_RS)
        self.assertIn("座位永不变", SEATS_RS)
        self.assertIn("pub fn parse_seat_id", SEATS_RS)
        self.assertIn("pub fn seat_declared", SEATS_RS)
        self.assertIn("pub fn resolve_seat_id", SEATS_RS)
        self.assertIn("pub fn set_binding", SEATS_RS)

    def test_cli_subcommand_wired(self):
        self.assertIn('Some("seats")', MAIN_RS)
        self.assertIn("SEATS_USAGE", SEATS_RS)
        for cmd in ("init", "list", "bind", "resolve", "skills"):
            self.assertIn(f'"{cmd}"', SEATS_RS)


class AssemblePins(unittest.TestCase):
    """② 两类技能自动装配。"""

    def test_load_many_two_shapes_and_dedupe(self):
        self.assertIn("pub fn load_many", SKILL_RS)
        self.assertIn("take_skill", SKILL_RS)
        self.assertIn("pub fn list_prompt", SKILL_RS)

    def test_function_vs_persona_dirs(self):
        self.assertIn("pub fn function_skill_dirs_in", SEATS_RS)
        self.assertIn("pub fn assemble_dirs_in", SEATS_RS)
        self.assertIn("captain", SEATS_RS)
        self.assertIn("desktop-browser", SEATS_RS)

    def test_runtime_assemble_and_rebuild_on_rotation(self):
        self.assertIn("pub fn assemble_seat", RUNTIME_RS)
        self.assertIn("pub fn perform_rotation", RUNTIME_RS)
        # 清场事件留痕（旧文件路径写进新文件）
        self.assertIn('"clear"', RUNTIME_RS)
        self.assertIn("prev_file", RUNTIME_RS)

    def test_identity_and_persona_into_prompt(self):
        self.assertIn("本席座位", RUNTIME_RS)
        self.assertIn("人格（随绑定走）", RUNTIME_RS)

    def test_skills_command_read_only_view(self):
        self.assertIn('"/skills" =>', MAIN_RS)
        self.assertIn("list_prompt", MAIN_RS)


class ClearQueuePins(unittest.TestCase):
    """③ 派单清场与排队。"""

    def test_clear_rotation_keeps_old_file(self):
        self.assertIn("rotate_session_path", RUNTIME_RS)
        self.assertIn("新单先清场", MAIN_RS)
        self.assertIn("user /clear", MAIN_RS)

    def test_msg_wrap_modes(self):
        self.assertIn("pub fn wrap_order", MSG_RS)
        self.assertIn('mode=\\"new\\"', MSG_RS)
        self.assertIn("pub fn wrap_continue", MSG_RS)
        self.assertIn("pub fn parse_wrap", MSG_RS)
        self.assertIn("pub fn present_incoming", MSG_RS)

    def test_busy_gate_and_pending_queue(self):
        self.assertIn("pub fn has_open_dispatch_for", DISPATCH_RS)
        self.assertIn("send_pending", MSG_RS)
        self.assertIn("pop_pending", MSG_RS)
        # 发送端：忙 → 入队；--continue 才续办
        self.assertIn("已入待办队列", MSG_RS)
        self.assertIn('"--continue"', MSG_RS)
        # 收端：待办接单先清场
        self.assertIn("待办接单", MAIN_RS)
        self.assertIn("has_open_dispatch_for", MAIN_RS)

    def test_skills_reference_new_semantics(self):
        self.assertIn("先清场再投递", SKILL_CAPTAIN)
        self.assertIn("--continue", SKILL_CAPTAIN)
        self.assertIn("一单一会话", SKILL_FOOTMAN)


class HandoverPins(unittest.TestCase):
    """④ 上下文换手。"""

    def test_four_lines(self):
        self.assertIn("pub fn zone_of", HANDOVER_RS)
        self.assertIn("450_000", SEATS_RS)
        self.assertIn("500_000", SEATS_RS)
        self.assertIn("550_000", SEATS_RS)
        self.assertIn("prep_tokens", SEATS_RS)
        self.assertIn("priority_tokens", SEATS_RS)
        self.assertIn("remind_tokens", SEATS_RS)

    def test_attempt_order_archive_verify_then_rotate(self):
        self.assertIn("pub fn attempt", HANDOVER_RS)
        self.assertIn("pub fn verify_archive", HANDOVER_RS)
        # 先写后清：attempt 体内 存档→校验→清场 的顺序
        body = HANDOVER_RS[HANDOVER_RS.index("pub fn attempt"):]
        idx_archive = body.index("archive_to_file_in")
        idx_verify = body.index("verify_archive(&archive)")
        idx_rotate = body.index("perform_rotation")
        self.assertLess(idx_archive, idx_rotate)
        self.assertLess(idx_verify, idx_rotate)

    def test_archive_fail_no_switch_load_fail_locks(self):
        self.assertIn("存档失败不换", HANDOVER_RS)
        self.assertIn("停下报人", HANDOVER_RS)
        self.assertIn("handover_locked", MAIN_RS)
        self.assertIn("reminded_over", MAIN_RS)
        self.assertIn("只提醒不打断", MAIN_RS)

    def test_handover_command_and_idle_check(self):
        self.assertIn('"/handover"', MAIN_RS)
        self.assertIn("zone_of", MAIN_RS)
        self.assertIn("换手完成", MAIN_RS)

    def test_not_compact_based(self):
        # 换手走断点存档不走压缩
        self.assertIn("不走压缩", HANDOVER_RS)


class PlumbingPins(unittest.TestCase):
    """拉起链与断点共用。"""

    def test_launcher_role_and_resolve(self):
        self.assertIn("SEAT_ROLE", LAUNCHER)
        self.assertIn("--tao-seat", LAUNCHER)
        self.assertIn("seats resolve", LAUNCHER)

    def test_backend_passes_role(self):
        self.assertIn("role_type", BACKEND)

    def test_session_rotation_path_util(self):
        self.assertIn("pub fn new_session_id", UTIL_RS)
        self.assertIn("pub fn rotate_session_path", UTIL_RS)

    def test_save_archive_shared_with_handover(self):
        self.assertIn("pub fn archive_to_file_in", SAVE_RS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
