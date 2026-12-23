#!/usr/bin/env python3
"""席位拉起前的工作区说明准备（UX20-2a 规格六）。

tao_seat.sh 在 exec 引擎前调用：对当前受支持工作目录（输出根 /share 之下）调
sandbox_docs.write_tao_md —— 幂等：已有 Tao.md 原样保留；恰有一份旧名文件原字节
无损迁移；冲突（新旧并存／两份旧名并存／Tao.md 非常规文件）打印冲突路径并以退出
码 3 结束，席位不启动、不伪称已读新文档。输出根外的目录不造文档、按跳过处理
（退出码 0），不算迁移失败。本脚本只写组级说明，不打印文件正文、不碰任何凭据。

环境变量 TAO_DOC_OUTPUT_ROOT（隔离验证用）：把输出根临时指到别处（单测的临时根），
真机/容器不设该变量。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import sandbox_docs as sd  # noqa: E402

EXIT_CONFLICT = 3


def _conflict_paths(cwd: Path) -> list[Path] | None:
    """目录里是否已是冲突局面（Tao.md 与旧名并存／两份旧名并存／Tao.md 非常规文件）。"""
    target = cwd / sd.TAO_MD_NAME
    legacy = [cwd / q for q in sd._LEGACY_NAMES if (cwd / q).is_file()]
    if target.exists() and not target.is_file():
        return [target]
    if target.is_file() and legacy:
        return [target, *legacy]
    if len(legacy) > 1:
        return legacy
    return None


def main(argv: list[str]) -> int:
    if not argv:
        print("用法: seat_doc_prep.py <cwd> [kind] [name]", file=sys.stderr)
        return 2
    cwd_s = argv[0]
    kind = argv[1] if len(argv) > 1 else ""
    name = argv[2] if len(argv) > 2 else ""
    override = os.environ.get("TAO_DOC_OUTPUT_ROOT", "")
    if override:
        sd.OUTPUT_ROOT = override  # 隔离验证：临时根代替 /share（真机不设）
    inside = cwd_s == sd.OUTPUT_ROOT or cwd_s.startswith(sd.OUTPUT_ROOT + "/")
    if not inside:
        print(f"[seat_doc] {cwd_s} 不在输出根 {sd.OUTPUT_ROOT} 内：不造文档，照常启动")
        return 0
    cwd = Path(cwd_s)
    pre = _conflict_paths(cwd)
    if pre is not None:
        sd._tao_md_conflict(pre)
        return EXIT_CONFLICT
    rv = sd.write_tao_md(cwd_s, kind, name)
    if rv:
        print(f"[seat_doc] Tao.md 就绪：{rv}")
        return 0
    # write_tao_md 回空串：冲突（它已把冲突路径打到 stderr）或写失败（OSError，安静）。
    # 冲突局面再报一遍路径确保不吞；确非冲突（目录不可写等）也如实报错、不伪称成功。
    post = _conflict_paths(cwd)
    if post is not None:
        sd._tao_md_conflict(post)
    else:
        print(f"[seat_doc] {cwd_s} 的 Tao.md 未能写入（目录不可写？），席位未启动",
              file=sys.stderr)
    return EXIT_CONFLICT


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
