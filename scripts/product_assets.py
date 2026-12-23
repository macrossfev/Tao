#!/usr/bin/env python3
"""product_assets.py — 产品镜像构建上下文暂存（README 二十八 2 小节）.

用法：
    python3 scripts/product_assets.py stage --context <目录>            （原版：10 项资产）
    python3 scripts/product_assets.py stage --context <目录> --tao      （Tao 纯净版：5 项，见下）
    python3 scripts/product_assets.py stale-check --base-created <unix秒>

行为：
- 暂存 10 项资产到 <目录>（清空并重建）：
    engine/ucc-glm53flash        AI 引擎二进制（Bun 原生编译）
    herdr/herdr.real             herdr 二进制
    ucc-ro/skills                共享技能
    ucc-ro/agents                子代理定义
    ucc-ro/cc-continuity         cc-continuity（镜像内同绝对路径，软链才解析）
    personality/                 人格文件
    ntd-avatars/                 NTD 头像
    installers/                  「挂载到桌面」安装包（逐个对 manifest.json 校验；
                                 暂存／指纹／校验都跳过 linux/ 子目录——Linux deb
                                 已解包进基底镜像 /opt，产品不带，第 27 班补做）
  再放一份仓库根 Dockerfile.product 副本与 build-info.json。
- 同一文件系统用硬链接（os.link），失败退回复制；目录里的软链原样保留（不跟进）。
- __pycache__ 目录与 *.pyc 复制时跳过，不进上下文。
- 白名单自查：上下文里出现 .env*、.claude.json、*.sops、age.key* 任一 →
  打印每个违规路径、退出码 3。
- 安装包校验：manifest.json 每条 filename 必须在、size 与 sha256 相符；
  缺文件 → 提示「先跑 bash scripts/fetch_installers.sh」退出码 2；不符 → 退出码 4。
- Tao 纯净版（stage --tao；「原始状态包」，2026-12-17）：班子的五样不进包——共享技能库 skills、子代理 agents、
  cc-continuity、人格目录 personality、ntd-avatars；只暂存其余 5 项（engine、tao-engine、tao-skills、herdr、
  installers）。纯净 Tao 版的出包入口 scripts/build_product_tao.sh 走这一档；原版（Dockerfile.product）
  不带 --tao、十项照旧。build-info.json 的 assets 随之是 5 条。
- stale-check（K5）：比基底镜像的构建时刻——源码里有更新的改动就退出码 2，
  提示用 scripts/build_dev_image.sh 重建基底（产品镜像会带着旧代码：第 25 班首做
  首次产品回归 404 就是基底早于修正、修正只活在挂载里）。两个出包入口
  （build_product.sh、build_product_tao.sh）被拦时会自己重建，一般不用手敲（DEPS-3a，2026-12-16）。

资产根覆盖（测试用）：PRODUCT_ASSET_ROOT（下设同名子目录：engine、herdr、ucc-ro、
personality、ntd-avatars、installers）与 PRODUCT_INSTALLERS_DIR（仅覆盖 installers）；
默认取 README 二十八 2 小节资产表的服务器真路径。

只用标准库。
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent

# ---- 资产表（README 二十八 2 小节）：ctx ＝ 上下文内相对路径 -------------------
ASSETS: list[dict] = [
    {"name": "engine",       "ctx": "engine/ucc-glm53flash", "kind": "file",
     "default": "/root/.local/share/ucc/profiles/glm53flash/ucc-glm53flash"},
    {"name": "tao-engine",   "ctx": "engine/tao-agent", "kind": "file",
     "default": str(APP_DIR / "tao-agent" / "target-musl" / "x86_64-unknown-linux-musl" / "release" / "tao-agent")},
    {"name": "tao-skills",   "ctx": "tao-skills",       "kind": "dir",
     "default": str(APP_DIR / "tao-skills")},
    {"name": "herdr",        "ctx": "herdr/herdr.real",      "kind": "file",
     "default": "/root/.local/bin/herdr.real"},
    {"name": "skills",       "ctx": "ucc-ro/skills",         "kind": "dir",
     "default": "/root/.local/share/ucc/shared/skills"},
    {"name": "agents",       "ctx": "ucc-ro/agents",         "kind": "dir",
     "default": "/root/.local/share/ucc/shared/agents"},
    {"name": "cc-continuity", "ctx": "ucc-ro/cc-continuity", "kind": "dir",
     "default": "/root/.local/share/ucc/shared/cc-continuity"},
    {"name": "personality",  "ctx": "personality",           "kind": "dir",
     "default": "/root/share/config/personality"},
    {"name": "ntd-avatars",  "ctx": "ntd-avatars",           "kind": "dir",
     "default": "/root/share/NTD/ntd-web/public/avatars"},
    {"name": "installers",   "ctx": "installers",            "kind": "dir",
     "default": str(APP_DIR / "static" / "installers")},
]

# Tao 纯净版（「原始状态包」：包里只留产品自己的东西）不带的五样——按资产名；原版十项照旧
TAO_EXCLUDED = frozenset({"skills", "agents", "cc-continuity", "personality", "ntd-avatars"})

# 白名单违规模式（按路径末端匹配）；__pycache__／*.pyc 不算违规，复制时跳过
FORBIDDEN_PATTERNS = [".env*", ".claude.json", "*.sops", "age.key*"]
# K1（24 班补做）：复制与指纹用同一份跳过规则——仓库元数据不是技能，
# .git（目录与 worktree 指针文件）与 .pytest_cache 一律不进上下文。
SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache"}
SKIP_FILES = {".git"}
SKIP_SUFFIXES = (".pyc",)
# 第 27 班补做（必修 2）：installers 资产的暂存、指纹与校验都跳过顶层 linux/ 子目录——
# v0.22.1 起 QQ／微信不进任何镜像（2026-12-06 人令；第 54 班起残留启动器也整件删，
# J 令 2026-12-13），linux/ 只留手动取包用的 deb，不进产品上下文（曾白带 ~402MB）。
# 复制与指纹用同一份跳过规则（K1 同源原则）。
INSTALLERS_SKIP_TOP = frozenset({"linux"})

# K5（stale-check）：盯新鲜度的源码范围——目录与单文件
STALE_SCAN_DIRS = ("backend", "frontend", "scripts", "bin", "sandbox", "packs")
STALE_SCAN_FILES = ("Dockerfile", "requirements.txt")


def _prune_dirs(dirs: list) -> None:
    """os.walk 的 dirs 原地剪枝：跳过 SKIP_DIRS 与 *.pyc 目录."""
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.endswith(".pyc")]


def _skip_file(name: str) -> bool:
    return name.endswith(SKIP_SUFFIXES) or name in SKIP_FILES


def fail(msg: str, code: int):
    print(f"[assets] FAIL: {msg}", file=sys.stderr)
    raise SystemExit(code)


def resolve_sources(tao: bool = False) -> list[dict]:
    """按环境变量覆盖解析资产的真实来源路径；tao=True 是 Tao 纯净版——不带 TAO_EXCLUDED 那五样（5 项）."""
    root = os.environ.get("PRODUCT_ASSET_ROOT") or ""
    inst_dir = os.environ.get("PRODUCT_INSTALLERS_DIR") or ""
    out = []
    for a in ASSETS:
        if tao and a["name"] in TAO_EXCLUDED:
            continue
        if a["name"] == "installers":
            if inst_dir:
                src = inst_dir
            elif root:
                src = str(Path(root) / a["ctx"])
            else:
                src = a["default"]
        elif root:
            src = str(Path(root) / a["ctx"])
        else:
            src = a["default"]
        out.append({**a, "source": src})
    return out


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_file(src: Path, dst: Path) -> None:
    """单文件：同文件系统硬链接，失败退回复制（保元数据）."""
    if src.is_symlink():                      # 软链原样保留（不跟进）
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        os.symlink(os.readlink(src), dst)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def copy_tree(src: Path, dst: Path, skip_top: frozenset = frozenset()) -> int:
    """目录树：软链原样保留不跟进；跳过 .git／.pytest_cache／__pycache__／*.pyc／.git 文件；
    skip_top＝首层不进上下文的子目录名（与 tree_digest 同一份规则）；
    返回暂存条目数（文件＋软链，含目录软链）——build-info 的 file_count 就用这个数."""
    n = 0
    dst.mkdir(parents=True, exist_ok=True)
    for cur, dirs, files in os.walk(src, followlinks=False):
        rel = os.path.relpath(cur, src)
        base = dst if rel == "." else dst / rel
        _prune_dirs(dirs)
        if rel == "." and skip_top:
            dirs[:] = [d for d in dirs if d not in skip_top]
        for d in list(dirs):                  # 遍历副本——循环体内会 remove
            srcp = Path(cur) / d
            dstp = base / d
            if srcp.is_symlink():             # 目录软链：重建链接本身（算一个条目）
                if not dstp.is_symlink():
                    os.symlink(os.readlink(srcp), dstp)
                dirs.remove(d)                # 不跟进
                n += 1
            else:
                dstp.mkdir(parents=True, exist_ok=True)
        for f in files:
            if _skip_file(f):
                continue
            copy_file(Path(cur) / f, base / f)
            n += 1
    return n


def tree_digest(src: Path, skip_top: frozenset = frozenset()) -> str:
    """目录资产的 sha256：对排序后的「相对路径+内容指纹」流做整体哈希；
    跳过规则与 copy_tree 同一份（.git／.pytest_cache／__pycache__／*.pyc／.git 文件，
    加 skip_top 首层子目录）."""
    h = hashlib.sha256()
    for cur, dirs, files in os.walk(src, followlinks=False):
        rel = os.path.relpath(cur, src)
        base = Path(src) if rel == "." else Path(src) / rel
        _prune_dirs(dirs)
        if rel == "." and skip_top:
            dirs[:] = [d for d in dirs if d not in skip_top]
        dirs.sort()
        for d in dirs:
            p = base / d
            if p.is_symlink():
                h.update(f"{(rel + '/' + d).lstrip('./')}\0symlink:{os.readlink(p)}\0".encode())
        for f in sorted(files):
            if _skip_file(f):
                continue
            p = base / f
            key = (rel + "/" + f).lstrip("./")
            if p.is_symlink():
                h.update(f"{key}\0symlink:{os.readlink(p)}\0".encode())
            else:
                h.update(f"{key}\0{sha256_file(p)}\0".encode())
    return h.hexdigest()


def validate_installers(src: Path) -> None:
    """安装包目录按 manifest.json 校验（缺 2 / 不符 4）."""
    manifest = src / "manifest.json"
    if not manifest.is_file():
        fail(f"{src} 缺 manifest.json——先跑 bash scripts/fetch_installers.sh", 2)
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        fail(f"manifest.json 不可读或非法：{e}", 2)
    if not isinstance(entries, list):
        fail("manifest.json 应为 JSON 数组", 2)
    for e in entries:
        fname = e.get("filename") or ""
        if fname.split("/")[0] in INSTALLERS_SKIP_TOP:
            continue          # linux/ 由基底镜像 /opt 自带，产品不校验（第 27 班补做）
        p = src / fname
        if not fname or not p.is_file():
            print(f"[assets] 安装包缺文件: {fname or e}——先跑 bash scripts/fetch_installers.sh")
            raise SystemExit(2)
        size = p.stat().st_size
        if "size" in e and size != e["size"]:
            print(f"[assets] 安装包大小不符: {fname} 清单={e['size']} 实际={size}")
            raise SystemExit(4)
        digest = sha256_file(p)
        if "sha256" in e and digest != e["sha256"]:
            print(f"[assets] 安装包 sha256 不符: {fname} 清单={e['sha256']} 实际={digest}")
            raise SystemExit(4)
    print(f"[assets] installers 校验过 {len(entries)} 项（manifest.json）")


def stage(context: Path, tao: bool = False) -> None:
    sources = resolve_sources(tao)

    # 0) 先验安装包（避免清掉已有上下文之后才发现缺货）
    inst = next(a for a in sources if a["name"] == "installers")
    validate_installers(Path(inst["source"]))

    # 1) 清空并重建上下文
    if context.resolve() == Path("/"):
        fail("context 不能是 /", 1)
    if context.exists():
        shutil.rmtree(context)
    context.mkdir(parents=True)

    # 2) 暂存资产（原版 10 项；--tao 是 Tao 纯净版 5 项）
    assets_info = []
    for a in sources:
        src = Path(a["source"])
        dst = context / a["ctx"]
        if not src.exists() and not src.is_symlink():
            fail(f"资产缺失：{src}", 1)
        if a["kind"] == "file":
            copy_file(src, dst)
            info = {"name": a["name"], "source": a["source"], "kind": "file",
                    "size": src.stat().st_size, "sha256": sha256_file(src)}
            print(f"[assets] {a['name']:<14} file {src} -> {a['ctx']} ({info['size']} B)")
        else:
            skip = INSTALLERS_SKIP_TOP if a["name"] == "installers" else frozenset()
            n = copy_tree(src, dst, skip_top=skip)
            digest = tree_digest(src, skip_top=skip)
            info = {"name": a["name"], "source": a["source"], "kind": "dir",
                    "file_count": n, "sha256": digest}
            print(f"[assets] {a['name']:<14} dir  {src} -> {a['ctx']} ({n} 条暂存)")
        assets_info.append(info)

    # 3) Dockerfile.product 副本
    dockerfile = APP_DIR / "Dockerfile.product"
    if not dockerfile.is_file():
        fail(f"仓库根缺 {dockerfile}", 1)
    shutil.copy2(dockerfile, context / "Dockerfile.product")
    # 4) VERSION 副本（backend 读版本用，README 四十二.5：版本单一真源）
    shutil.copy2(APP_DIR / "VERSION", context / "VERSION")
    # 4b) product.json 副本（RENAME-3c：/api/health 产品指纹与 wsl_start.sh 探针读它，README 四十二.5）
    shutil.copy2(APP_DIR / "product.json", context / "product.json")

    # 4) build-info.json
    version = (APP_DIR / "VERSION").read_text(encoding="utf-8").strip()
    try:
        commit = subprocess.run(
            ["git", "-C", str(APP_DIR.parent), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip() or "unknown"
    except Exception:
        commit = "unknown"
    build_info = {
        "version": version,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_image": f"{json.loads((APP_DIR / 'product.json').read_text(encoding='utf-8'))['image_dev']}:{version}",
        "git_commit": commit,
        "assets": assets_info,
    }
    (context / "build-info.json").write_text(
        json.dumps(build_info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 5) 白名单自查（含 __pycache__／*.pyc／.git 断言）
    violations: list[str] = []
    git_hits: list[str] = []
    pycache_hits: list[str] = []
    for cur, dirs, files in os.walk(context, followlinks=False):
        rel = Path(cur)
        for d in list(dirs):
            if d == ".git" or d == ".pytest_cache":
                git_hits.append(str(rel / d))
            elif d == "__pycache__" or d.endswith(".pyc"):
                pycache_hits.append(str(rel / d))
        _prune_dirs(dirs)
        for f in files:
            if f in SKIP_FILES:
                git_hits.append(str(rel / f))
                continue
            if f.endswith(SKIP_SUFFIXES):
                pycache_hits.append(str(rel / f))
                continue
            if any(fnmatch.fnmatch(f, pat) for pat in FORBIDDEN_PATTERNS):
                violations.append(str(rel / f))
    if violations or git_hits:
        for v in violations + git_hits:
            print(f"[assets] 白名单违规: {v}", file=sys.stderr)
        raise SystemExit(3)
    if pycache_hits:
        for v in pycache_hits:
            print(f"[assets] 上下文混入 __pycache__/*.pyc: {v}", file=sys.stderr)
        raise SystemExit(1)

    flavor = "（Tao 纯净版：不带班子的五样）" if tao else ""
    print(f"[assets] 完成：{context}（{len(sources)} 项资产{flavor}＋Dockerfile.product＋VERSION＋build-info.json）")


def newest_source_mtime() -> tuple[float, Path] | None:
    """源码树里最新的一次文件修改（跳过 __pycache__ 与 *.pyc）.

    范围：STALE_SCAN_DIRS 六个目录 ＋ STALE_SCAN_FILES 两个单文件。
    返回 (mtime, 路径)；没有可比文件时返回 None。
    """
    best_m = 0.0
    best_p: Path | None = None
    for d in STALE_SCAN_DIRS:
        root = APP_DIR / d
        if not root.is_dir():
            continue
        for cur, dirs, files in os.walk(root, followlinks=False):
            _prune_dirs(dirs)
            for f in files:
                if _skip_file(f):
                    continue
                p = Path(cur) / f
                try:
                    m = p.stat().st_mtime
                except OSError:
                    continue
                if m > best_m:
                    best_m, best_p = m, p
    for f in STALE_SCAN_FILES:
        p = APP_DIR / f
        if not p.is_file():
            continue
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m > best_m:
            best_m, best_p = m, p
    return None if best_p is None else (best_m, best_p)


def stale_check(base_created: int) -> None:
    """K5：基底镜像比源码旧就拦下——产品镜像会带着旧代码."""
    newest = newest_source_mtime()
    if newest is None:
        print("[assets] 源码树里没有可比文件，跳过新鲜度检查")
        raise SystemExit(0)
    m, p = newest
    if m > base_created:
        ts = datetime.fromtimestamp(m).isoformat(timespec="seconds")
        print(f"基底镜像比源码旧：最新改动 {p} {ts}，"
              "先重建基底：bash scripts/build_dev_image.sh <开发镜像标签>"
              "（经 build_product.sh／build_product_tao.sh 构建时它们会自己重建；仍被拦、源码只动过文件时间就加 --no-cache）")
        raise SystemExit(2)
    print(f"[assets] 源码不比基底旧（最新改动 {p} "
          f"{datetime.fromtimestamp(m).isoformat(timespec='seconds')}）")
    raise SystemExit(0)


def main() -> None:
    ap = argparse.ArgumentParser(description="产品镜像构建上下文暂存")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("stage", help="暂存资产到 --context 目录（原版 10 项；--tao 是 Tao 纯净版 5 项）")
    sp.add_argument("--context", required=True, type=Path)
    sp.add_argument("--tao", action="store_true",
                    help="Tao 纯净版：不带共享技能库、子代理、cc-continuity、人格目录、ntd-avatars（只暂存 5 项）")
    sc = sub.add_parser("stale-check", help="基底镜像比源码旧就退出码 2")
    sc.add_argument("--base-created", required=True, type=int,
                    help="基底镜像的构建时刻（unix 秒）")
    args = ap.parse_args()
    if args.cmd == "stage":
        stage(args.context, tao=args.tao)
    elif args.cmd == "stale-check":
        stale_check(args.base_created)


if __name__ == "__main__":
    main()
