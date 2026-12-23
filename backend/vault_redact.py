#!/usr/bin/env python3
"""tao v0.15.2 · 密钥替换引擎（README 第二十七节 2 小节）.

纯函数、零网络、零落盘：只做「文本 → 文本」与命中清单。文件级动作（读文件、
写回、追加回执注释）由 main.py 的接口层与 git_store 的提交闸调用本模块。

三层规则（顺序即优先级，先命中的区间不再被后面的规则动）：

1. **已登记真值精确替换**（kind=registered，仅解锁态）：
   代码表里长度 ≥ 8 的真值在文本中原样出现 → 换成 `{{vault:<名字>}}`。
   短值（< 8 位）不参与——短值会把正文里碰巧相同的词也换掉。
   多段重叠时取最长的值（先按长度降序挑，命中区间互相排斥）。

2. **高精度特征**（kind=pattern，带 rule 名）：README 列的十类特征
   （私钥块／AGE-SECRET-KEY／sk-／ghp_／xox[bap]-／Bearer／URL password=／
   云密钥 ID 三种）命中 → 换成 `{{vault:auto_<值 sha256 前 8 位>}}`。
   **前缀类一律带左边界**（`sk-`／`ghp_`／`xox[bap]-`／`AGE-SECRET-KEY-` 用
   `(?<![A-Za-z0-9_-])`，云密钥 ID 用 `(?<![A-Za-z0-9])`）——`desk-…`、
   `task-…`、`ask-…` 这类普通词里碰巧含 `sk-` 的不算密钥。

3. **键名提示（保守版）**（kind=keyname）：两种写法——
   ① **独立成词**的键名（app_secret|api_key|access_key|secret_key|private_key|
      app_key|secret|token|password|passwd|pwd，大小写不敏感、两侧都要词边界）
      后接可选的收尾引号（JSON 键形态 `"app_secret":`）、再接 `:` 或 `=`；
   ② **赋值式** `名字=值`（等号两侧允许空白，如 `MY_SECRET = …`；名字以敏感词
      SECRET|TOKEN|PASSWORD|PASSWD|PWD|API_KEY|ACCESS_KEY|SECRET_KEY|PRIVATE_KEY|
      APP_KEY|LICENSE_KEY 结尾即可，不要求下划线分隔，如 `FEISHU_APP_SECRET=…`、
      `appSecret=…`、`XSECRET=…`；不含裸 KEY，普通词 hotkey／sort_key／
      primary_key／monkey 结尾的赋值不是密钥）。
   两种写法的值都可以被成对引号包住（JSON／YAML 形态，如 `"app_secret": "值"`），
   只换引号里面的值、引号保留。两种都要求「值长得像凭据」才换：8～128 位，
   只含 `[A-Za-z0-9_\-+/=.~!@#%^*]`，字母或数字开头，至少含 1 个数字，且
   **右边界完整**（后面不得紧接值字符，也不得紧接 `(`/`[`/`{` 这类代码续接符——
   `secret = secrets.token_hex(16)`、`password = sha256(pw)`、
   `token = base64.b64encode(x)` 是代码不是凭据）。
   代码样例、shell 展开（`$(…)`、`${…}`）、路径（`pwd: /root/share`）、
   中文说明一律不动。

幂等：`{{vault:…}}` 代码本身不再被替换（命中区间与已有代码区间排斥），
同一段文本跑两遍结果不变。命中清单只记 kind／名字／位置／规则，
**不记原文**（审计与回执都不带密钥明文）。

第 22 班补做（2026-12-05，队长验收打回 E1～E5）落地的修正：
- **E1 误改**：前缀类规则加左边界（`desk-…`／`task-…`／`risk-…`／`mask-…`／
  `ask-…` 这类含 `sk-` 的普通词不再被换）。
- **E2 误改**：键名提示的值判据收紧——字符集去掉括号／引号／反引号／
  空白与杂标点，并加右边界检查；带数字的代码样例（`secrets.token_hex(16)`、
  `sha256(pw)`、`base64.b64encode(x)`）不再被改坏。
- **E3 漏改**：`sk-` 规则尾部允许连字符与下划线（`sk-ant-…`／`sk-proj-…`）。
- **E4 漏改**：新增键名写法②「环境变量式赋值」（`FEISHU_APP_SECRET=…`、
  `ANTHROPIC_AUTH_TOKEN=…`、`OPENAI_API_KEY=…`）。
- **E5 边界**：私钥块从 BEGIN 行起到「对应 END 行／下一个空行／文本末尾」
  三者先到者——只有 BEGIN 没有 END 时，正文也整块换到空行为止。

第 23 班补做（2026-12-05，README 6.7 ①三类残余漏改面＋引号形态）落地的放宽：
- **① 键名清单**：冒号写法补 `api_key|access_key|secret_key|private_key|app_key`。
- **② 赋值式放宽**：等号两侧允许空白（`MY_SECRET = …`）；名字以敏感词结尾即可
  （不要求下划线分隔，`appSecret=…`／`XSECRET=…`）；敏感词表先加 `KEY` 后
  收窄（K1 补做）：去掉裸 `KEY`，只认 SECRET|TOKEN|PASSWORD|PASSWD|PWD|
  API_KEY|ACCESS_KEY|SECRET_KEY|PRIVATE_KEY|APP_KEY|LICENSE_KEY——
  `hotkey=…`／`sort_key=…`／`primary_key=…`／`monkey=…` 这类普通赋值不动。
- **③ 引号形态**：键名后允许一个收尾引号（`"app_secret":`）；值允许被成对引号
  包住（`"app_secret": "值"`／`appSecret='值'`），只换引号里面的值、引号保留。
"""

from __future__ import annotations

import bisect
import hashlib
import re

CODE_PREFIX = "{{vault:"
CODE_SUFFIX = "}}"
AUTO_PREFIX = "auto_"

MIN_REGISTERED_LEN = 8      # 已登记真值精确替换的最小长度（README 2 小节）
MIN_KEYNAME_LEN = 8         # 键名提示的值长度下限
MAX_KEYNAME_LEN = 128       # 键名提示的值长度上限

# 已有代码区间的形状：{{vault:<名字>}}（名字只允许小写字母数字下划线）
_CODE_RE = re.compile(r"\{\{vault:[A-Za-z0-9_]+\}\}")

# 键名提示的值字符集（README 2 小节）：只含 [A-Za-z0-9_\-+/=.~!@#%^*]。
# 去掉 `( ) [ ] { } < > " '` 反引号 `\ | ; , ? : & $` 与空白——
# 代码形态（getpass()／sha256(pw)／base64.b64encode(x)）因此整体不匹配。
_VALUE_CHARS = r"[A-Za-z0-9_\-+/=.~!@#%^*]"
_VALUE_CHARS_SET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-+/=.~!@#%^*")
# 值的右边界：紧跟这些字符说明后面接着代码（函数调用／下标），值本身不是凭据
_VALUE_CONTINUATION = frozenset("([{")

# 键名后的收尾引号／值的成对引号（第 23 班 ③）：键名后允许一个收尾引号
# （JSON 键 `"app_secret":`）；值允许被成对引号包住，只换引号里面的值、引号保留
# （引号在 val 组外，替换区间只盖值本身，引号自然留下）。
_TAILQ = r"[\"']?"

# 写法①：独立成词的键名 + 可选收尾引号 + `:`／`=` + 可选成对引号 + 像凭据的值
_KEYNAME_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?P<key>app_secret|api_key|access_key|secret_key|private_key|app_key|"
    r"secret|token|password|passwd|pwd)"
    r"(?![A-Za-z0-9_])"
    r"(?:" + _TAILQ + r")"
    r"[ \t]*[:=][ \t]*"
    r"(?:" + _TAILQ + r")"
    r"(?P<val>" + _VALUE_CHARS + r"{" + str(MIN_KEYNAME_LEN) + r"," +
    str(MAX_KEYNAME_LEN) + r"})",
    re.IGNORECASE,
)

# 写法②（E4 新增、第 23 班放宽）：赋值式 `名字=值`——等号两侧允许空白；
# 名字 = 任意 [A-Za-z0-9_] 前缀 + 敏感结尾词（不要求下划线分隔，
# 如 FEISHU_APP_SECRET／appSecret／XSECRET／MY_API_KEY）；
# 敏感词 = SECRET|TOKEN|PASSWORD|PASSWD|PWD|API_KEY|ACCESS_KEY|SECRET_KEY|
# PRIVATE_KEY|APP_KEY|LICENSE_KEY（大小写不敏感，末段自身可含下划线，如 API_KEY；
# 不含裸 KEY——hotkey／sort_key／primary_key／monkey 这类普通赋值不是密钥）。
_ENV_SENSITIVE = (r"(?:SECRET|TOKEN|PASSWORD|PASSWD|PWD|API_KEY|ACCESS_KEY|"
                  r"SECRET_KEY|PRIVATE_KEY|APP_KEY|LICENSE_KEY)")
_ENV_KEYNAME_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:" + _TAILQ + r")?"
    r"(?P<name>[A-Za-z0-9_]*?" + _ENV_SENSITIVE + r")"
    r"(?:" + _TAILQ + r")?"
    r"[ \t]*=[ \t]*"
    r"(?:" + _TAILQ + r")"
    r"(?P<val>" + _VALUE_CHARS + r"{" + str(MIN_KEYNAME_LEN) + r"," +
    str(MAX_KEYNAME_LEN) + r"})",
    re.IGNORECASE,
)

# 高精度特征：(rule 名, 正则, 命中组号——0 表示整段就是密钥)
#   顺序即优先级：私钥块最先（整块换，不被块内其它特征切碎）
_PATTERN_RULES: list[tuple[str, re.Pattern[str], int]] = [
    ("age_secret_key",
     re.compile(r"(?<![A-Za-z0-9_-])AGE-SECRET-KEY-[A-Z0-9]{20,}"), 0),
    ("github_token",
     re.compile(r"(?<![A-Za-z0-9_-])ghp_[A-Za-z0-9]{30,}"), 0),
    ("slack_token",
     re.compile(r"(?<![A-Za-z0-9_-])xox[bap]-[A-Za-z0-9-]{20,}"), 0),
    ("openai_key",
     re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}"), 0),
    ("bearer_token", re.compile(r"Bearer[ \t]+([A-Za-z0-9._~+/=-]{20,})"), 1),
    ("url_password", re.compile(r"([?&]password=)([^\s&#\"'<>]{4,})"), 2),
    ("aws_key_id", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}"), 0),
    ("aliyun_key_id", re.compile(r"(?<![A-Za-z0-9])LTAI[0-9A-Za-z]{12,}"), 0),
    ("tencent_key_id", re.compile(r"(?<![A-Za-z0-9])AKID[0-9A-Za-z]{13,}"), 0),
]

# 私钥块（E5）：BEGIN 行起到「对应 END 行／下一个空行／文本末尾」三者先到者
_PK_BEGIN_RE = re.compile(r"-----BEGIN ([A-Z ]*)PRIVATE KEY-----")
_PK_END_RE = re.compile(r"-----END ([A-Z ]*)PRIVATE KEY-----")

_KEYNAME_RULE = "keyname_hint"
_ENV_KEYNAME_RULE = "env_assignment"

# 值末尾的句读/收尾符号不算值的一部分（保守：留原处，不一并换成代码）
_TRAIL_PUNCT = ".,;:!?)]}\"'"


def auto_name(value: str) -> str:
    """特征／键名命中的代码名：auto_<值 sha256 前 8 位>."""
    return AUTO_PREFIX + hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def code(name: str) -> str:
    """代码形态：{{vault:<名字>}}."""
    return CODE_PREFIX + name + CODE_SUFFIX


def _overlaps(a_start: int, a_end: int, spans: list[tuple[int, int]]) -> bool:
    for s, e in spans:
        if a_start < e and s < a_end:
            return True
    return False


def _line_index(text: str) -> list[int]:
    return [i for i, ch in enumerate(text) if ch == "\n"]


def _line_of(newlines: list[int], pos: int) -> int:
    return bisect.bisect_right(newlines, pos) + 1


def _looks_like_secret(value: str) -> bool:
    """键名提示的值是否「长得像凭据」（README 2 小节收紧后的判据）：
    8～128 位、只含 `[A-Za-z0-9_\\-+/=.~!@#%^*]`、字母或数字开头、至少含 1 个数字。"""
    if not (MIN_KEYNAME_LEN <= len(value) <= MAX_KEYNAME_LEN):
        return False
    if not _VALUE_CHARS_SET.issuperset(value):
        return False
    if not (value[0].isalpha() or value[0].isdigit()):
        return False
    return re.search(r"[0-9]", value) is not None


def _value_right_ok(text: str, end_raw: int) -> bool:
    """值的右边界（E2 收紧）：值后面不得再紧接值字符（说明比长度上限还长，
    不是完整的一段），也不得紧接 `(`／`[`／`{`（函数调用／下标形态，
    后面接的是代码，不是凭据）。"""
    if end_raw >= len(text):
        return True
    ch = text[end_raw]
    if ch in _VALUE_CHARS_SET or ch in _VALUE_CONTINUATION:
        return False
    return True


def _blank_line_start(text: str, from_idx: int) -> int:
    """从 from_idx 所在行之后开始，找第一个空行（只含空白的行）的起始下标；
    没有空行则返回 -1。"""
    nl = text.find("\n", from_idx)
    if nl < 0:
        return -1
    pos = nl + 1
    while True:
        nl2 = text.find("\n", pos)
        line = text[pos:] if nl2 < 0 else text[pos:nl2]
        if line.strip() == "":
            return pos
        if nl2 < 0:
            return -1
        pos = nl2 + 1


def _private_key_spans(text: str) -> list[tuple[int, int]]:
    """私钥块区间（E5）：BEGIN 行起到「对应 END 行／下一个空行／文本末尾」
    三者先到者。没有 END 的残块也整块换到空行为止。"""
    spans: list[tuple[int, int]] = []
    pos = 0
    while True:
        m = _PK_BEGIN_RE.search(text, pos)
        if m is None:
            break
        start = m.start()
        blank = _blank_line_start(text, m.end())
        limit = len(text) if blank < 0 else blank
        end = None
        for cand in _PK_END_RE.finditer(text, m.end(), limit):
            if cand.group(1) == m.group(1):     # 对应类型的 END 行
                end = cand
                break
        if end is None:                        # 退化：类型不匹配时认任何 END 行
            for cand in _PK_END_RE.finditer(text, m.end(), limit):
                end = cand
                break
        if end is not None:
            stop = end.end()                   # 到 END 行止（行尾换行留在原处）
        elif blank >= 0:
            # 到空行为止：空行本身留在原处（连同上一行末尾的换行一起留下）
            stop = blank - 1 if text[blank - 1:blank] == "\n" else blank
        else:
            stop = len(text)                   # 到文本末尾
        spans.append((start, stop))
        pos = max(stop, m.end())
    return spans


def redact(text: str, values: dict[str, str] | None = None) -> tuple[str, list[dict]]:
    """文本 → (替换后的文本, 命中清单)。

    values 是解锁态下的代码表（名字 → 真值）；未配置或未解锁传 None（此时只跑
    特征与键名规则）。纯函数：不读文件、不发网络、不改任何全局状态。
    """
    if not text:
        return text, []

    spans: list[dict] = []           # 命中的区间与替换文本
    claimed: list[tuple[int, int]] = []   # 已占用的区间（互斥）
    # 已有 {{vault:…}} 代码：任何命中都不得与它们重叠（幂等的根）
    codes = [(m.start(), m.end()) for m in _CODE_RE.finditer(text)]
    claimed.extend(codes)

    # ---- 1. 已登记真值精确替换（最长优先）
    if values:
        items = [(n, v) for n, v in values.items()
                 if isinstance(v, str) and len(v) >= MIN_REGISTERED_LEN]
        items.sort(key=lambda kv: (-len(kv[1]), kv[0]))
        for name, val in items:
            pos = 0
            while True:
                i = text.find(val, pos)
                if i < 0:
                    break
                end = i + len(val)
                pos = i + 1
                if _overlaps(i, end, claimed):
                    continue
                claimed.append((i, end))
                spans.append({"start": i, "end": end, "text": code(name),
                              "kind": "registered", "name": name})

    # ---- 2. 高精度特征
    # 2a. 私钥块：整块换（不被块内其它特征切碎），BEGIN→END／空行／末尾先到者
    for start, end in _private_key_spans(text):
        if _overlaps(start, end, claimed):
            continue
        value = text[start:end]
        claimed.append((start, end))
        spans.append({"start": start, "end": end, "text": code(auto_name(value)),
                      "kind": "pattern", "name": auto_name(value),
                      "rule": "private_key_block"})

    # 2b. 其余特征（顺序即优先级）
    for rule, rx, group in _PATTERN_RULES:
        for m in rx.finditer(text):
            if group:
                s, e = m.span(group)
            else:
                s, e = m.span(0)
            if s < 0 or e <= s:
                continue
            if _overlaps(s, e, claimed):
                continue
            value = text[s:e]
            claimed.append((s, e))
            spans.append({"start": s, "end": e, "text": code(auto_name(value)),
                          "kind": "pattern", "name": auto_name(value), "rule": rule})

    # ---- 3. 键名提示（保守版）
    # 3a. 写法①：独立成词的键名 + `:`／`=`
    for m in _KEYNAME_RE.finditer(text):
        s, e = m.span("val")
        end_raw = e
        # 句末标点不算值的一部分（`password: Abc12345xyz.` 的句点留在原处）
        while e > s and text[e - 1] in _TRAIL_PUNCT:
            e -= 1
        value = text[s:e]
        if not _looks_like_secret(value):
            continue
        if not _value_right_ok(text, end_raw):
            continue
        if _overlaps(s, e, claimed):
            continue
        claimed.append((s, e))
        spans.append({"start": s, "end": e, "text": code(auto_name(value)),
                      "kind": "keyname", "name": auto_name(value), "rule": _KEYNAME_RULE,
                      "note": "未登记，疑似密钥"})

    # 3b. 写法②（E4＋第 23 班放宽）：赋值式 `名字=值`（等号两侧可留空白；
    #     名字以敏感词结尾即可，不要求下划线分隔）
    for m in _ENV_KEYNAME_RE.finditer(text):
        s, e = m.span("val")
        end_raw = e
        while e > s and text[e - 1] in _TRAIL_PUNCT:
            e -= 1
        value = text[s:e]
        if not _looks_like_secret(value):
            continue
        if not _value_right_ok(text, end_raw):
            continue
        if _overlaps(s, e, claimed):
            continue
        claimed.append((s, e))
        spans.append({"start": s, "end": e, "text": code(auto_name(value)),
                      "kind": "keyname", "name": auto_name(value),
                      "rule": _ENV_KEYNAME_RULE,
                      "note": "未登记，疑似密钥（环境变量式赋值）"})

    if not spans:
        return text, []

    spans.sort(key=lambda d: d["start"])
    out: list[str] = []
    newlines = _line_index(text)
    hits: list[dict] = []
    cur = 0
    for sp in spans:
        out.append(text[cur:sp["start"]])
        out.append(sp["text"])
        cur = sp["end"]
        hit = {"kind": sp["kind"], "name": sp["name"], "start": sp["start"],
               "line": _line_of(newlines, sp["start"])}
        if "rule" in sp:
            hit["rule"] = sp["rule"]
        if "note" in sp:
            hit["note"] = sp["note"]
        hits.append(hit)
    out.append(text[cur:])
    return "".join(out), hits
