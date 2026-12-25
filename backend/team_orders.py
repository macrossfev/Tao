"""Project Rust dispatches onto the board. Rust owns the ledger and all transitions."""
import json
import os
import re
import subprocess
import time
import uuid
from collections import Counter
from pathlib import Path

DATA = Path('/app/data')
LEDGER = DATA / 'tao-dispatch.json'
WIKI = Path('/share/llmwiki')  # pin revalidation and raw writes to this instance, not a client path


def _run(op, ident, actor, *args):
    # Only named arguments constructed here. Neither roots nor caller come from the client.
    cmd = ['tao-agent', 'dispatch', op, ident, '--from', actor,
           '--dispatch-file', str(LEDGER), '--seats-file', str(DATA / 'tao-seats.json'),
           '--wiki-dir', str(WIKI), *args]
    proc = subprocess.run(cmd, env={**os.environ, 'TAO_AGENT_SEAT': actor},
                          capture_output=True, text=True, timeout=10)
    if proc.returncode:
        raise ValueError(proc.stderr.strip() or '工单操作失败')


def _entries():
    if not LEDGER.exists():
        return []
    return [e for e in json.loads(LEDGER.read_text())['dispatches'] if e.get('team')]


def _seats():
    """Resolve only one-to-one bindings, including after a display-name or pane change."""
    try:
        bindings = json.loads((DATA / 'tao-seats.json').read_text())['bindings']
        registry = json.loads((DATA / 'seats.json').read_text())
        seat_counts = Counter(b['seat'] for b in bindings)
        pane_counts = Counter(meta.get('pane_id') for meta in registry.values())
        matches = {}
        for key, meta in registry.items():
            group, _, label = key.partition('/')
            pid = meta.get('pane_id')
            if not label or not pid or pane_counts[pid] != 1:
                continue
            candidates = [b['seat'] for b in bindings
                          if b['seat'].partition(':')[0].lower() == group.lower()
                          and label.lower() in (b['seat'].partition(':')[2].lower(),
                                               b.get('display_name', '').lower(), b.get('person', '').lower())]
            if len(candidates) == 1 and seat_counts[candidates[0]] == 1:
                matches.setdefault(candidates[0], []).append((pid, label))
        return {seat: rows[0] for seat, rows in matches.items() if len(rows) == 1}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}  # keep historical orders readable; do not invent an identity


def _captain(seat):
    return bool(re.fullmatch(r'[^:]+:cap[1-9][0-9]*', seat))


def access(actor):
    """An authenticated, single-principal installation may opt into one fixed proxy seat."""
    seats = _seats() if actor else {}
    if actor not in seats or os.environ.get('TAO_AGENT_SEAT', actor) != actor:
        return {}
    captain = _captain(actor)
    targets, reviewers = [], []
    for seat, (pid, label) in seats.items():
        if seat == actor:
            continue
        other_captain = _captain(seat)
        same_team = seat.partition(':')[0] == actor.partition(':')[0]
        row = dict(seat=seat, pane_id=pid, label=label)
        if other_captain and captain:
            reviewers.append(row)
        if ((other_captain and (captain or actor == os.environ.get('TAO_SUPERVISOR_SEAT')))
                or (captain and same_team and re.fullmatch(r'footman(?:[1-9][0-9]*)?', seat.partition(':')[2]))):
            targets.append(row)
    return dict(seat=actor, pane_id=seats[actor][0], can_direct=captain,
                targets=targets, reviewers=reviewers)


def _actions(e, actor):
    """Same guard for GET hints and every PATCH. Rust rechecks under the ledger lock."""
    if not actor:
        return []
    state = e['state']
    loop = e['team'].get('loop')
    if actor == e['to'] and e.get('accepted_at_ms') is not None and state in ('start', 'timeout'):
        actions = ['submit', 'block']
    else:
        actions = []
    owner = actor == e['from']
    if loop and loop.get('escalation') and state == 'blocked':
        return ['stop'] if owner else []
    if owner and loop and state == 'optimize':
        return ['optimize']
    reviewer = e['from'] if loop is None else loop.get('reviewer')
    if state == 'review' and actor == reviewer:
        # Only a native channel can attest an independent review. Sending work back
        # for corrections or recording a stop is not an acceptance.
        if loop is None or (loop.get('complexity') == 'simple' and owner):
            actions.append('approve')
        actions.append('return')
    if owner and state in ('blocked', 'timeout'):
        actions.append('return')
    if owner and loop and state in ('review', 'blocked', 'timeout'):
        actions.append('stop')
    return actions


def board(actor=''):
    entries = _entries()
    if not entries:
        return []
    seats = _seats()
    result = []
    for e in entries:
        src, dest = e['from'], e['to']
        group = dest.split(':')[0]
        pid, label = seats.get(dest, ('', dest))
        origin, _ = seats.get(src, ('', src))
        status = {'start': 'running' if e.get('accepted_at_ms') is not None else 'queued',
                  'review': 'receipt_pending', 'approved': 'accepted'}.get(e['state'], e['state'])
        cycle = e['team'].get('loop')
        if cycle is not None:
            cycle = {k: cycle.get(k) for k in ('mode', 'reason', 'complexity', 'reviewer',
                                               'think', 'act', 'review', 'optimize', 'history',
                                               'retry', 'escalation')}
        result.append(dict(id='rust:'+e['id'], native=True, round=e['requeues']+1,
                           workspace_label=group, workspace_id=pid.partition(':')[0],
                           from_label=src, from_pane_id=origin, to_label=label, to_pane_id=pid,
                           title=e['title'].splitlines()[0][:80], body=e['title'], status=status,
                           loop=cycle, actions=_actions(e, actor if actor in seats else ''),
                           note=' · '.join(filter(None, [e['team'].get('note'), e.get('receipt_path')])),
                           created_at=time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(e['created_at_ms']/1000))))
    return result


def _fields(body, *names):
    args = []
    for name in names:
        value = getattr(body, name)
        if not value:
            raise ValueError(f'缺少必填字段：{name}')
        args.extend(['--' + name, value])
    return args


def _basis(body):
    args = []
    if bool(body.page) == bool(body.query) or (body.gap and not body.query):
        raise ValueError('请指定一个本库页面，或提供检索关键词与实际缺口')
    if body.page:
        if (not body.page.startswith('notes/') or not body.page.endswith('.md')
                or '\\' in body.page or any(p in ('', '.', '..') for p in body.page.split('/'))):
            raise ValueError('页面必须是本库 notes/ 下的相对 .md 路径')
        args += _fields(body, 'page')
    else:
        args += _fields(body, 'query')
        if body.gap:
            args += _fields(body, 'gap')
    return args


def assign(body, web):
    actor = web['seat']
    title = body.body or body.title
    if not title:
        raise ValueError('请填写任务内容')
    args = ['--title', title, *_fields(body, 'goal', 'tradeoff')]
    args += _basis(body)
    for key in ('issue', 'method'):
        if getattr(body, key):
            args += _fields(body, key)
    if body.mode == 'assign':
        if body.reason or body.reviewer:
            raise ValueError('委派不能携带直办参数')
        dest = next((t['seat'] for t in web['targets'] if t['pane_id'] == body.to_pane_id), None)
        if not dest:
            raise PermissionError('执行席无唯一绑定，或不在允许的派单范围')
        args += ['--to', dest]
        if body.complexity:
            args += _fields(body, 'complexity')
    else:
        if not web['can_direct'] or body.to_pane_id:
            raise PermissionError('只有队长可直办，且不能另指定执行席')
        args += _fields(body, 'reason', 'complexity')
        if body.complexity == 'complex':
            if not any(t['seat'] == body.reviewer for t in web['reviewers']):
                raise PermissionError('复杂直办必须指定另一位已绑定的验收队长')
            args += _fields(body, 'reviewer')
        elif body.reviewer:
            raise ValueError('简单直办无需指定验收席')
    ident = uuid.uuid4().hex[:16]
    _run(body.mode, ident, actor, *args)
    return next(w for w in board(actor) if w['id'] == 'rust:'+ident)


def decide(body, web):
    actor = web['seat']
    if not body.id.startswith('rust:'):
        raise PermissionError('历史看板记录只读')
    ident = body.id.removeprefix('rust:')
    e = next((e for e in _entries() if e['id'] == ident), None)
    if not e:
        raise LookupError('工单不存在')
    if body.round != e['requeues'] + 1:
        raise ValueError('轮次已变化，请刷新后核对新一轮')
    op = body.action
    if body.status:
        if op or e['team'].get('loop') is not None:
            raise ValueError('请明确选择操作，不能直接修改状态')
        op = {'accepted': 'approve', 'rejected': 'return'}[body.status]
    if op not in _actions(e, actor):
        raise PermissionError('当前代理席无权处理这一步，或工单状态已变化')
    args = ['--round', str(body.round), *_fields(body, 'note')]
    act = ('evidence', 'deviation', 'suggestion')
    optimize = ('judgment', 'action_review', 'kind')
    if op in ('submit', 'block') and e['team'].get('loop'):
        args += _fields(body, *act)
    elif any(getattr(body, name) for name in act):
        raise ValueError('这一步不接受执行回执字段')
    if op == 'optimize':
        args += _fields(body, 'judgment', 'kind')
        if not body.action_review:
            raise ValueError('请填写行动复盘')
        args += ['--action', body.action_review]
    elif any(getattr(body, name) for name in optimize):
        raise ValueError('这一步不接受复盘字段')
    if body.issue or body.method or body.change:
        if op != 'return' or not e['team'].get('loop') or not (body.issue or body.method) or not body.change:
            raise ValueError('仅打回时可改问题或方法，且须说明实质变化')
        for key in ('issue', 'method', 'change'):
            if getattr(body, key):
                args += _fields(body, key)
    if body.page or body.query or body.gap or body.tradeoff:
        if op != 'return' or not e['team'].get('loop'):
            raise ValueError('仅新流程的打回允许更新查证依据和取舍')
        args += _fields(body, 'tradeoff')
        if body.page or body.query or body.gap:
            args += _basis(body)
    try:
        _run(op, ident, actor, *args)
    except ValueError:
        # Rejecting the third receipt commits the rejection, but the CLI refuses to
        # start another round. A nonzero exit alone cannot distinguish this case.
        if op != 'return' or e['state'] != 'review':
            raise
        w = next((row for row in board(actor) if row['id'] == body.id), None)
        cycle = (w or {}).get('loop') or {}
        verdict = cycle.get('review') or {}
        if (cycle.get('escalation') and w['status'] == 'blocked' and w['round'] == body.round
                and verdict.get('verdict') == 'return' and verdict.get('actor') == actor
                and verdict.get('round') == body.round and verdict.get('note') == body.note):
            return w
        raise
    return next(w for w in board(actor) if w['id'] == body.id)
