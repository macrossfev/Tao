#!/usr/bin/env python3
"""从 DESIGN.md 生成 tokens.json / tokens.css / styleguide.html。

用法：python3 -I build.py <DESIGN.md 路径> <图标目录> <输出目录>
DESIGN.md 是唯一真源：frontmatter 是深色（默认）值，「### Light」表是浅色值。
"""
import json
import math
import re
import sys
from pathlib import Path

# ---------- 极简 YAML（只认本文件用到的结构：两级键 + 行内 { k: v, ... }） ----------


def parse_scalar(text):
    text = text.strip()
    if text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    if text.startswith('{') and text.endswith('}'):
        out = {}
        for part in split_flow(text[1:-1]):
            if not part.strip():
                continue
            key, _, val = part.partition(':')
            out[key.strip().strip('"')] = parse_scalar(val)
        return out
    return text


def split_flow(text):
    parts, depth, quoted, cur = [], 0, False, []
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if not quoted:
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
            elif ch == ',' and depth == 0:
                parts.append(''.join(cur))
                cur = []
                continue
        cur.append(ch)
    parts.append(''.join(cur))
    return parts


def parse_frontmatter(md):
    body = md.split('---', 2)[1]
    data, section = {}, None
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if not line.startswith(' '):
            key, _, val = line.partition(':')
            key = key.strip()
            if val.strip():
                data[key] = parse_scalar(val)
                section = None
            else:
                section = {}
                data[key] = section
        else:
            key, _, val = line.strip().partition(':')
            section[key.strip()] = parse_scalar(val)
    return data


def parse_light_table(md):
    rows = {}
    for line in md.splitlines():
        m = re.match(r'^\|\s*([a-z-]+)\s*\|\s*(oklch\([^)]+\))\s*\|\s*(oklch\([^)]+\))\s*\|$', line)
        if m:
            rows[m.group(1)] = m.group(3)
    return rows


# ---------- OKLCH → sRGB ----------


def oklch_to_hex(value):
    m = re.match(r'oklch\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\)', value)
    L, C, H = float(m.group(1)), float(m.group(2)), float(m.group(3))
    h = math.radians(H)
    a, b = C * math.cos(h), C * math.sin(h)
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l, mm, s = l_ ** 3, m_ ** 3, s_ ** 3
    rgb = (
        4.0767416621 * l - 3.3077115913 * mm + 0.2309699292 * s,
        -1.2684380046 * l + 2.6097574011 * mm - 0.3413193965 * s,
        -0.0041960863 * l - 0.7034186147 * mm + 1.7076147010 * s,
    )

    def enc(x):
        x = max(0.0, min(1.0, x))
        return 12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055

    return '#%02x%02x%02x' % tuple(round(enc(v) * 255) for v in rgb)


def rel_lum(hexv):
    h = hexv.lstrip('#')
    chans = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in chans]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = rel_lum(a), rel_lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# ---------- 固定部分：字体栈、层级、动效、终端色 ----------

FONT_SANS = '"PingFang SC", "HarmonyOS Sans SC", "Noto Sans SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif'
FONT_MONO = 'ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, "Noto Sans Mono CJK SC", monospace'

Z = {'base': 0, 'sticky': 10, 'dropdown': 20, 'sheet': 30, 'dialog': 40, 'toast': 50}
MOTION = {
    'instant': '0ms', 'fast': '120ms', 'base': '180ms', 'slow': '250ms', 'sheet': '400ms',
    'ease-out': 'cubic-bezier(0.23, 1, 0.32, 1)',
    'ease-move': 'cubic-bezier(0.77, 0, 0.175, 1)',
    'ease-sheet': 'cubic-bezier(0.32, 0.72, 0, 1)',
}
ANSI_DARK = {
    'black': '#7c8190', 'red': '#f7768e', 'green': '#9ece6a', 'yellow': '#e0af68',
    'blue': '#7aa2f7', 'magenta': '#bb9af7', 'cyan': '#7dcfff', 'white': '#c0caf5',
    'bright-black': '#9aa0ad', 'bright-red': '#ff8ea2', 'bright-green': '#b9f27c', 'bright-yellow': '#ffd77e',
    'bright-blue': '#9ab8ff', 'bright-magenta': '#cfb1fe', 'bright-cyan': '#a3dcff', 'bright-white': '#e6ecff',
}
ANSI_LIGHT = {
    'black': '#2f333b', 'red': '#b3261e', 'green': '#1f7a3f', 'yellow': '#8a5a00',
    'blue': '#1d5ab0', 'magenta': '#6b3fa0', 'cyan': '#0f6f8f', 'white': '#5f646e',
    'bright-black': '#3a3f48', 'bright-red': '#a81f1a', 'bright-green': '#1c6f39', 'bright-yellow': '#7d4d00',
    'bright-blue': '#1a4f9c', 'bright-magenta': '#5e3590', 'bright-cyan': '#0c607c', 'bright-white': '#2f333b',
}
ROLE_DESC = {
    'bg': '画布：对话区、舞台底', 'bg-sunken': '下沉一级：顶栏、左栏、输入框、终端',
    'bg-raised': '抬一级：面板、席位气泡、抽屉', 'bg-overlay': '再抬一级：菜单、命令面板、用户气泡',
    'fg': '正文', 'fg-muted': '次要文字', 'fg-subtle': '第三级：时间戳、占位、禁用',
    'border': '结构发丝线', 'border-strong': '控件边界',
    'accent': '信号蓝：选中、主操作、焦点、进行中', 'accent-soft': '选中底色', 'on-accent': '强调色上的字',
    'status-ok': '已完结', 'status-warn': '需要你', 'status-err': '卡住／出错',
    'status-ok-soft': '提示条底（完成）', 'status-warn-soft': '提示条底（需要你）', 'status-err-soft': '提示条底（出错）',
}


def main():
    design_path, icon_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    md = design_path.read_text(encoding='utf-8')
    fm = parse_frontmatter(md)
    light_src = parse_light_table(md)

    colors = {k: v for k, v in fm['colors'].items() if isinstance(v, str) and v.startswith('oklch')}
    missing = [k for k in colors if k not in light_src]
    if missing:
        raise SystemExit(f'浅色表缺少：{missing}')
    dark = {k: oklch_to_hex(v) for k, v in colors.items()}
    light = {k: oklch_to_hex(light_src[k]) for k in colors}
    dark_src = {k: colors[k] for k in colors}
    light_src = {k: light_src[k] for k in colors}
    for key, val in fm['colors'].items():          # 别名：{colors.accent} 之类
        ref = re.match(r'^\{colors\.([a-z-]+)\}$', val) if isinstance(val, str) else None
        if ref:
            dark[key], light[key] = dark[ref.group(1)], light[ref.group(1)]
            dark_src[key], light_src[key] = dark_src[ref.group(1)], light_src[ref.group(1)]
            ROLE_DESC.setdefault(key, f'别名 → {ref.group(1)}')

    # 对比度闸：三级文字在四个表面上 ≥ 4.5；控件边界 ≥ 3；状态色当文字 ≥ 4.5
    surfaces = ['bg', 'bg-sunken', 'bg-raised', 'bg-overlay']
    report = []
    for scheme, pal in (('dark', dark), ('light', light)):
        for text in ['fg', 'fg-muted', 'fg-subtle', 'accent', 'status-ok', 'status-warn', 'status-err']:
            for surf in surfaces:
                ratio = contrast(pal[text], pal[surf])
                if ratio < 4.5:
                    raise SystemExit(f'{scheme} {text} on {surf} = {ratio:.2f} < 4.5')
                if text in ('fg', 'fg-muted', 'fg-subtle') and surf == 'bg':
                    report.append(f'{scheme} {text}/bg {ratio:.2f}')
        for text, soft in (('status-ok', 'status-ok-soft'), ('status-warn', 'status-warn-soft'), ('status-err', 'status-err-soft')):
            ratio = contrast(pal[text], pal[soft])
            if ratio < 4.5:
                raise SystemExit(f'{scheme} {text} on {soft} = {ratio:.2f} < 4.5')
        ratio = contrast(pal['border-strong'], pal['bg'])
        if ratio < 3:
            raise SystemExit(f'{scheme} border-strong/bg = {ratio:.2f} < 3')
        report.append(f'{scheme} border-strong/bg {ratio:.2f}')
        # 叠在染色表面上的文字：选中行（accent-soft）与提示条（status-*-soft）
        for text, surf in [('fg', 'accent-soft'), ('fg-muted', 'accent-soft'), ('accent', 'accent-soft'),
                           ('fg', 'status-ok-soft'), ('fg', 'status-warn-soft'), ('fg', 'status-err-soft')]:
            ratio = contrast(pal[text], pal[surf])
            if ratio < 4.5:
                raise SystemExit(f'{scheme} {text} on {surf} = {ratio:.2f} < 4.5')
        on = contrast(pal['on-accent'], pal['accent'])
        if on < 4.5:
            raise SystemExit(f'{scheme} on-accent/accent = {on:.2f} < 4.5')
        for name, value in (ANSI_DARK if scheme == 'dark' else ANSI_LIGHT).items():
            ratio = contrast(value, pal['bg-sunken'])
            if ratio < 4.5:
                raise SystemExit(f'{scheme} ansi {name} = {ratio:.2f} < 4.5')

    typo = {}
    for role, spec in fm['typography'].items():
        typo[role] = {
            'fontFamily': FONT_SANS if spec['fontFamily'] != 'ui-monospace' else FONT_MONO,
            'fontSize': spec['fontSize'], 'fontWeight': int(spec['fontWeight']),
            'lineHeight': float(spec['lineHeight']) if re.match(r'^[\d.]+$', str(spec['lineHeight'])) else spec['lineHeight'],
        }
        if 'letterSpacing' in spec:
            typo[role]['letterSpacing'] = spec['letterSpacing']
        if 'fontFeature' in spec:
            typo[role]['fontFeature'] = spec['fontFeature']
    rounded = fm['rounded']
    spacing = fm['spacing']

    # ---------- tokens.json（Design Tokens 社区格式） ----------
    def color_group(pal, src):
        return {k: {'$type': 'color', '$value': pal[k], '$description': ROLE_DESC.get(k, ''),
                    '$extensions': {'oklch': src[k]}} for k in pal}

    tokens = {
        '$description': f"{fm['name']} 风格方案「仪表台」的令牌；由 DESIGN.md 生成，深色为默认。",
        'color': {'dark': color_group(dark, dark_src), 'light': color_group(light, light_src)},
        'typography': {r: {'$type': 'typography', '$value': v} for r, v in typo.items()},
        'radius': {k: {'$type': 'dimension', '$value': v} for k, v in rounded.items()},
        'spacing': {k: {'$type': 'dimension', '$value': v} for k, v in spacing.items()},
        'zIndex': {k: {'$type': 'number', '$value': v} for k, v in Z.items()},
        'motion': {k: {'$type': 'duration' if k in ('instant', 'fast', 'base', 'slow', 'sheet') else 'cubicBezier', '$value': v}
                   for k, v in MOTION.items()},
        'ansi': {'dark': {k: {'$type': 'color', '$value': v} for k, v in ANSI_DARK.items()},
                 'light': {k: {'$type': 'color', '$value': v} for k, v in ANSI_LIGHT.items()}},
    }
    (out_dir / 'tokens.json').write_text(json.dumps(tokens, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    # ---------- tokens.css ----------
    def block(pal, ansi):
        lines = [f'  --color-{k}: {v};' for k, v in pal.items()]
        lines += [f'  --ansi-{k}: {v};' for k, v in ansi.items()]
        return '\n'.join(lines)

    common = [f'  --font-sans: {FONT_SANS};', f'  --font-mono: {FONT_MONO};']
    for role, v in typo.items():
        size = round(float(v['fontSize'].replace('px', '')) / 16, 4)
        common.append(f"  --type-{role}: {v['fontWeight']} {size}rem/{v['lineHeight']} var(--font-{'mono' if role == 'mono' else 'sans'});")
    common += [f'  --rounded-{k}: {v};' for k, v in rounded.items()]
    common += [f'  --spacing-{k}: {v};' for k, v in spacing.items()]
    common += [f'  --z-{k}: {v};' for k, v in Z.items()]
    common += [f'  --motion-{k}: {v};' for k, v in MOTION.items()]
    common_text = '\n'.join(common)
    css = (
        f"/* {fm['name']} · 风格方案「仪表台」令牌。由 DESIGN.md 生成，勿手改。 */\n"
        ':root {\n  color-scheme: dark;\n' + block(dark, ANSI_DARK) + '\n' + common_text + '\n}\n\n'
        '@media (prefers-color-scheme: light) {\n  :root:not([data-theme]) {\n    color-scheme: light;\n'
        + '\n'.join('  ' + ln for ln in block(light, ANSI_LIGHT).splitlines()) + '\n  }\n}\n\n'
        ':root[data-theme="light"] {\n  color-scheme: light;\n' + block(light, ANSI_LIGHT) + '\n}\n'
    )
    (out_dir / 'tokens.css').write_text(css, encoding='utf-8')

    # ---------- 图标：下载件按不可信数据处理，只保留白名单标签与几何属性 ----------
    icons = {}
    allowed = {'path': ('d',), 'circle': ('cx', 'cy', 'r'), 'rect': ('x', 'y', 'width', 'height', 'rx'),
               'line': ('x1', 'y1', 'x2', 'y2')}
    num_re = re.compile(r'^-?[\d.]+(?:e-?\d+)?$')
    path_re = re.compile(r'^[0-9A-Za-z.,\s\-]+$')
    for svg in sorted(icon_dir.glob('*.svg')):
        text = svg.read_text(encoding='utf-8')
        inner = re.search(r'<svg[^>]*>(.*)</svg>', text, re.S)
        if not inner:
            raise SystemExit(f'{svg.name}: 不是 SVG')
        body = inner.group(1)
        rest = re.sub(r'<(circle|line|path|rect)\b[^>]*?/?>', '', body)
        if rest.strip():
            raise SystemExit(f'{svg.name}: 有白名单之外的内容')
        kept = []
        for m in re.finditer(r'<(circle|line|path|rect)\b([^>]*?)/?>', body):
            tag = m.group(1)
            attrs = dict(re.findall(r'([a-zA-Z-]+)="([^"]*)"', m.group(2)))
            parts = []
            for key in allowed[tag]:
                if key not in attrs:
                    continue
                val = attrs[key]
                if not (path_re if key == 'd' else num_re).match(val):
                    raise SystemExit(f'{svg.name}: 属性 {key} 的值不合规')
                parts.append(f'{key}="{val}"')
            kept.append(f'<{tag} ' + ' '.join(parts) + '/>')
        if kept:
            icons[svg.stem] = ''.join(kept)

    # ---------- styleguide.html ----------
    template_path = out_dir / 'styleguide.template.html'
    if template_path.exists():
        html = template_path.read_text(encoding='utf-8')
        html = html.replace('/*__TOKENS_CSS__*/', css)
        html = html.replace('__TOKENS_JSON__', json.dumps(tokens, ensure_ascii=False).replace('</', '<\\/'))
        html = html.replace('__ICONS_JSON__', json.dumps(icons, ensure_ascii=False).replace('</', '<\\/'))
        html = html.replace('__COLOR_ROWS__', json.dumps(
            [{'name': k, 'dark': dark[k], 'light': light[k], 'desc': ROLE_DESC.get(k, ''),
              'onBgDark': round(contrast(dark[k], dark['bg']), 2), 'onBgLight': round(contrast(light[k], light['bg']), 2)}
             for k in colors], ensure_ascii=False).replace('</', '<\\/'))
        (out_dir / 'styleguide.html').write_text(html, encoding='utf-8')

    print('tokens:', len(colors), 'colors ·', len(typo), 'type roles ·', len(rounded), 'radii ·', len(spacing), 'spacing ·', len(icons), 'icons')
    print('contrast:', ' | '.join(report))


if __name__ == '__main__':
    main()
