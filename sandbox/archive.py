#!/usr/bin/env python3
# studio-factory: archive v=2
"""archive.py — 沙箱档案库工具（出厂自有整文件，主人不改；README 三十三）。

位置：/share/llmwiki/_meta/archive/archive.py（由出厂段从镜像 /app/sandbox/archive.py 落盘）。
两层知识库的档案库侧：原文（只收 PDF）放 /share/llmwiki/sources/，
llmwiki（notes/＋raw/）是提炼的知识；检索一处查全（query.sh 三处）。

命令：
  init            建骨架（幂等，已有的不覆盖）
  ingest          扫各入档口，按入档单登记入档（查重、发编号、搬件、封面、全文、登记表）
  find <关键词>   登记表「题名」「一句简介」两列大小写不敏感匹配
  grep <关键词>   sources/ 各大类全文 txt 里正则搜

宿主直跑保护（v2）：宿主上 /share/llmwiki 是真知识库，本工具只服务沙箱库——
环境变量 ARCHIVE_WIKI_ROOT 显式设成非空值，或本文件就在 <根>/_meta/archive/
出厂位置，二者满足其一才动手；否则退出 2、一个文件不碰（空值视同未设）。

大类表是数据（加一类只改这张表）：
  文献＝WX、书籍＝SJ

规矩（worker 档案库规矩的沙箱精简版，README 三十三定稿表）：
- 档案只放原文，PDF 才算原件；非 PDF 不碰、不入档。
- 一件档案 = <编号>_<大类>_<原文件名>.pdf ＋ 同名封面 md（进索引）＋ 同名全文 txt（不进索引）。
- 各席交 sources/_inbox/<席位>/：PDF 原件 ＋ 入档单.md（一件一行）。
- 编号 = <大类代码>-<四位序号>，每类独立从 0001 起；ingest 全程持文件锁防并发重号。
- 同内容（sha256 相同）不重复入档：哈希记在已入档件封面 md 的 frontmatter，查重读封面。
- 登记入档归 wiki 席。
"""

import fcntl
import glob
import os
import re
import subprocess
import sys
from datetime import date

# 大类表（数据）：（大类名, 编号代码）。加一类只改这张表。
CATEGORIES = [("文献", "WX"), ("书籍", "SJ")]
CAT_CODE = dict(CATEGORIES)


def _resolve_root() -> tuple[str | None, str]:
    """解析库根；宿主直跑无保护时回 (None, 拒绝原因).

    放行条件（满足其一）：
    - ARCHIVE_WIKI_ROOT 显式设成非空值（空值视同未设）；
    - 本文件真实路径就在 <根>/_meta/archive/ 下（出厂安装位置——沙箱容器里
      落盘为 /share/llmwiki/_meta/archive/archive.py，根即 /share/llmwiki）。
    """
    env = (os.environ.get("ARCHIVE_WIKI_ROOT") or "").strip()
    if env:
        return env, ""
    here = os.path.realpath(__file__)
    d1 = os.path.dirname(here)
    d2 = os.path.dirname(d1)
    if os.path.basename(d1) == "archive" and os.path.basename(d2) == "_meta":
        return os.path.dirname(d2), ""
    return None, ("宿主直跑保护：宿主上 /share/llmwiki 是真知识库，本工具只服务沙箱库；"
                  "测试或干跑请把 ARCHIVE_WIKI_ROOT 指到临时目录后重跑。")


_ROOT, _DENY_REASON = _resolve_root()
WIKI = _ROOT or "/share/llmwiki"  # 被拒时仅占位；main() 会先拦、不碰任何文件
SOURCES = os.path.join(WIKI, "sources")
INBOX = os.path.join(SOURCES, "_inbox")
REGISTRY = os.path.join(SOURCES, "_档案登记表.md")
# ingest 全程文件锁：放工具自己的 _meta/archive/ 下（sources/ 只放档案与登记产物）
LOCK_FILE = os.path.join(WIKI, "_meta", "archive", ".archive.lock")
# 大类目录之外、ingest 不扫也不检索的下划线目录
_SKIP_DIRS = ("_inbox", "_退回", "_非PDF")

REG_HEADER = [
    "# 档案登记表",
    "",
    "一件一行（由 archive.py 维护，登记入档归 wiki 席）；查档案先查本表，",
    "再 `python3 /share/llmwiki/_meta/archive/archive.py grep <关键词>` 搜全文。",
    "",
    "| 编号 | 大类 | 题名 | 一句简介 | 来源 | 入档日 |",
    "|---|---|---|---|---|---|",
]

INBOX_README = """# 入档口（sources/_inbox/）——怎么交档案

各席位与主人把**档案原件（PDF）**放进本目录下自己名字的文件夹：
`sources/_inbox/<席位>/`（主人的入档口是 `sources/_inbox/主人/`；
没有自己席位的目录，就以席位名新建一个）。

同一个目录里放一份 `入档单.md`，**一件档案一行**，五列用 `｜` 分隔：

    文件名｜大类｜它是什么｜什么时候来查它｜来源

例：

    水污染防治法2017.pdf｜文献｜水污染防治法 2017 修正版全文｜查排放标准依据时｜全国人大网

规矩：
- 大类只有 **文献、书籍** 两类（其他以后再说）。
- 只收 **PDF 原件**；非 PDF（Word、图片、网页存档等）不算档案，工具不碰。
- 登记入档（发编号、搬进大类目录、写封面与全文、记登记表）归 **wiki 席**：
  `python3 /share/llmwiki/_meta/archive/archive.py ingest`。
- 入档后的原件在大类目录里（`sources/<大类>/<编号>_<大类>_<原文件名>.pdf`），
  入档口里的副本会被搬走；同内容重复件不入档、原样留在入档口。
"""


# --------------------------------------------------------------- 小工具

def _safe_name(name: str) -> str:
    """原文件名里的路径分隔符与控制字符换成 _，其余不动。"""
    name = name.replace("/", "_").replace("\\", "_").replace("\x00", "_")
    return "".join(("_" if ord(c) < 32 else c) for c in name)


def _sha256(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_pdf(path: str) -> bool:
    """PDF 才算原件：扩展名 .pdf 且文件头是 %PDF-（防网页错误页假 PDF 占编号）。"""
    if not path.lower().endswith(".pdf"):
        return False
    try:
        with open(path, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _registry_rows() -> list[str]:
    """登记表里的数据行（跳过表头与分隔行）。"""
    rows = []
    for ln in _read_text(REGISTRY).splitlines():
        s = ln.strip()
        if not s.startswith("|") or set(s) <= set("|-: "):
            continue
        parts = s.split("|")
        if len(parts) > 1 and "编号" in parts[1]:
            continue  # 表头行
        rows.append(ln)
    return rows


def _category_dirs() -> list[str]:
    """sources/ 下的大类目录（跳过 _inbox 等下划线目录）。"""
    out = []
    try:
        for d in sorted(os.listdir(SOURCES)):
            if d.startswith("_"):
                continue
            p = os.path.join(SOURCES, d)
            if os.path.isdir(p):
                out.append(d)
    except OSError:
        pass
    return out


def _cover_paths() -> list[str]:
    """所有已入档件的封面 md 路径。"""
    out = []
    for d in _category_dirs():
        out.extend(sorted(glob.glob(os.path.join(SOURCES, d, "*.md"))))
    return out


def _frontmatter(text: str) -> dict:
    meta = {}
    if text.lstrip().startswith("---"):
        lines = text.lstrip().splitlines()
        if lines and lines[0].strip() == "---":
            for ln in lines[1:]:
                s = ln.strip()
                if s == "---":
                    break
                if ":" in s:
                    k, v = s.split(":", 1)
                    meta[k.strip()] = v.strip()
    return meta


def _next_seq(cat_dir: str, code: str) -> int:
    """该大类现有最大四位序号＋1（每类从 0001 起）。"""
    mx = 0
    for p in glob.glob(os.path.join(SOURCES, cat_dir, "*.pdf")):
        m = re.match(rf"{re.escape(code)}-(\d{{4}})_", os.path.basename(p))
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1


# --------------------------------------------------------------- init

def cmd_init() -> int:
    """建骨架（幂等，已有的不覆盖）。"""
    print(f"档案库根：{WIKI}")
    made = []
    for cat, _code in CATEGORIES:
        d = os.path.join(SOURCES, cat)
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
            made.append(os.path.relpath(d, WIKI))
    for seat in ("主人", "cap1", "solo1", "resident"):
        d = os.path.join(INBOX, seat)
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
            made.append(os.path.relpath(d, WIKI))
    if not os.path.exists(REGISTRY):
        with open(REGISTRY, "w", encoding="utf-8") as f:
            f.write("\n".join(REG_HEADER) + "\n")
        made.append(os.path.relpath(REGISTRY, WIKI))
    readme = os.path.join(INBOX, "README.md")
    if not os.path.exists(readme):
        with open(readme, "w", encoding="utf-8") as f:
            f.write(INBOX_README)
        made.append(os.path.relpath(readme, WIKI))
    if made:
        print("档案库骨架就绪：新建 " + "、".join(made))
    else:
        print("档案库骨架已在（幂等，未改动）")
    return 0


# --------------------------------------------------------------- ingest

def _parse_order_line(ln: str) -> dict | None:
    """入档单一行：文件名｜大类｜它是什么｜什么时候来查它｜来源。"""
    s = ln.strip().lstrip("-* ").strip()
    if not s or s.startswith("#") or s.startswith("|---"):
        return None
    parts = [p.strip() for p in s.split("｜")]
    if len(parts) < 2 or not parts[0]:
        return None
    return {
        "filename": parts[0],
        "category": parts[1],
        "what": parts[2] if len(parts) > 2 else "",
        "when": parts[3] if len(parts) > 3 else "",
        "source": parts[4] if len(parts) > 4 else "",
        "raw": ln.strip(),
    }


def _inbox_orders(inbox_dir: str) -> tuple[dict[str, dict], str | None]:
    """读该入档口的 入档单.md → {文件名: 单行}; 文件名或大类缺失时给提示。"""
    text = _read_text(os.path.join(inbox_dir, "入档单.md"))
    orders: dict[str, dict] = {}
    for ln in text.splitlines():
        o = _parse_order_line(ln)
        if o:
            orders[o["filename"]] = o
    return orders, (None if text.strip() else "empty")


def _extract_text(pdf_path: str, txt_path: str) -> bool:
    """pdftotext 默认模式提取全文；失败返回 False（PDF 原件照常入档）。"""
    try:
        r = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", pdf_path, txt_path],
            capture_output=True, timeout=120)
        if r.returncode != 0:
            return False
    except (OSError, subprocess.TimeoutExpired):
        return False
    try:
        with open(txt_path, "r", encoding="utf-8", errors="replace") as f:
            return bool(f.read().strip())
    except OSError:
        return False


def _dup_hash() -> dict[str, str]:
    """已入档件 sha256 → 编号（读封面 frontmatter）。"""
    out = {}
    for cp in _cover_paths():
        meta = _frontmatter(_read_text(cp))
        h, no = meta.get("sha256"), meta.get("编号")
        if h and no:
            out.setdefault(h, no)
    return out


def cmd_ingest() -> int:
    """扫各入档口逐件判定；全程持文件锁防并发重号。"""
    print(f"档案库根：{WIKI}")
    if not os.path.isdir(INBOX):
        print("入档口不存在，先跑 init")
        return 1
    dup = _dup_hash()
    added = skipped = failed = 0
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for seat in sorted(os.listdir(INBOX)):
            inbox_dir = os.path.join(INBOX, seat)
            if seat.startswith("_") or not os.path.isdir(inbox_dir):
                continue  # _inbox 根的文件与下划线目录不碰
            orders, _empty = _inbox_orders(inbox_dir)
            for fname in sorted(os.listdir(inbox_dir)):
                src = os.path.join(inbox_dir, fname)
                if not os.path.isfile(src) or fname == "入档单.md":
                    continue
                order = orders.get(fname)
                if order is None:
                    # 逐字符找同名（防首尾空格这类小差异）
                    for k in orders:
                        if k.strip() == fname.strip():
                            order = orders[k]
                            break
                if order is None:
                    print(f"[跳过] 缺入档单：{seat}/{fname}（入档单.md 里没有这一行）")
                    skipped += 1
                    continue
                cat = order["category"]
                if cat not in CAT_CODE:
                    print(f"[跳过] 大类不在表（{cat}）：{seat}/{fname}（只有文献、书籍）")
                    skipped += 1
                    continue
                if not _is_pdf(src):
                    print(f"[跳过] 不是 PDF：{seat}/{fname}（非 PDF 不算档案，不碰）")
                    skipped += 1
                    continue
                sha = _sha256(src)
                if sha in dup:
                    print(f"[跳过] 已有同内容档案 {dup[sha]}：{seat}/{fname}（原件原样留在入档口）")
                    skipped += 1
                    continue
                code = CAT_CODE[cat]
                seq = _next_seq(cat, code)
                no = f"{code}-{seq:04d}"
                base = f"{no}_{cat}_{_safe_name(fname)}"
                dst_pdf = os.path.join(SOURCES, cat, base)
                if os.path.exists(dst_pdf):
                    print(f"[跳过] 目标已存在（不覆盖）：{seat}/{fname} → {cat}/{base}")
                    skipped += 1
                    continue
                try:
                    os.rename(src, dst_pdf)
                    txt_ok = _extract_text(dst_pdf, os.path.join(SOURCES, cat, base[:-4] + ".txt"))
                    title = fname[:-4] if fname.lower().endswith(".pdf") else fname
                    brief = order["what"] or order["when"] or "（未填）"
                    cover = base[:-4] + ".md"
                    extract_line = ("全文提取: 有" if txt_ok
                                    else "全文提取: 空（可能是扫描件）")
                    with open(os.path.join(SOURCES, cat, cover), "w", encoding="utf-8") as f:
                        f.write(
                            "---\n"
                            f"编号: {no}\n大类: {cat}\n题名: {title}\n"
                            f"一句简介: {brief}\n来源: {order['source'] or '（未填）'}\n"
                            f"入档日: {date.today().isoformat()}\n原文件名: {fname}\n"
                            f"sha256: {sha}\n字节数: {os.path.getsize(dst_pdf)}\n"
                            f"{extract_line}\n---\n\n"
                            f"# {no} {title}\n\n"
                            f"- 入档单原行：{order['raw']}\n"
                            f"- 原件：{cat}/{base}\n"
                            f"- 什么时候来查它：{order['when'] or '（未填）'}\n")
                    with open(REGISTRY, "a", encoding="utf-8") as f:
                        f.write(f"| {no} | {cat} | {title} | {brief} "
                                f"| {order['source'] or '（未填）'} | {date.today().isoformat()} |\n")
                except OSError as e:
                    # 单件出错不中断整轮：报原因、继续其余件（有失败退出码 1）
                    print(f"[失败] {seat}/{fname}：{e}")
                    failed += 1
                    continue
                dup[sha] = no
                added += 1
                note = "" if txt_ok else "（全文提取：空，可能是扫描件）"
                print(f"[入档] {seat}/{fname} → {cat}/{base}{note}")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    print(f"入档 {added} 件／跳过 {skipped} 件")
    if failed:
        print(f"失败 {failed} 件")
    return 1 if failed else 0


# --------------------------------------------------------------- find / grep

def cmd_find(keyword: str) -> int:
    """登记表「题名」「一句简介」两列大小写不敏感匹配，打印命中整行。"""
    kw = keyword.lower()
    hits = 0
    for ln in _registry_rows():
        parts = [p.strip() for p in ln.split("|")]
        # | 编号 | 大类 | 题名 | 一句简介 | 来源 | 入档日 |
        title = parts[3] if len(parts) > 3 else ""
        brief = parts[4] if len(parts) > 4 else ""
        if kw in title.lower() or kw in brief.lower():
            print(ln)
            hits += 1
    print(f"命中 {hits} 行")
    return 0 if hits else 1


def cmd_grep(pattern: str) -> int:
    """sources/<大类>/*.txt 全文正则搜，打印「编号　文件名:行号: 命中行」。"""
    try:
        rx = re.compile(pattern)
    except re.error as e:
        print(f"用法错误：关键词不是合法正则（{e}）", file=sys.stderr)
        return 2
    hits = 0
    for d in _category_dirs():
        for p in sorted(glob.glob(os.path.join(SOURCES, d, "*.txt"))):
            base = os.path.basename(p)
            m = re.match(r"([A-Z]+-\d{4})_", base)
            no = m.group(1) if m else "-"
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    for i, ln in enumerate(f, 1):
                        if rx.search(ln):
                            print(f"{no}\t{d}/{base}:{i}: {ln.rstrip()}")
                            hits += 1
            except OSError:
                continue
    print(f"命中 {hits} 行")
    return 0 if hits else 1


USAGE = f"""用法: python3 archive.py <命令> [参数]
  init            建档案库骨架（幂等）
  ingest          扫入档口登记入档（登记入档归 wiki 席）
  find <关键词>   查登记表（题名／一句简介，大小写不敏感）
  grep <关键词>   搜各大类全文 txt（正则）
大类: {'、'.join(f'{n}({c})' for n, c in CATEGORIES)}"""


def main(argv: list[str]) -> int:
    # 宿主直跑保护（v2）：根未显式指到安全目录、且本文件不在出厂位置 → 拒绝、一个文件不碰
    if _ROOT is None:
        print(f"拒绝执行：{_DENY_REASON}", file=sys.stderr)
        return 2
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "init" and len(argv) == 2:
        return cmd_init()
    if cmd == "ingest" and len(argv) == 2:
        return cmd_ingest()
    if cmd == "find" and len(argv) == 3:
        return cmd_find(argv[2])
    if cmd == "grep" and len(argv) == 3:
        return cmd_grep(argv[2])
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
