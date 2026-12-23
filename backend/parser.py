"""终端回显 → 对话气泡轻量解析器。

约定（席位在终端里按下面的格式打印，就进对话流）：
- `[AGENT] 文本`      → 助手气泡
- `[DEMO] 文本`       → 演示步骤气泡（agent 呈现、带 DEMO 标记）
- `[ASK] 文本`        → 提问气泡（前端渲染 y/n 快捷按钮）
- `[SYS] 文本`        → 系统提示（灰色小字）
- `[名字]> 输入`    → 用户气泡（PTY 回显的输入行，席位提示符形如 `[名字]> `）
- 其余行（shell 提示符、命令回显、herdr 框线）→ 不进对话流，只在终端实况可见。
"""

from __future__ import annotations

import re

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]"      # CSI 序列（含 SGR 与光标控制，如 2J/H）
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC（窗口标题等）
    r"|\x1b[=>]"                    # keypad 模式
)

MARK_RE = re.compile(r"^\[(AGENT|DEMO|ASK|SYS)\]\s?(.*)$")
ROLE_PROMPT_RE = re.compile(r"^\[([A-Za-z0-9][A-Za-z0-9_.-]*)\]>\s?(.*)$")

_ROLE_MAP = {"agent": "agent", "demo": "agent", "ask": "ask", "sys": "system"}


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def parse(raw_ansi: str) -> tuple[str, str, list[dict]]:
    """返回 (raw_ansi, plain_text, messages)。

    messages: [{role: user|agent|ask|system, text}]
    """
    plain = strip_ansi(raw_ansi)
    messages: list[dict] = []
    for raw_line in plain.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = MARK_RE.match(line)
        if m:
            role = _ROLE_MAP[m.group(1).lower()]
            text = m.group(2).strip()
            if text:
                messages.append({"role": role, "text": text})
            continue
        m = ROLE_PROMPT_RE.match(line)
        if m:
            text = m.group(2).strip()
            if text:
                messages.append({"role": "user", "text": text})
            continue
        # 其余行不进对话流
    return raw_ansi, plain, messages
