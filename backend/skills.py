"""沙箱技能/子代理管理（v0.2；UX20-2b2 起不含旧引擎配置初始化）。

数据源（容器内全部只读挂载）：
- /opt/ucc-ro/skills/<name>/SKILL.md  — 全量 81 个技能
- /opt/ucc-ro/agents/*.md             — 全量 85 个子代理定义
状态落盘：/app/data/skills_state.json（容器内可写，默认全量开启）
软链目标：<运行根>/skills/<name>、<运行根>/agents/*.md——运行根由 backend.runtime_paths
统一选址（UX20-2b2 规格 1）。旧引擎 settings.json/.claude.json 的生成/重写链已移除
（UX20-2b2 规格 2）：原生引擎不读这些文件，用户既有文件不读、不改、不删。

红线：本模块绝不写任何 :ro 挂载路径；绝不读取或落盘任何凭据。

CLI（容器内）：
  python3 /app/backend/skills.py sync   # 按 skills_state.json 同步软链
  python3 /app/backend/skills.py scan   # 打印技能扫描结果（调试）
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

try:
    from .runtime_paths import resolve_runtime_home  # UX20-2b2（规格 1）：包内导入
except ImportError:  # 直接脚本执行（python3 /app/backend/skills.py …）无包上下文
    from runtime_paths import resolve_runtime_home  # type: ignore

SKILLS_RO = Path("/opt/ucc-ro/skills")
AGENTS_RO = Path("/opt/ucc-ro/agents")
_RUNTIME_HOME = resolve_runtime_home()
LINK_SKILLS = _RUNTIME_HOME / "skills"
LINK_AGENTS = _RUNTIME_HOME / "agents"
STATE_PATH = Path("/app/data/skills_state.json")

# 7 类归类（按 id/描述关键词，未命中归「通用」）
CATEGORY_RULES = [
    ("CCC 工作流", ("ccc-",)),
    ("人格与席位", (
        "cap1", "solo1", "mechanics", "god", "footman", "stark",
        "wiki", "pic", "work-mode", "task-loop", "superme", "mars-",
    )),
    ("知识库", ("llm-wiki", "load-llmwiki", "save-llmwiki", "obsidian", "ntd-harvest", "defuddle", "meridian")),
    ("开发专家", (
        "expert", "vite-plus", "claude-agent-sdk", "opencli", "paseo",
        "framework-docs", "best-practices", "prompt-engineer",
    )),
    ("运维与网络", ("shellkit", "surge", "sing-box", "computer-use", "restore-sessions", "time-travel", "paseo-committee")),
    ("通信与页面", ("telegram", "feishu", "herdr", "pages", "browser", "moshi", "skillify", "plugin-authoring", "improve")),
]

# 3 档适配度：ready 可直接用 / partial 轻适配 / host_only 依赖宿主
HOST_ONLY_MARKERS = (
    "herdr tab", "herdr pane", "herdr agent", "herdr --machine", "cccd session",
    "lark-cli", "ccc-telegram", "ucc-space", "minimax-usage", "vnc", "5919", "5920",
    "通达信", "doubao", "cdp", "kimi.com", "/quark", "百度网盘", "夸克", "阿里云",
    "/share/download", "ntd-", "tun0", "surge-cli",
)
PARTIAL_MARKERS = (
    "/root/", "mcp__ccc", "ccc-statusd", "mrd", "/share/llmwiki", "/share/config",
    "docker", "page.sui.pics", "sops", "meridian",
)


def _classify(skill_id: str, text: str) -> str:
    low = f"{skill_id} {text}".lower()
    for cat, keys in CATEGORY_RULES:
        if any(k in low for k in keys):
            return cat
    return "通用"


def _portability(skill_id: str, text: str) -> str:
    low = f"{skill_id} {text}".lower()
    if any(k in low for k in HOST_ONLY_MARKERS):
        return "host_only"
    if any(k in low for k in PARTIAL_MARKERS):
        return "partial"
    return "ready"


def _parse_skill(skill_dir: Path) -> dict | None:
    sm = skill_dir / "SKILL.md"
    if not sm.is_file():
        return None
    try:
        raw = sm.read_text(encoding="utf-8", errors="replace")[:4000]
    except OSError:
        return None
    name, desc = skill_dir.name, ""
    portability: str | None = None
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 2:
            for line in parts[1].splitlines():
                if line.startswith("name:") and not name:
                    name = line.split(":", 1)[1].strip()
                elif line.startswith("description:"):
                    desc = line.split(":", 1)[1].strip()
                elif line.startswith("portability:"):
                    portability = line.split(":", 1)[1].strip()
    if not desc:
        for line in raw.splitlines():
            if line.strip() and not line.startswith(("#", "---", "name:", "description:")):
                desc = line.strip()
                break
    text = raw
    # v0.20 适配度显式覆盖：frontmatter 写 portability: ready/partial/host_only
    # 时优先于标记启发式（如 vnc 是沙箱专用，正文中「vnc」标记会把它误判 host_only）。
    if portability in ("ready", "partial", "host_only"):
        final_portability = portability
    else:
        final_portability = _portability(skill_dir.name, text)
    return {
        "id": skill_dir.name,
        "name": name or skill_dir.name,
        "description": desc[:300],
        "category": _classify(skill_dir.name, text),
        "portability": final_portability,
    }


def load_state() -> dict:
    """读 skills_state.json；缺失时默认全量开启。"""
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def scan_skills() -> list[dict]:
    state = load_state()
    out = []
    if not SKILLS_RO.is_dir():
        return out
    for d in sorted(SKILLS_RO.iterdir()):
        if d.name.startswith(".") or not d.is_dir():
            continue
        info = _parse_skill(d)
        if info is None:
            continue
        info["enabled"] = bool(state.get(info["id"], True))
        out.append(info)
    return out


def agents_list() -> list[str]:
    if not AGENTS_RO.is_dir():
        return []
    names = []
    for p in sorted(AGENTS_RO.iterdir()):
        if p.name.startswith("."):
            continue
        if p.is_file() and p.suffix == ".md":
            names.append(p.stem)
        elif p.is_dir() and any(x.suffix == ".md" for x in p.iterdir()):
            names.append(p.name)
    return names


def sync_links() -> dict:
    """按 state 同步技能软链（enabled 才链），agents 全量软链。幂等。"""
    LINK_SKILLS.mkdir(parents=True, exist_ok=True)
    LINK_AGENTS.mkdir(parents=True, exist_ok=True)
    state = load_state()
    linked, removed = 0, 0
    for d in SKILLS_RO.iterdir() if SKILLS_RO.is_dir() else []:
        if d.name.startswith(".") or not d.is_dir():
            continue
        dst = LINK_SKILLS / d.name
        enabled = bool(state.get(d.name, True))
        already = dst.is_symlink() and os.readlink(dst) == str(d)
        if enabled and not already:
            if dst.is_symlink() or dst.exists():
                dst.unlink()
            dst.symlink_to(d)
            linked += 1
        elif not enabled and (dst.is_symlink() or dst.exists()):
            dst.unlink()
            removed += 1
    agents = 0
    for p in AGENTS_RO.iterdir() if AGENTS_RO.is_dir() else []:
        if p.name.startswith("."):
            continue
        if p.is_file() and p.suffix == ".md":
            dst = LINK_AGENTS / p.name
            if not dst.is_symlink():
                if dst.exists():
                    dst.unlink()
                dst.symlink_to(p)
            agents += 1
    return {"skills_linked": linked, "skills_removed": removed, "agents_linked": agents}


def set_enabled(skill_id: str, enabled: bool) -> None:
    state = load_state()
    state[skill_id] = bool(enabled)
    save_state(state)
    dst = LINK_SKILLS / skill_id
    src = SKILLS_RO / skill_id
    if enabled:
        if src.is_dir() and not dst.is_symlink():
            if dst.exists():
                dst.unlink()
            dst.symlink_to(src)
    else:
        if dst.is_symlink():
            dst.unlink()
        elif dst.exists():
            dst.unlink()


def bulk(mode: str) -> dict:
    """enable_all 全开 / portable_only 仅留 ready / disable_host_only 关掉依赖宿主的。"""
    skills = scan_skills()
    changed = 0
    for s in skills:
        if mode == "enable_all":
            new = True
        elif mode == "portable_only":
            new = s["portability"] == "ready"
        elif mode == "disable_host_only":
            new = s["portability"] != "host_only"
        else:
            raise ValueError(f"未知 bulk 模式: {mode}")
        if new != s["enabled"]:
            set_enabled(s["id"], new)
            changed += 1
    return {"changed": changed, "mode": mode}


# UX20-2b2（规格 2）：旧引擎配置初始化（settings.json/.claude.json 生成/重写、
# trust_cwd 免信任表）已整体移除——原生引擎不读这些文件，用户既有文件不读改删；
# 技能货架 scan/sync 行为照旧。


def cli(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd = argv[0]
    if cmd == "sync":
        print(json.dumps(sync_links(), ensure_ascii=False))
    elif cmd == "scan":
        ss = scan_skills()
        cats: dict[str, int] = {}
        ports: dict[str, int] = {}
        for s in ss:
            cats[s["category"]] = cats.get(s["category"], 0) + 1
            ports[s["portability"]] = ports.get(s["portability"], 0) + 1
        print(json.dumps({"total": len(ss), "categories": cats, "portability": ports,
                          "agents": len(agents_list())}, ensure_ascii=False, indent=1))
    else:
        print(f"未知子命令: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
