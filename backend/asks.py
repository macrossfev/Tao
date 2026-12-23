#!/usr/bin/env python3
"""第 44 班（README 四十.15.4）：原生提问的「答」——后端替人按键，闭环，认不出就不按。

只被 main.py 的路由调（路由函数体保持一两行）；要用 main 的东西照 conversations.py
的写法在函数里运行期导入，不在模块顶层导入，免得循环导入。
读屏＝herdr_client.read_pane(source="visible") 过 parser.parse 取纯文本；
发键＝herdr_client.send_keys／send_text。每发一个键记一条审计 ask.key，
结果记 ask.answer（格、会话号、tool_use_id、要答的、成没成、原因）。
不发数字键、不发 esc（15.4 规则 8；KEY_WHITELIST 里数字键只到 3，本班不用）。
"""
from __future__ import annotations

import re
import sys
import threading
import time

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from . import herdr_client as hc
from . import transcript as tr
from .parser import parse as _parse_screen

MOVE_LIMIT = 12            # 每移动一步最多按几下方向键（15.4 规则 5）
STEP_PAUSE_S = 0.4         # 每按一下方向键后等屏幕刷新再读屏
SETTLE_TIMEOUT_S = 15      # 规则 6：等工具结果落进记录的上限
SETTLE_STEP_S = 0.5

_busy_lock = threading.Lock()
_busy: set[str] = set()    # 正在作答的 pane_id（15.4 规则 7：一格一次一个）

_HL_MARK = "❯"
_NUM_ROW_RE = re.compile(r"^(\d+)\.\s+(.*)$")
_FOOTER_MARK = "Enter to select"
_REVIEW_MARK = "Review your answers"
_REVIEW_SUBMIT_LABEL = "Submit answers"


def read_screen_text(pane_id: str, lines: int = 80) -> str:
    """当前屏纯文本（visible；过 parser 取 plain）。测试里替换本函数。"""
    raw = hc.read_pane(pane_id, lines=min(max(lines, 1), 1000), fmt="ansi", source="visible")
    return _parse_screen(raw)[1]


def _send_key(pane_id: str, key: str) -> None:
    """发一个键（up／down／enter／space）。测试里替换本函数。"""
    hc.send_keys(pane_id, key)


def _send_text(pane_id: str, text: str) -> None:
    """打字（自己写一句用）。合班乙（README 四十.15.10 订正 1）：走键入通道
    （hc.send_input，一个键一个键打进去）——提问对话框开着时发字通道的字进不去。
    测试里替换本函数。"""
    hc.send_input(pane_id, text=text)


def _audit(action: str, pane_id: str, detail: dict) -> None:
    from . import main as studio_main  # noqa: PLC0415 —— 运行期导入避免循环
    studio_main.audit(action, pane_id, detail)


# ---------------------------------------------------------------- 读屏认画面

def screen_view(text: str) -> dict:
    """把当前屏纯文本认成结构：
    rows＝选项行（含 Type something／Chat／Submit／Review 页的 Submit answers，按行序）；
    hl＝高亮（行首 ❯）落在第几行选项行（认不出是 None）；
    checked＝多选已勾的选项行号集合；footer＝底行「Enter to select」看得见；
    review＝进了「Review your answers」页。输入回显行（❯ /ask/ …）不算选项行。"""
    rows: list[dict] = []
    hl: int | None = None
    checked: set[int] = set()
    footer = False
    review = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if _FOOTER_MARK in line:
            footer = True
        if _REVIEW_MARK in line:
            review = True
        stripped = line.strip()
        if not stripped:
            continue
        is_hl = stripped.startswith(_HL_MARK)
        body = stripped[len(_HL_MARK):].strip() if is_hl else stripped
        m = _NUM_ROW_RE.match(body)
        label = ""
        idx_new = len(rows)
        if m:
            label = m.group(2).strip()
            if label.startswith("[✔] "):
                label = label[len("[✔] "):].strip()
                checked.add(idx_new)
            elif label.startswith("[ ] "):
                label = label[len("[ ] "):].strip()
            rows.append({"label": label, "submit": False})
        elif body == "Submit":
            rows.append({"label": "Submit", "submit": True})
        else:
            continue   # 其余行（题干、描述、输入回显、框线）不算选项行
        if is_hl:
            hl = idx_new
    return {"rows": rows, "hl": hl, "checked": checked,
            "footer": footer, "review": review}


def _row_matches(row_label: str, target: str) -> bool:
    """行说法命中目标：目标说法以该行说法开头就算命中（行说法非空）。
    窄格／长说法折行后，屏幕上那行常只是说法的前半截（补做 3）。"""
    return bool(row_label) and target.startswith(row_label)


def _row_index(view: dict, label: str) -> int | None:
    """按说法找行：先找完全相等的行（从后往前）——一个说法是另一个的开头时（「米饭」
    「米饭加蛋」），只按前缀比会认到短的那行（续做 1）；完全相等没有才按前缀找
    （折行只显前半截，补做 3），同样从后往前——屏幕上半截模型正文里可能有
    一模一样的编号行，真问题的选项行在屏幕下面（补做 2）。"""
    for i in range(len(view["rows"]) - 1, -1, -1):
        lb = view["rows"][i]["label"]
        if lb and lb == label:
            return i
    for i in range(len(view["rows"]) - 1, -1, -1):
        if _row_matches(view["rows"][i]["label"], label):
            return i
    return None


def _last_screen(text: str, n: int = 20) -> str:
    lines = [ln for ln in text.splitlines()]
    return "\n".join(lines[-n:])


def _err(status: int, detail: str, screen_text: str) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"detail": detail, "screen": _last_screen(screen_text)})


def pending_question(pane_id: str) -> dict | None:
    """这一格会话记录里待答的提问（合班乙·README 四十.15.10 订正 2：清场／发话的闸用）。
    这一格的会话号 → 记录文件 → tr.parse_session 的第三个返回值；取不到回 None。"""
    from . import main as studio_main  # noqa: PLC0415 —— 运行期导入避免循环
    try:
        meta = studio_main.pane_meta(pane_id)
        sid = str(meta.get("agent_session_value") or "")
        if not sid:
            # ASK-1：自研席位没有 herdr 会话号——只认这一任进程留下的待答提问（与快照给 blocked 同一个判据）
            return studio_main._tao_pending_question(pane_id)
        session_path = tr.session_path_by_id(sid)
        if session_path is None:
            return None
        _msgs, _tel, pq = tr.parse_session(session_path)
        return pq
    except Exception:  # noqa: BLE001 —— 取不到就当没有（闸放行），不拦
        return None


# ---------------------------------------------------------------- 作答主流程

def _squeeze(text: str) -> str:
    """自己写的一句：压成一行。"""
    return " ".join(str(text or "").split())


def _expected_answers(questions: list[dict], body_answers: list[dict]) -> dict:
    """校验过的请求答案 → {问题: 按记录口径比对的期望值}。
    口径（15.4）：单选恰好一个 label；多选至少一个、按选项顺序拼一句；自己写的压成一行。
    不合法抛 HTTPException(400)，detail 说哪道题不对。"""
    by_text = {q.get("question") or "": q for q in questions}
    expected: dict[str, str] = {}
    seen: set[str] = set()
    for a in body_answers or []:
        qtext = str((a or {}).get("question") or "")
        q = by_text.get(qtext)
        if q is None:
            raise HTTPException(status_code=400,
                                detail=f"这道题不在待答的提问里：{qtext or '（空）'}")
        if qtext in seen:
            raise HTTPException(status_code=400, detail=f"这道题答了两遍：{qtext}")
        seen.add(qtext)
        labels = [str(x) for x in (a.get("labels") or [])]
        text = _squeeze(a.get("text") or "")
        opts = [o.get("label") or "" for o in q.get("options") or []]
        if q.get("multiSelect"):
            if text:
                raise HTTPException(status_code=400,
                                    detail=f"多选题不接受自己写的一句：{qtext}")
            if not labels:
                raise HTTPException(status_code=400,
                                    detail=f"这道多选题至少要选一项：{qtext}")
            for lb in labels:
                if lb not in opts:
                    raise HTTPException(status_code=400,
                                        detail=f"选项不在题里（{qtext}）：{lb}")
            expected[qtext] = ", ".join(o for o in opts if o in set(labels))
        else:
            if text:
                if len(text) > 500:
                    raise HTTPException(status_code=400,
                                        detail=f"自己写的一句最多 500 字：{qtext}")
                expected[qtext] = text
                continue
            if len(labels) != 1:
                raise HTTPException(status_code=400,
                                    detail=f"单选题要且只要选一项（{qtext}，给了 {len(labels)} 项）")
            if labels[0] not in opts:
                raise HTTPException(status_code=400,
                                    detail=f"选项不在题里（{qtext}）：{labels[0]}")
            expected[qtext] = labels[0]
    missing = [q.get("question") or "" for q in questions
               if (q.get("question") or "") not in seen]
    if missing:
        raise HTTPException(status_code=400,
                            detail="还有题没答：" + "、".join(missing))
    return expected


def _record_state(session_path, tool_use_id: str):
    """读记录：回 (还在等吗, 卡片的 ask)。还在等＝pending_question 还是这个 tool_use_id。"""
    msgs, _tel, pq = tr.parse_session(session_path)
    if pq is not None and pq.get("tool_use_id") == tool_use_id:
        return True, None
    ask = None
    for m in reversed(msgs):
        if m.get("role") == "tool" and (m.get("ask") or {}).get("kind") == "question":
            ask = m.get("ask")
            break
    return False, ask


def _wait_settle(session_path, tool_use_id: str):
    """规则 6：等结果落进记录。回 (落了没, ask)。"""
    deadline = time.monotonic() + SETTLE_TIMEOUT_S
    while True:
        waiting, ask = _record_state(session_path, tool_use_id)
        if not waiting:
            return True, ask
        if time.monotonic() >= deadline:
            return False, None
        time.sleep(SETTLE_STEP_S)


def _answer_one_question(pane_id: str, tool_use_id: str, q: dict, ans: dict,
                         keys: list) -> tuple[bool, str]:
    """规则 5：一道题的闭环按键。回 (按键都成了吗, 最后读到的屏幕)。
    False＝导航认不出高亮（上层 502）。ans＝{"text": …}（自己写）或 {"labels": […]}。"""
    text = ans.get("text") or ""
    labels = list(ans.get("labels") or [])
    multi = bool(q.get("multiSelect"))
    if text:
        # 打字会自己跳到「Type something.」并填进去（探针转移表）；核填进去了再回车
        _send_text(pane_id, text)
        keys.append("text")
        _audit("ask.key", pane_id, {"tool_use_id": tool_use_id, "key": "text"})
        time.sleep(STEP_PAUSE_S)
        screen = read_screen_text(pane_id)
        view = screen_view(screen)
        typed = " ".join(text.split())
        # 合班乙（README 四十.15.10）：只认高亮着的那一行（打字会自己把高亮挪到
        # 「Type something」，真屏幕是 `❯ 4. 键入四个字`）；输入框字数超框宽时屏上
        # 只显后半截——高亮行的说法是那句的前半截或后半截才算命中。字没上屏
        # （高亮还停在选项行）就绝不回车，免得替人交了高亮着的第一项
        hl = view["hl"]
        if hl is None or not (view["rows"][hl]["label"]
                              and (typed.startswith(view["rows"][hl]["label"])
                                   or typed.endswith(view["rows"][hl]["label"]))):
            return False, screen   # 填的字没上屏：认不出，交上层 502
        _press(pane_id, "enter", tool_use_id, keys)
        time.sleep(STEP_PAUSE_S)
        return True, read_screen_text(pane_id)
    screen = read_screen_text(pane_id)
    if multi:
        # 勾选修正成恰好是要答的那几项：目标行没勾才按空格；勾着的非目标行取消（补做 4）
        screen = _set_multi_checks(pane_id, tool_use_id, labels, screen, keys)
        if screen is None:
            return False, screen
        # 勾完把高亮移到 Submit 回车
        if _navigate(pane_id, tool_use_id, "Submit", screen, keys) is None:
            return False, screen
        _press(pane_id, "enter", tool_use_id, keys)
        time.sleep(STEP_PAUSE_S)
        screen = read_screen_text(pane_id)
    else:
        for label in labels:
            if _navigate(pane_id, tool_use_id, label, screen, keys) is None:
                return False, screen
            screen = read_screen_text(pane_id)
            _press(pane_id, "enter", tool_use_id, keys)
            time.sleep(STEP_PAUSE_S)
            screen = read_screen_text(pane_id)
    # 多题最后一页（或多选）答完会进 Review：看到 Submit answers 再回车一次
    view = screen_view(screen)
    if view["review"] and _row_index(view, _REVIEW_SUBMIT_LABEL) is not None:
        _press(pane_id, "enter", tool_use_id, keys)
        time.sleep(STEP_PAUSE_S)
        screen = read_screen_text(pane_id)
    return True, screen


def _navigate_to_index(pane_id: str, tool_use_id: str, target: int, screen: str,
                       keys: list):
    """把高亮移到第 target 行选项行。回最新屏幕；认不出／超上限回 None。"""
    presses = 0
    while True:
        view = screen_view(screen)
        if not view["footer"] or view["hl"] is None:
            return None
        if view["hl"] == target:
            return screen
        if presses >= MOVE_LIMIT:
            return None
        _press(pane_id, "down" if target > view["hl"] else "up", tool_use_id, keys)
        presses += 1
        time.sleep(STEP_PAUSE_S)
        screen = read_screen_text(pane_id)


def _set_multi_checks(pane_id: str, tool_use_id: str, labels: list, screen: str,
                      keys: list):
    """多选勾选修正：优先取消「勾着的非目标行」，再把没勾的目标行勾上；勾选恰好是
    要答的那几项为止（补做 4）。回最新屏幕；导航认不出回 None（上层 502）。"""
    for _round in range(len(labels) + MOVE_LIMIT + 1):
        view = screen_view(screen)
        if not view["footer"]:
            return None
        fix_idx = None
        for i in sorted(view["checked"], reverse=True):
            lb = view["rows"][i]["label"]
            if not any(_row_matches(lb, t) for t in labels):
                fix_idx = i     # 勾着的非目标行：走过去按空格取消
                break
        if fix_idx is None:
            for t in labels:
                idx = _row_index(view, t)
                if idx is not None and idx not in view["checked"]:
                    fix_idx = idx   # 目标行还没勾：勾上
                    break
        if fix_idx is None:
            return screen   # 勾选已经恰好是要答的那几项
        if _navigate_to_index(pane_id, tool_use_id, fix_idx, screen, keys) is None:
            return None
        _press(pane_id, "space", tool_use_id, keys)
        time.sleep(STEP_PAUSE_S)
        screen = read_screen_text(pane_id)
    return None   # 修正不完：认不出，交上层 502


def _navigate(pane_id: str, tool_use_id: str, label: str, screen: str, keys: list):
    """把高亮移到说法为 label 的那一行。回最新屏幕；认不出／超上限回 None（上层 502）。"""
    presses = 0
    while True:
        view = screen_view(screen)
        if not view["footer"]:
            return None
        target = _row_index(view, label)
        hl = view["hl"]
        if target is None or hl is None:
            return None
        if target == hl:
            return screen
        if presses >= MOVE_LIMIT:
            return None
        _press(pane_id, "down" if target > hl else "up", tool_use_id, keys)
        presses += 1
        time.sleep(STEP_PAUSE_S)
        screen = read_screen_text(pane_id)


def _press(pane_id: str, key: str, tool_use_id: str, keys: list) -> None:
    _send_key(pane_id, key)
    keys.append(key)
    _audit("ask.key", pane_id, {"tool_use_id": tool_use_id, "key": key})


def answer_sync(pane_id: str, body: dict):
    """POST /api/panes/{pane_id}/ask-answer 的实现（15.4 规则按顺序；哪步不成立就停，
    一个键都不发）。回 200 的 dict 或带 screen 的 JSONResponse（502／504）。"""
    from . import main as studio_main  # noqa: PLC0415
    with _busy_lock:
        if pane_id in _busy:
            raise HTTPException(status_code=409, detail="正在作答，请稍等")
        _busy.add(pane_id)
    try:
        return _answer_guarded(pane_id, body, studio_main)
    finally:
        with _busy_lock:
            _busy.discard(pane_id)


def _answer_guarded(pane_id: str, body: dict, studio_main) -> dict | JSONResponse:
    meta = studio_main.pane_meta(pane_id)
    sid = str(meta.get("agent_session_value") or "")
    tool_use_id = str(body.get("tool_use_id") or "")
    session_path = tr.session_path_by_id(sid) if sid else None
    # ASK-1：自研席位没有 herdr 会话号——走自研会话锚找当前会话文件；只认这一任进程留下的待答提问
    self_engine = False
    if not sid and studio_main._tao_pending_question(pane_id) is not None:
        session_path = studio_main._tao_session_path(pane_id)
        self_engine = session_path is not None

    def _deny(detail: str, ok: bool = False) -> None:
        _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                       "answers": {}, "ok": ok, "reason": detail})
        raise HTTPException(status_code=409, detail=detail)

    # 规则 1：记录里待答的提问还在、tool_use_id 对得上
    if session_path is None:
        _deny("这题已经不在等回答了")
    waiting, _ask = _record_state(session_path, tool_use_id)
    if not waiting:
        _deny("这题已经不在等回答了")
    questions = _pending_questions(session_path, tool_use_id)
    if questions is None:
        _deny("这题已经不在等回答了")
    # 规则 2：每道题都有答案、都合法
    try:
        expected = _expected_answers(questions, body.get("answers") or [])
    except HTTPException as e:
        _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                       "answers": {}, "ok": False, "reason": e.detail})
        raise
    # 规则 3：这一格正在等回答
    if (meta.get("agent_status") or "") != "blocked":
        _deny("这一格现在不是在等回答")
    if self_engine:
        # ASK-1：自研席位没有选择器画面——答案就是打进终端的一行字（引擎 ask_user 的口径）：
        # 单选＝该项在选项里的序号；多选＝按选项顺序的序号用逗号连；自己写的＝那句（压成一行）。
        # 不读屏认高亮、不发方向键；发之前认一眼画面上有提问卡（与规矩 4 同一条闸），认不出就不打字。
        screen = read_screen_text(pane_id)
        if "[提问卡]" not in screen:
            _deny("没认出提问的画面，没有打字")
        line = _tao_answer_line(questions, body.get("answers") or [])
        if line is None:
            _deny("这道题答不出来（题目或选项对不上）")
        try:
            _send_answer_line(pane_id, line)
        except Exception as e:  # noqa: BLE001 —— 打字通道坏了：停，报人话
            _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                           "answers": expected, "ok": False,
                                           "reason": f"{type(e).__name__}", "keys": 0})
            raise HTTPException(status_code=502,
                                detail=f"打字通道失败（{type(e).__name__}），没有继续") from None
        _audit("ask.key", pane_id, {"session_id": sid, "tool_use_id": tool_use_id, "typed": line})
        keys = []
    else:
        # 规则 4：认画面（底行 Enter to select）
        screen = read_screen_text(pane_id)
        if not screen_view(screen)["footer"]:
            _deny("没认出提问的画面，没有按键")
        # 规则 5：逐题闭环按键——按记录里的题序走（翻页序），不按请求体顺序（续做 2：
        # 答案顺序调换时，按请求体序第一页上找不到那题的选项）
        keys: list = []
        by_text = {q.get("question") or "": q for q in questions}
        req_by_text = {str((a or {}).get("question") or ""): a for a in body.get("answers") or []}
        try:
            for q in questions:
                qtext = str(q.get("question") or "")
                a = req_by_text[qtext]
                ans = {"text": _squeeze(a.get("text") or "")} if _squeeze(a.get("text") or "") \
                    else {"labels": [str(x) for x in (a.get("labels") or [])]}
                moved, screen = _answer_one_question(pane_id, tool_use_id, q, ans, keys)
                if not moved:
                    _audit("ask.answer", pane_id,
                           {"session_id": sid, "tool_use_id": tool_use_id,
                            "answers": expected, "ok": False,
                            "reason": "认不出高亮在哪", "keys": len(keys)})
                    return _err(502, "认不出高亮在哪", screen)
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 —— 读屏／发键通道坏了：停，报人话
            import traceback
            print(f"[asks] 按键通道异常 pane={pane_id} keys={len(keys)}",
                  traceback.format_exc(), file=sys.stderr, flush=True)
            _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                           "answers": expected, "ok": False,
                                           "reason": f"{type(e).__name__}", "keys": len(keys)})
            raise HTTPException(status_code=502,
                                detail=f"按键通道失败（{type(e).__name__}），没有继续") from None
    # 规则 6：以记录为准
    landed, ask = _wait_settle(session_path, tool_use_id)
    if not landed:
        _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                       "answers": expected, "ok": False,
                                       "reason": "没等到记录更新", "keys": len(keys)})
        return _err(504, "按了键，没等到对话记录更新", screen)
    got = (ask or {}).get("answers") or {}
    if (ask or {}).get("declined"):
        _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                       "answers": expected, "ok": False,
                                       "reason": "被记成拒答", "keys": len(keys)})
        return _err(502, "按了键，但没答成", screen)
    if got != expected:
        _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                       "answers": expected, "ok": False,
                                       "reason": "记录里的答案与要答的不一致", "keys": len(keys)})
        return _err(502, "按了键，但没答成", screen)
    _audit("ask.answer", pane_id, {"session_id": sid, "tool_use_id": tool_use_id,
                                   "answers": got, "ok": True, "reason": "", "keys": len(keys)})
    return {"ok": True, "answers": got}


def _pending_questions(session_path, tool_use_id: str) -> list[dict] | None:
    """待答提问的题目结构；tool_use_id 对不上回 None。"""
    _msgs, _tel, pq = tr.parse_session(session_path)
    if pq is None or pq.get("tool_use_id") != tool_use_id:
        return None
    return pq.get("questions") or []


# ---------------------------------------------------------------- 自研席位（ASK-1）：答案就是一行字

def _tao_answer_line(questions: list[dict], body_answers: list[dict]) -> str | None:
    """把请求里的答案写成自研席位（tao 引擎 ask_user）认得的一行字：
    自己写的一句 → 那句（压成一行）；单选 → 所选项在选项里的序号；多选 → 按选项顺序的序号用逗号连。
    引擎只做一道题（questions[0]）；题或选项对不上回 None。答案合法性已由 _expected_answers 校验过。"""
    if len(questions) != 1:
        return None
    q = questions[0]
    want = str(q.get("question") or "")
    a = next((x for x in body_answers if str((x or {}).get("question") or "") == want), None)
    if a is None:
        return None
    text = _squeeze((a or {}).get("text") or "")
    if text:
        return text
    labels = [str(x) for x in ((a or {}).get("labels") or [])]
    nums = [i + 1 for i, o in enumerate(q.get("options") or []) if str((o or {}).get("label") or "") in labels]
    if not nums or len(nums) != len(set(labels)):
        return None
    return ",".join(str(n) for n in nums)


def _send_answer_line(pane_id: str, text: str) -> None:
    """把一行答案打进这一格再回车（与页面发话、清场同一个通道）。测试里替换本函数。"""
    hc.send_text(pane_id, text)
    hc.send_keys(pane_id, "enter")
