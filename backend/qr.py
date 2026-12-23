"""tao v0.6 · 零依赖极小 QR 编码器（纯 Python 标准库）.

规格：字节模式（UTF-8）、纠错级 L、版本 1–10 自动选、最佳掩码（4 条罚分规则全量）。
输出：qr_matrix(text) → bool 矩阵（无静区）；qr_svg(text) → image/svg+xml 字符串（4 模块静区）。
结构自测口径见 .工单/footman1.md 第 10 班交差（定位图案/时序线/格式信息 BCH/静区/RS 往返解码）。
"""

from __future__ import annotations

from typing import Callable, List, Tuple

# ---------------------------------------------------------------- GF(2^8)，本原多项式 0x11D
_EXP = [0] * 512
_LOG = [0] * 256


def _init_tables() -> None:
    x = 1
    for i in range(255):
        _EXP[i] = x
        _LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _EXP[i] = _EXP[i - 255]


_init_tables()


def _gmul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_divisor(degree: int) -> List[int]:
    """RS 生成多项式（最高位在前，不含首 1）。"""
    result = [0] * degree
    result[degree - 1] = 1
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gmul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gmul(root, 0x02)
    return result


def _rs_remainder(data: bytes, divisor: List[int]) -> List[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = (b ^ result.pop(0)) & 0xFF
        result.append(0)
        for i in range(len(divisor)):
            result[i] ^= _gmul(divisor[i], factor)
    return result


# ---------------------------------------------------------------- 版本表（纠错级 L）
# (块数, 每块总码字, 每块数据码字)——ISO/IEC 18004 表
_ECC_L_BLOCKS = {
    1: [(1, 26, 19)],
    2: [(1, 44, 34)],
    3: [(1, 70, 55)],
    4: [(1, 100, 80)],
    5: [(1, 134, 108)],
    6: [(2, 86, 68)],
    7: [(2, 98, 78)],
    8: [(2, 121, 97)],
    9: [(2, 146, 116)],
    10: [(2, 86, 68), (2, 87, 69)],
}
# 字节模式容量（v10 为 4+16bit 计数，其余 4+8bit）
_CAP = {1: 17, 2: 32, 3: 53, 4: 78, 5: 106, 6: 134, 7: 154, 8: 192, 9: 230, 10: 271}
_ALIGN = {
    1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30],
    6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50],
}


def _pick_version(n: int) -> int:
    for v in range(1, 11):
        if n <= _CAP[v]:
            return v
    raise ValueError("内容太长（最多 271 字节）")


def _codewords(text: str, version: int) -> bytes:
    data = text.encode("utf-8")
    total_data = sum(n * d for (n, _t, d) in _ECC_L_BLOCKS[version])
    bits: List[int] = []

    def append(val: int, n: int) -> None:
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    append(4, 4)  # 字节模式指示
    append(len(data), 16 if version >= 10 else 8)
    for byte in data:
        append(byte, 8)
    for _ in range(min(4, total_data * 8 - len(bits))):  # 终止符
        bits.append(0)
    while len(bits) % 8:
        bits.append(0)
    out = bytearray()
    for i in range(0, len(bits), 8):
        v = 0
        for j in range(8):
            v = (v << 1) | bits[i + j]
        out.append(v)
    pad = (0xEC, 0x11)
    i = 0
    while len(out) < total_data:
        out.append(pad[i % 2])
        i += 1
    return bytes(out)


def _interleave(version: int, data: bytes) -> bytes:
    blocks = _ECC_L_BLOCKS[version]
    divisors = {d: _rs_divisor(t - d) for (_n, t, d) in blocks}
    data_blocks: List[bytes] = []
    ec_blocks: List[List[int]] = []
    i = 0
    for (n, _t, d) in blocks:
        for _ in range(n):
            db = data[i:i + d]
            i += d
            data_blocks.append(db)
            ec_blocks.append(_rs_remainder(db, divisors[d]))
    out = bytearray()
    for j in range(max(len(b) for b in data_blocks)):
        for b in data_blocks:
            if j < len(b):
                out.append(b[j])
    for j in range(max(len(b) for b in ec_blocks)):
        for b in ec_blocks:
            if j < len(b):
                out.append(b[j])
    return bytes(out)


# ---------------------------------------------------------------- 矩阵绘制
_MASKS: Tuple[Callable[[int, int], bool], ...] = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def _format_bits(mask: int) -> int:
    data = (0x01 << 3) | mask  # 纠错级 L = 0b01
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | (rem & 0xFFF)


def _build_base(version: int, data: bytes) -> Tuple[List[List[bool]], List[List[bool]]]:
    """函数图案＋保留区；返回 (模块矩阵, 是否功能模块)。数据区先留空。"""
    size = version * 4 + 17
    modules = [[False] * size for _ in range(size)]
    isfunc = [[False] * size for _ in range(size)]

    def set_fn(x: int, y: int, dark: bool) -> None:
        modules[y][x] = dark
        isfunc[y][x] = True

    # 定位图案＋分隔带（三个角）
    def draw_finder(cx: int, cy: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                xx, yy = cx + dx, cy + dy
                if 0 <= xx < size and 0 <= yy < size:
                    dist = max(abs(dx), abs(dy))
                    set_fn(xx, yy, dist != 2 and dist <= 3)

    draw_finder(3, 3)
    draw_finder(size - 4, 3)
    draw_finder(3, size - 4)

    # 时序线
    for i in range(8, size - 8):
        if not isfunc[6][i]:
            set_fn(i, 6, i % 2 == 0)
        if not isfunc[i][6]:
            set_fn(6, i, i % 2 == 0)

    # 校正图案（跳过与三个定位图案重叠的角位）
    pos = _ALIGN[version]
    last = len(pos) - 1
    for i in range(len(pos)):
        for j in range(len(pos)):
            if (i, j) in ((0, 0), (0, last), (last, 0)):
                continue
            cx, cy = pos[j], pos[i]
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    dist = max(abs(dx), abs(dy))
                    set_fn(cx + dx, cy + dy, dist != 1)

    # 版本信息（v≥7）
    if version >= 7:
        bits = _version_bits(version)
        for i in range(18):
            bit = ((bits >> i) & 1) == 1
            a = size - 11 + i % 3
            b = i // 3
            set_fn(a, b, bit)
            set_fn(b, a, bit)

    # 格式信息保留区（两份）＋暗模块（值在选掩码后回填）
    for i in range(6):
        set_fn(8, i, False)
    set_fn(8, 7, False)
    set_fn(8, 8, False)
    set_fn(7, 8, False)
    for i in range(9, 15):
        set_fn(14 - i, 8, False)
    for i in range(8):
        set_fn(size - 1 - i, 8, False)
    for i in range(8, 15):
        set_fn(8, size - 15 + i, False)
    set_fn(8, size - 8, True)  # 暗模块恒黑

    # 数据码字 zigzag 放置（注意：right==6 时改写为 5 会影响后续迭代步进，
    # 必须用 while 循环模拟 Java for(r=size-1; r>=1; r-=2) 的语义，range 会漏列）
    idx = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = (size - 1 - vert) if upward else vert
                if not isfunc[y][x]:
                    if idx < len(data) * 8:
                        modules[y][x] = ((data[idx >> 3] >> (7 - (idx & 7))) & 1) == 1
                    idx += 1
        right -= 2
    if idx < len(data) * 8:
        raise RuntimeError("数据位放置不完整（版本容量表异常）")
    # 注：v2–6 有 7 个 remainder 空位（不发数据、保持浅色），v7–10 有 13 个，属规范要求
    return modules, isfunc


def _apply_mask(m: List[List[bool]], isfunc: List[List[bool]], mask: int) -> None:
    fn = _MASKS[mask]
    for y in range(len(m)):
        for x in range(len(m)):
            if not isfunc[y][x] and fn(x, y):
                m[y][x] = not m[y][x]


def _draw_format(m: List[List[bool]], size: int, mask: int) -> None:
    bits = _format_bits(mask)

    def g(i: int) -> bool:
        return ((bits >> i) & 1) == 1

    for i in range(6):
        m[i][8] = g(i)
    m[7][8] = g(6)
    m[8][8] = g(7)
    m[8][7] = g(8)
    for i in range(9, 15):
        m[8][14 - i] = g(i)
    for i in range(8):
        m[8][size - 1 - i] = g(i)
    for i in range(8, 15):
        m[size - 15 + i][8] = g(i)
    m[size - 8][8] = True  # 暗模块恒黑


def _penalty(m: List[List[bool]]) -> int:
    size = len(m)
    pen = 0

    def runs(cells) -> int:
        p = 0
        run = 1
        for a, b in zip(cells, list(cells)[1:]):
            if a == b:
                run += 1
            else:
                if run >= 5:
                    p += run - 2
                run = 1
        if run >= 5:
            p += run - 2
        return p

    for row in m:
        pen += runs(row)
    for col in zip(*m):
        pen += runs(col)
    # 规则 2：2×2 同色块
    for y in range(size - 1):
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                pen += 3
    # 规则 3：类定位图案（1:1:3:1:1＋两侧 4 白）
    pat = "000010111010000"
    pats = (pat, pat[::-1])
    lines: List[str] = []
    for row in m:
        lines.append("".join("1" if c else "0" for c in row))
    for col in zip(*m):
        lines.append("".join("1" if c else "0" for c in col))
    for s in lines:
        for p0 in pats:
            i = s.find(p0)
            while i >= 0:
                pen += 40
                i = s.find(p0, i + 1)
    # 规则 4：黑白比例
    dark = sum(row.count(True) for row in m)
    total = size * size
    k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
    pen += k * 10
    return pen


def qr_matrix(text: str) -> List[List[bool]]:
    if not isinstance(text, str) or not text:
        raise ValueError("text 不能为空")
    n = len(text.encode("utf-8"))
    version = _pick_version(n)
    data = _interleave(version, _codewords(text, version))
    base, isfunc = _build_base(version, data)
    size = len(base)
    best_m = None
    best_pen = None
    best_mask = 0
    for mask in range(8):
        m = [row[:] for row in base]
        _apply_mask(m, isfunc, mask)
        _draw_format(m, size, mask)
        pen = _penalty(m)
        if best_pen is None or pen < best_pen:
            best_pen = pen
            best_m = m
            best_mask = mask
    assert best_m is not None
    return best_m


def qr_svg(text: str) -> str:
    m = qr_matrix(text)
    size = len(m)
    quiet = 4
    dim = size + quiet * 2
    parts = []
    for y in range(size):
        for x in range(size):
            if m[y][x]:
                parts.append(f'<rect x="{x + quiet}" y="{y + quiet}" width="1" height="1"/>')
    body = "".join(parts)
    scale = 6
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim * scale}" height="{dim * scale}" shape-rendering="crispEdges">'
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>{body}</svg>'
    )
