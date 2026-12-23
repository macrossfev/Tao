#!/usr/bin/env python3
"""UX20-2a 班（2026-12-20）：原生唯一拉起器 tao_seat.sh 的参数/环境/恢复钉（假 tao-agent 实跑）。

backend/main.py seat_cmd 与 scripts/seed_sandbox.py 的拉起命令现在是
  bash /app/scripts/tao_seat.sh <model> <effort> [会话号] --role <角色> --宿标 --
UX20-2a（J 2026-12-20 定）：脚本只 exec tao-agent——没有默认/回退 exec claude 分支
（旧 claude_seat.sh 已改名，无产品可见别名）。会话号守卫（DEV-TAO-5）保留：
第 3 位以 - 开头一律不是会话号，置空全新起。

做法：临时目录放假 tao-agent（seats resolve 子命令回一行座位号；引擎调用则打印
arg:/env: 行）与假 vault（已登记/未登记两种），目录顶在 PATH 最前，实跑
scripts/tao_seat.sh，断言引擎收到的参数与环境（凭据经假 vault 注入，不落盘）。
覆盖工单必测：默认 native、无恢复号、有效恢复号（--load-history＋会话文件在）、
有旗标、DISPLAY=:99、座位/技能、缺配置路径（缺密钥照常 exec 引擎 rc 直通、
不吞失败；Tao 原生名优先）。
"""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEAT_SH = ROOT / "scripts" / "tao_seat.sh"
MODEL = "glm-5.4[1m]"
UUID = "1f2e3d4c-5b6a-4478-899a-aabbccddeeff"

FAKE_TAO_AGENT = """#!/bin/sh
# 假 tao-agent：seats resolve 子命令回一行座位号；引擎调用则打印参数与相关环境
if [ "$1" = "seats" ]; then
  echo "cap1:cap1"
  exit 0
fi
for a in "$@"; do printf 'arg:%s\\n' "$a"; done
for k in TAO_MODEL TAO_BASE_URL TAO_API_KEY TAO_AUTO_COMPACT_WINDOW DISPLAY TAO_CONFIG_DIR; do
  v="$(printenv "$k" 2>/dev/null || true)"
  [ -n "$v" ] && printf 'env:%s=%s\\n' "$k" "$v"
done
exit 0
"""

FAKE_VAULT_OK = """#!/bin/sh
# vault CLI 形态：vault resolve <名字> → 名字在 $2
case "$2" in
  llm_base_url) echo "http://fake.base" ;;
  llm_api_key) echo "fake-key" ;;
  llm_auto_compact_window) echo "123456" ;;
  *) exit 23 ;;
esac
"""

FAKE_VAULT_EMPTY = """#!/bin/sh
exit 23
"""

FAKE_CLAUDE = """#!/bin/sh
echo "claude-was-executed" >> "$CLAUDE_CALL_MARKER"
exit 42
"""


def run_launcher(extra_args, vault_src=FAKE_VAULT_OK, home=None, sid_file=None):
    """临时目录放假 tao-agent／vault／claude 顶在 PATH 最前，实跑拉起器。
    sid_file=UUID：先在 home/projects/<munged>/ 预放该会话文件再跑（恢复号用例）。"""
    with tempfile.TemporaryDirectory(prefix="devtao5-") as td:
        bin_dir = Path(td) / "bin"
        bin_dir.mkdir()
        munged = str(bin_dir).replace("/", "-")
        if sid_file:
            sess_dir = home / "projects" / munged
            sess_dir.mkdir(parents=True, exist_ok=True)
            (sess_dir / f"{sid_file}.jsonl").write_text("", encoding="utf-8")
        for name, body in (("tao-agent", FAKE_TAO_AGENT),
                           ("vault", vault_src),
                           ("claude", FAKE_CLAUDE)):
            fake = bin_dir / name
            fake.write_text(body, encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        marker = Path(td) / "claude-called.marker"
        if home is None:
            home = Path(td) / "home"
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        env["CLAUDE_CONFIG_DIR"] = str(home)
        env["CLAUDE_CALL_MARKER"] = str(marker)
        env.pop("DISPLAY", None)       # 钉 DISPLAY 兜底默认
        env.pop("TAO_SEAT", None)
        env.pop("TAO_CONFIG_DIR", None)
        cwd = bin_dir
        proc = subprocess.run(
            ["bash", str(SEAT_SH), MODEL, "high"] + extra_args,
            capture_output=True, text=True, env=env, cwd=str(cwd), timeout=30)
        return {"proc": proc, "cwd": cwd, "home": home, "munged": munged,
                "marker": marker}


def env_lines(out: str) -> dict[str, str]:
    return dict(ln[len("env:"):].split("=", 1) for ln in out.splitlines()
                if ln.startswith("env:"))


def args_of(out: str) -> list[str]:
    return [ln[len("arg:"):] for ln in out.splitlines() if ln.startswith("arg:")]


class DevTao5SeatLauncherRegression(unittest.TestCase):
    """假 tao-agent 实跑拉起器，钉原生引擎最终收到的参数与环境（UX20-2a 契约）."""

    def test_a_default_native_flags_without_session_id(self):
        """(a) 默认 native、无恢复号带旗标：引擎收 --effort/--permission-mode/技能/座位，
        无 --resume；TAO_* 已从 vault 导出；DISPLAY 兜底 :99；旧引擎二进制从未被调."""
        r = run_launcher(["--role", "captain", "--seat-label", "cap1"])
        p = r["proc"]
        self.assertEqual(p.returncode, 0, p.stderr)
        args = args_of(p.stdout)
        i = args.index("--session-file")
        self.assertEqual(args, [
            "--effort", "high",
            "--permission-mode", "acceptEdits",
            "--skills-dir", "/app/tao-skills",
            "--seat", "cap1:cap1",                       # 绑定表解析到唯一座位号
            "--session-file", args[i + 1],
            "--tao-seat", "cap1:cap1",
        ])
        self.assertTrue(args[i + 1].startswith(str(r["home"] / "projects" / r["munged"])))
        self.assertTrue(args[i + 1].endswith(".jsonl"))
        self.assertNotIn("--load-history", args)
        env = env_lines(p.stdout)
        self.assertEqual(env.get("TAO_MODEL"), MODEL)
        self.assertEqual(env.get("TAO_BASE_URL"), "http://fake.base")
        self.assertEqual(env.get("TAO_API_KEY"), "fake-key")
        self.assertEqual(env.get("TAO_AUTO_COMPACT_WINDOW"), "123456")
        self.assertEqual(env.get("DISPLAY"), ":99")
        self.assertFalse(r["marker"].exists(), "旧引擎二进制不得被拉起器调用")

    def test_b_valid_session_id_resumes_with_history(self):
        """(b) 有效恢复号（完整 UUID 且会话文件在）：续写那一份＋--load-history."""
        with tempfile.TemporaryDirectory(prefix="devtao5-home-") as htd:
            home = Path(htd)
            r = run_launcher([UUID, "--role", "captain", "--seat-label", "cap1"],
                             home=home, sid_file=UUID)
            p = r["proc"]
            self.assertEqual(p.returncode, 0, p.stderr)
            args = args_of(p.stdout)
            self.assertIn("--load-history", args)
            self.assertIn(f"{r['home']}/projects/{r['munged']}/{UUID}.jsonl", args)
            self.assertNotIn(UUID, args, "会话号不透传给引擎参数（走 --session-file）")

    def test_c_missing_key_still_execs_engine_rc_passthrough(self):
        """(c) 缺配置路径：vault 未登记 → 不导出 TAO_* 密钥，脚本照常 exec 引擎
        （rc 直通＝不吞失败）；脚本输出不再扔旧环境变量名。"""
        r = run_launcher([], vault_src=FAKE_VAULT_EMPTY)
        p = r["proc"]
        self.assertEqual(p.returncode, 0, p.stderr)   # 引擎 rc 直通（假引擎退 0）
        env = env_lines(p.stdout)
        self.assertNotIn("TAO_API_KEY", env)
        self.assertNotIn("TAO_BASE_URL", env)
        self.assertNotIn("ANTHROPIC", p.stdout + p.stderr, "不再向人扔旧环境变量名")
        self.assertIn("arg:--effort", p.stdout)

    def test_d_no_claude_fallback_with_garbage_sid(self):
        """(d) 会话号守卫（DEV-TAO-5 保留）：--role 顶到第 3 位也不许变成恢复，
        且无 claude 回退分支可掉。"""
        r = run_launcher(["--role", "footman", "--seat-label", "footman1"])
        p = r["proc"]
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("--load-history", args_of(p.stdout))
        self.assertFalse(r["marker"].exists(), "无回退 exec claude 分支")


if __name__ == "__main__":
    unittest.main()
