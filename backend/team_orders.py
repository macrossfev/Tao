"""Project Rust dispatches onto the existing board. Rust owns all transitions."""
import json
import subprocess
import time
import uuid
from pathlib import Path

DATA = Path('/app/data')
LEDGER = DATA / 'tao-dispatch.json'


def _run(*args):
    proc = subprocess.run(['tao-agent', 'dispatch', *args], capture_output=True, text=True, timeout=10)
    if proc.returncode:
        raise ValueError(proc.stderr.strip() or '工单操作失败')


def _entries():
    if not LEDGER.exists():
        return []
    return [e for e in json.loads(LEDGER.read_text())['dispatches'] if e.get('team')]


def _seats():
    bindings = json.loads((DATA / 'tao-seats.json').read_text())['bindings']
    registry = json.loads((DATA / 'seats.json').read_text())
    found = {}
    for key, meta in registry.items():
        group, label = key.split('/', 1)
        matches = [b['seat'] for b in bindings if b['seat'].split(':')[0].lower() == group.lower()
                   and label.lower() in (b['seat'].split(':')[-1].lower(), b.get('display_name', '').lower(), b.get('person', '').lower())]
        if len(matches) == 1:
            found[matches[0]] = (meta.get('pane_id', ''), label)
    return found


def board():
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
        status = {'start': 'running' if e.get('accepted_at_ms') else 'queued',
                  'review': 'receipt_pending', 'approved': 'accepted'}.get(e['state'], e['state'])
        result.append(dict(id='rust:'+e['id'], native=True, round=e['requeues']+1,
                           workspace_label=group, workspace_id=pid.partition(':')[0],
                           from_label=src, from_pane_id=origin, to_label=label, to_pane_id=pid,
                           title=e['title'].splitlines()[0][:80], body=e['title'], status=status,
                           note=' · '.join(filter(None,[e['team']['note'],e.get('receipt_path')])),
                           created_at=time.strftime('%Y-%m-%dT%H:%M:%S%z',time.localtime(e['created_at_ms']/1000))))
    return result


def assign(body):
    seats = {pid: seat for seat, (pid, _) in _seats().items() if pid}
    src, dest = seats.get(body.from_pane_id), seats.get(body.to_pane_id)
    if not src or not dest:
        raise ValueError('找不到唯一的发单席或接单席，请刷新工位')
    ident = uuid.uuid4().hex[:16]
    _run('assign', ident, '--from', src, '--to', dest, '--title', body.body.strip() or body.title)
    return next(w for w in board() if w['id']=='rust:'+ident)


def decide(body):
    op = {'accepted':'approve', 'rejected':'return'}.get(body.status)
    if not op or not body.round or not (body.note or '').strip():
        raise ValueError('验收或补做需要轮次和说明')
    ident = body.id.removeprefix('rust:')
    e = next((e for e in _entries() if e['id']==ident), None)
    if not e:
        raise ValueError('工单不存在')
    _run(op, ident, '--from', e['from'], '--round', str(body.round), '--note', '网页人工处理：'+body.note)
    return next(w for w in board() if w['id']==body.id)
