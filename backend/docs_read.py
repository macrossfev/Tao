#!/usr/bin/env python3
"""v0.25.0 第 45 班线 Q（README 四十.16.5）：读工作文件命令 studio-read 的本体。

标准输出第一行是类型行，后面是内容；成功退出码 0，读不了退出码 2、标准错误
一句原因。全部输出最多 60,000 字，超了截断并在末尾加一行提示。bin/studio-read
只是几行的壳（把 /app 加进 sys.path 后调 main()）。

类型行与内容（16.5 的表逐行）：
  图片  [图片 PNG，512×512 像素]   一句「请用 Read 工具打开它看图」
  PDF   [PDF，共 N 页]             pdftotext -layout 的结果
  Word  [Word 文档]                段落与表格按原顺序；单元格用 ｜ 隔开
  Excel [Excel 表格]（每表前 [表：…]）  每表 200 行、60 列，单元格用制表符
  PPT   [PPT]（每页前 [第 N 页]）  每页上的文字（文本框、表格）
  文本  [文本文件]                 原文（UTF-8，不行按 GB18030）
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

MAX_OUT = 60000
EXCEL_MAX_ROWS = 200
EXCEL_MAX_COLS = 60
TRUNC_NOTICE = "（内容太长，只显示前 60000 个字）"
IMAGE_SENTENCE = "这是图片，没有文字可读；请用 Read 工具打开它看图。"

from .uploads import kind_of, suffix_of  # noqa: E402  类型表与 uploads 同一张


class ReadError(Exception):
    """读不了（退出码 2，标准错误一句原因）。"""


# ---------------------------------------------------------------- 各类型

def _read_image(path: Path) -> tuple[str, str]:
    from PIL import Image  # noqa: PLC0415
    try:
        with Image.open(path) as img:
            fmt = img.format or "?"
            w, h = img.size
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"这个图片打不开（{type(e).__name__}）。") from e
    return f"[图片 {fmt}，{w}×{h} 像素]", IMAGE_SENTENCE


def _read_pdf(path: Path) -> tuple[str, str]:
    try:
        info = subprocess.run(["pdfinfo", str(path)], capture_output=True,
                              text=True, timeout=30)
    except OSError as e:
        raise ReadError(f"pdfinfo 跑不了（{type(e).__name__}）。") from e
    m = re.search(r"^Pages:\s+(\d+)", info.stdout, re.MULTILINE)
    if info.returncode != 0 or m is None:
        raise ReadError("这个 PDF 打不开（pdfinfo 读不出页数）。")
    try:
        out = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                             capture_output=True, text=True, timeout=60)
    except OSError as e:
        raise ReadError(f"pdftotext 跑不了（{type(e).__name__}）。") from e
    if out.returncode != 0:
        raise ReadError("这个 PDF 打不开（pdftotext 读不出文字）。")
    return f"[PDF，共 {m.group(1)} 页]", out.stdout


def _read_word(path: Path) -> tuple[str, str]:
    from docx import Document  # noqa: PLC0415
    from docx.table import Table  # noqa: PLC0415
    from docx.text.paragraph import Paragraph  # noqa: PLC0415
    try:
        doc = Document(str(path))
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"这个 Word 文档打不开（{type(e).__name__}）。") from e
    lines: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            lines.append(Paragraph(child, doc).text)
        elif tag == "tbl":
            table = Table(child, doc)
            for row in table.rows:
                cells = [c.text.replace("\n", " ") for c in row.cells]
                lines.append(" ｜ ".join(cells))
    return "[Word 文档]", "\n".join(lines)


def _read_excel(path: Path) -> tuple[str, str]:
    from openpyxl import load_workbook  # noqa: PLC0415
    try:
        wb = load_workbook(str(path), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"这个 Excel 表格打不开（{type(e).__name__}）。") from e
    lines: list[str] = []
    try:
        for ws in wb.worksheets:
            lines.append(f"[表：{ws.title}]")
            # 从头数 200 行、60 列是上限不是补零：缺的行、缺的列不补
            max_row = min(EXCEL_MAX_ROWS, ws.max_row or 1)
            max_col = min(EXCEL_MAX_COLS, ws.max_column or 1)
            for row in ws.iter_rows(min_row=1, max_row=max_row,
                                    max_col=max_col, values_only=True):
                cells = ["" if v is None else str(v).replace("\n", " ")
                         for v in row]
                lines.append("\t".join(cells))
    finally:
        wb.close()
    return "[Excel 表格]", "\n".join(lines)


def _read_ppt(path: Path) -> tuple[str, str]:
    from pptx import Presentation  # noqa: PLC0415
    try:
        prs = Presentation(str(path))
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"这个 PPT 打不开（{type(e).__name__}）。") from e
    lines: list[str] = []
    for i, slide in enumerate(prs.slides, 1):
        lines.append(f"[第 {i} 页]")
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text:
                lines.append(shape.text_frame.text)
            if shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.replace("\n", " ") for c in row.cells]
                    lines.append("\t".join(cells))
    return "[PPT]", "\n".join(lines)


def _read_text(path: Path) -> tuple[str, str]:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ReadError(f"这个文件读不了（{type(e).__name__}）。") from e
    for enc in ("utf-8", "gb18030"):
        try:
            return "[文本文件]", data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ReadError("这个文本文件解不开（不是 UTF-8 也不是 GB18030）。")


_READERS = {"image": _read_image, "pdf": _read_pdf, "word": _read_word,
            "excel": _read_excel, "ppt": _read_ppt, "text": _read_text}


# ---------------------------------------------------------------- 出口

def read_stdout(path_str: str) -> str:
    """整个标准输出：类型行＋内容，最多 60,000 字（超了截断＋提示行）。"""
    p = Path(path_str)
    if not p.is_file():
        raise ReadError(f"文件不存在：{path_str}")
    kind = kind_of(p.name)
    if kind is None:
        raise ReadError(
            f"读不了 .{suffix_of(p.name) or '（无后缀）'}：这里只读文本、图片、"
            "PDF、Word、Excel、PPT。")
    kind_line, content = _READERS[kind](p)
    body = kind_line + "\n" + content
    if len(body) > MAX_OUT:
        keep = max(0, MAX_OUT - len(kind_line) - 1)
        body = kind_line + "\n" + content[:keep] + "\n" + TRUNC_NOTICE
    if not body.endswith("\n"):
        body += "\n"
    return body


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("用法：studio-read \"<文件路径>\"", file=sys.stderr)
        return 2
    try:
        sys.stdout.write(read_stdout(args[0]))
    except ReadError as e:
        print(str(e), file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 — 补做 6：其余异常也收成一句，不冒 Traceback
        print(f"读不了：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
