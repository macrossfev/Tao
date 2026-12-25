#!/usr/bin/env python3
"""test_controls_expr_js.py - round-3 isolation test for the REAL snapshot
expression (tao-control-1224 #3). Runs the actual build_read_expression()
output in node against fixture DOM shims - no browser, no real page touched -
then feeds the snapshots through the Python confirm judgment (linkage).

Node is required (present on this host: v24). Skipped cleanly if absent.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

TAO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(TAO_ROOT) not in sys.path:
    sys.path.insert(0, str(TAO_ROOT))

from backend.controls.selectors import TAO_TEMPLATE  # noqa: E402
from backend.controls.web import _reply_after_text, build_read_expression  # noqa: E402

HARNESS = r"""
function mkEl(tag, spec) {
  spec = spec || {};
  const el = {
    tagName: tag.toUpperCase(), id: spec.id || '',
    classes: spec.classes || [], attrs: spec.attrs || {},
    children: spec.children || [], parent: null, _text: spec.text || '',
    value: spec.value || '', disabled: !!spec.disabled,
    readOnly: !!spec.readOnly, hidden: !!spec.hidden,
    rect: spec.rect || {left: 0, top: 0, width: 100, height: 24},
    visible: spec.visible === undefined ? true : spec.visible,
  };
  el.classList = {contains: (c) => el.classes.indexOf(c) >= 0};
  el.getAttribute = (a) => (a === 'class' ? el.classes.join(' ') : (el.attrs[a] === undefined ? null : el.attrs[a]));
  Object.defineProperty(el, 'attributes', {get: () => {
    const arr = Object.keys(el.attrs).map((k) => ({name: k, value: el.attrs[k]}));
    if (el.classes.length) arr.push({name: 'class', value: el.classes.join(' ')});
    return arr;
  }});
  Object.defineProperty(el, 'textContent', {get: () => {
    let t = el._text;
    el.children.forEach((c) => { t += c.textContent; });
    return t;
  }});
  Object.defineProperty(el, 'parentElement', {get: () => el.parent});
  Object.defineProperty(el, 'previousElementSibling', {get: () => {
    if (!el.parent) return null;
    const sibs = el.parent.children;
    const i = sibs.indexOf(el);
    return i > 0 ? sibs[i - 1] : null;
  }});
  el.getBoundingClientRect = () => ({left: el.rect.left, top: el.rect.top,
    width: el.rect.width, height: el.rect.height, right: 0, bottom: 0});
  el.offsetParent = el.visible ? {tag: 'body'} : null;
  el.getClientRects = () => (el.visible ? [{}] : []);
  el.contains = (o) => {
    let n = o;
    while (n) { if (n === el) return true; n = n.parent; }
    return false;
  };
  el.children.forEach((c) => { c.parent = el; });
  return el;
}

let DOCQ = null; // set by mkDoc: {q, qa} shared with elements
function attachSelectors(el) {
  el.querySelector = (s) => DOCQ.q(s);
  el.querySelectorAll = (s) => DOCQ.qa(s);
}

function mkDoc(rootEls, opts) {
  opts = opts || {};
  const all = [];
  const walk = (el) => { all.push(el); el.children.forEach(walk); };
  rootEls.forEach(walk);
  const matches = (el, part) => {
    if (part[0] === '#') return el.id === part.slice(1);
    let ok = true;
    part.split('.').filter(Boolean).forEach((seg) => {
      const m = seg.match(/^([^[]+)((?:\[[^\]]+\])*)$/);
      if (!m) { ok = false; return; }
      if (!el.classList.contains(m[1])) ok = false;
      const arx = /\[([^\]]+)\]/g;
      let am;
      while ((am = arx.exec(m[2] || ''))) {
        if (el.attrs[am[1]] === undefined && el.getAttribute(am[1]) === null) ok = false;
      }
    });
    return ok;
  };
  const select = (sel) => {
    const parts = sel.trim().split(/\s+/);
    let pool = all;
    for (let i = 0; i < parts.length; i++) {
      pool = pool.filter((el) => matches(el, parts[i])
        && (i === 0 ? true : parts.slice(0, i).some((_, k) => hasAnc(el, parts, k + 1, i))));
    }
    return pool;
  };
  const hasAnc = (el, parts, from, to) => {
    let n = el.parent;
    while (n) {
      let ok = true;
      for (let i = from; i <= to; i++) {
        const target = (i === to) ? el : null;
        void target; void ok;
      }
      n = n.parent;
    }
    return true; // simplified: descendant parts after the first are re-checked below
  };
  // simpler correct implementation for the shapes this template uses:
  const q = (sel) => {
    const parts = sel.trim().split(/\s+/);
    if (parts.length === 1) return all.find((el) => matches(el, parts[0])) || null;
    return all.find((el) => matches(el, parts[parts.length - 1])
      && ancestorMatches(el, parts, 0, parts.length - 2)) || null;
  };
  const qa = (sel) => {
    const parts = sel.trim().split(/\s+/);
    if (parts.length === 1) return all.filter((el) => matches(el, parts[0]));
    return all.filter((el) => matches(el, parts[parts.length - 1])
      && ancestorMatches(el, parts, 0, parts.length - 2));
  };
  const ancestorMatches = (el, parts, lo, hi) => {
    let n = el.parent;
    let i = hi;
    while (n && i >= lo) {
      if (!matches(n, parts[i])) return false;
      i -= 1; n = n.parent;
    }
    return i < lo;
  };
  DOCQ = {q, qa};
  all.forEach(attachSelectors);
  return {
    title: opts.title || 'Tao · ntd-default',
    visibilityState: 'visible',
    hasFocus: () => opts.focused !== false,
    body: {tagName: 'BODY'}, documentElement: {tagName: 'HTML'},
    activeElement: opts.active || {tagName: 'BODY'},
    elementFromPoint: (x, y) => {
      const hits = all.filter((el) => el.visible && !el.hidden
        && x >= el.rect.left && x <= el.rect.left + el.rect.width
        && y >= el.rect.top && y <= el.rect.top + el.rect.height);
      return hits.length ? hits[hits.length - 1] : null;
    },
    querySelector: q, querySelectorAll: qa,
  };
}

function buildTaoPage(bubbleSpecs) {
  const field = mkEl('textarea', {id: 'prompt-input', value: '',
    attrs: {placeholder: '描述任务', style: 'height: 20px'},
    rect: {left: 60, top: 700, width: 900, height: 24}});
  const send = mkEl('button', {id: 'send-btn', classes: [],
    text: '发送', rect: {left: 980, top: 700, width: 60, height: 24}});
  const inputRow = mkEl('div', {children: [field, send]});
  const composer = mkEl('footer', {id: 'composer', children: [inputRow]});
  const seatTitle = mkEl('span', {id: 'seat-title', text: 'veda'});
  const convRows = [mkEl('div', {classes: ['ui-conv'], attrs: {'data-ui-sid': 'sess-0001', 'data-ui-state': 'current'},
    children: [mkEl('span', {classes: ['ui-conv-title'], text: '当前对话'})]})];
  const streamKids = bubbleSpecs.map((b) => mkEl('div', {
    classes: b.classes, text: b.text, hidden: !b.visible,
    rect: {left: 10, top: 100, width: 600, height: 20}}));
  const stream = mkEl('div', {id: 'chat-stream', children: streamKids});
  const rail = mkEl('div', {id: 'conv-rail', children: convRows});
  const stage = mkEl('section', {id: 'stage', children: [seatTitle, rail, stream, composer]});
  return {doc: mkDoc([stage], {title: 'Tao · ntd-default'}),
          field, send};
}

const EXPR = process.env.TAO_EXPR;
const EXPR2 = process.env.TAO_EXPR2;
const cases = {};

// case 1: base page with mixed bubble kinds (all after the new user text)
{
  const f = buildTaoPage([
    {classes: ['bubble', 'user'], text: process.env.TAO_TEXT, visible: true},
    {classes: ['bubble'], text: '系统提示：已收到', visible: true},
    {classes: ['bubble', 'agent', 'live-draft'], text: '临时草稿…', visible: true},
    {classes: ['bubble', 'ask'], text: '确认 y / 拒绝 n', visible: true},
    {classes: ['bubble', 'agent', 'md'], text: '真实回复正文', visible: true},
    {classes: ['bubble', 'agent', 'md'], text: '隐藏回复', visible: false},
  ]);
  cases.base = new Function('document', 'return ' + EXPR)(f.doc);
}

// case 2: multiline autoGrow - style height + geometry change, SAME node
{
  const f2 = buildTaoPage([{classes: ['bubble', 'user'], text: process.env.TAO_TEXT, visible: true}]);
  f2.field.attrs['style'] = 'height: 88px';
  f2.field.rect = {left: 60, top: 660, width: 900, height: 88};
  f2.field.value = process.env.TAO_TEXT;
  cases.resized = new Function('document', 'return ' + EXPR)(f2.doc);
}

// case 3: window moved - button rect shifts, same node
{
  const f3 = buildTaoPage([{classes: ['bubble', 'user'], text: process.env.TAO_TEXT, visible: true}]);
  f3.send.rect = {left: 1180, top: 820, width: 60, height: 24};
  cases.moved = new Function('document', 'return ' + EXPR)(f3.doc);
}

// case 4: identity-insufficient field - class locator, no id, no stable attrs
{
  const f4 = buildTaoPage([]);
  f4.field.id = '';
  f4.field.classes = ['prompt-area'];
  f4.field.attrs = {style: 'height: 20px'};
  cases.noSig = new Function('document', 'return ' + EXPR2)(f4.doc);
}

process.stdout.write(JSON.stringify(cases));
"""

TEXT = "帮我盘一下今天的作业"


@unittest.skipIf(shutil.which("node") is None, "node not available")
class ExprJsTest(unittest.TestCase):
    """Actual snapshot expression vs fixture DOM, then Python judgment."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tao-expr-js-")
        expr = build_read_expression(TAO_TEMPLATE, "#prompt-input", "#send-btn")
        expr2 = build_read_expression(TAO_TEMPLATE, ".prompt-area", "#send-btn")
        harness = pathlib.Path(cls.tmp) / "harness.js"
        harness.write_text(HARNESS, encoding="utf-8")
        env = dict(__import__("os").environ, TAO_EXPR=expr, TAO_EXPR2=expr2,
                 TAO_TEXT=TEXT)
        r = subprocess.run([shutil.which("node"), str(harness)],
                           capture_output=True, text=True, env=env, cwd=cls.tmp)
        if r.returncode != 0:
            raise AssertionError("harness failed: " + r.stderr[:800])
        cls.snap = json.loads(r.stdout)

    def test_base_identity_and_controls(self):
        s = self.snap["base"]
        self.assertTrue(s["ok"])
        self.assertEqual(s["page"], "Tao · ntd-default")
        self.assertEqual(s["seat"], "veda")
        self.assertEqual(s["sids"], ["sess-0001"])
        self.assertEqual(s["field"]["count"], 1)
        self.assertEqual(s["button"]["count"], 1)
        self.assertEqual(s["field"]["sig"], "id")
        self.assertEqual(s["button"]["sig"], "id")
        self.assertTrue(s["active"])

    def test_resize_same_node_fp_stable(self):
        base, resized = self.snap["base"], self.snap["resized"]
        self.assertNotEqual(base["field"]["fp"], "")
        self.assertEqual(base["field"]["fp"], resized["field"]["fp"])  # no false stale
        self.assertEqual(resized["field"]["value"], TEXT)

    def test_move_refetch_hit_point(self):
        base, moved = self.snap["base"], self.snap["moved"]
        self.assertEqual(base["button"]["fp"], moved["button"]["fp"])  # same node
        self.assertNotEqual((base["button"]["x"], base["button"]["y"]),
                            (moved["button"]["x"], moved["button"]["y"]))  # fresh hit

    def test_identity_signal_insufficient(self):
        f = self.snap["noSig"]["field"]
        self.assertEqual(f["sig"], "none")  # no id, no stable attrs
        self.assertNotIn("#", f["id"].split(">")[-1])  # own segment: position-only

    def test_reply_judgment_linkage(self):
        # Python judgment over the bubbles the REAL expression returned
        bubbles = self.snap["base"]["bubbles"]
        kinds = [b.get("kind") for b in bubbles]
        self.assertEqual(kinds, ["user", "system", "agent_draft", "ask", "agent", "agent"])
        # committed agent after new user text -> confirmed
        self.assertTrue(_reply_after_text({"bubbles": bubbles}, TEXT, 0))
        # hidden agent never counts
        no_hidden = [b for b in bubbles if b.get("visible", True)]
        self.assertTrue(_reply_after_text({"bubbles": no_hidden}, TEXT, 0))
        # system / draft / ask alone never confirm
        for keep in ("system", "agent_draft", "ask"):
            subset = [bubbles[0]] + [b for b in bubbles if b.get("kind") == keep]
            self.assertFalse(_reply_after_text({"bubbles": subset}, TEXT, 0),
                             "kind=" + keep)
        # old committed agent BEFORE the new text never counts
        old_only = [bubbles[4], bubbles[0]]
        self.assertFalse(_reply_after_text({"bubbles": old_only}, TEXT, 0))


if __name__ == "__main__":
    unittest.main()
