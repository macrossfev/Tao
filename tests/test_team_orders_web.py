"""In-process HTTP tests. Set TAO_LOOP_TEST_CLI to an isolated tao-agent binary for Rust cases."""
import asyncio
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

os.environ.setdefault('APP_DIR', str(Path(__file__).resolve().parents[1]))
from backend import auth, main, team_orders as team, workorders as old

CAP, EXEC, OTHER = 'cap1:cap1', 'cap1:footman1', 'cap2:cap1'
BASE = dict(dispatch=True, title='核对班次摘要', goal='确认摘要能区分未测与失败',
            tradeoff='先核对可复现的单个班次，不改历史数据', page='notes/cases.md')
ASSIGN = dict(BASE, to_pane_id='w1:p2')
DIRECT = dict(BASE, mode='direct', complexity='simple', reason='范围仅一个固定样例，可直接核对')
ACT = dict(note='单个班次已复跑', evidence='样例一显示未测，样例二显示失败',
           deviation='样例数据没有多语言说明', suggestion='补充跨语言样例')
OPT = dict(judgment='原判断覆盖了两个不同的状态', action_review='已交叉核对输出与记录',
           note='补充两个状态的反例，避免混用')
CLI = os.environ.get('TAO_LOOP_TEST_CLI')
needs_cli = pytest.mark.skipif(not CLI, reason='set TAO_LOOP_TEST_CLI for isolated Rust integration')


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False))


def entry(loop=None):
    wf = {'note': '结果已交回', 'pending': True, 'alert': False}
    if loop is not None:
        wf['loop'] = loop
    return {'id': 'sample', 'from': CAP, 'to': EXEC, 'title': '测试单', 'team': wf,
            'state': 'review', 'requeues': 0, 'created_at_ms': 1, 'accepted_at_ms': 2,
            'timeout_min': 5, 'notes': [], 'receipt_at_ms': 3, 'receipt_path': None}


@pytest.fixture
def board(tmp_path, monkeypatch):
    data, wiki = tmp_path / 'data', tmp_path / 'wiki'
    data.mkdir()
    (wiki / 'notes').mkdir(parents=True)
    (wiki / 'notes/cases.md').write_text('两种班次：未测或失败。')
    seats = [CAP, EXEC, OTHER, 'cap2:footman1']
    dump(data / 'tao-seats.json', {'version': 1, 'bindings': [dict(seat=s, person='u'+str(i)) for i, s in enumerate(seats)]})
    dump(data / 'seats.json', {s.replace(':', '/'): {'pane_id': p} for s, p in zip(seats, ['w1:p1','w1:p2','w2:p1','w2:p2'])})
    monkeypatch.setattr(team, 'DATA', data)
    monkeypatch.setattr(team, 'WIKI', wiki)
    monkeypatch.setattr(team, 'LEDGER', data / 'tao-dispatch.json')
    monkeypatch.setattr(old, 'WO_PATH', data / 'workorders.json')
    monkeypatch.setattr(main, '_ensure_awake', AsyncMock())
    monkeypatch.setattr(main, 'pane_meta', Mock(side_effect=lambda pid: {'pane_id': pid}))
    monkeypatch.setattr(main, 'audit', Mock())
    for name in ('TAO_AGENT_SEAT', 'TAO_SUPERVISOR_SEAT', 'TAO_AGENT_WIKI_DIR', 'TAO_AGENT_DISPATCH_FILE', 'TAO_AGENT_SEATS_FILE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('STUDIO_AUTH_REQUIRED', '1')
    monkeypatch.setenv('TAO_WEB_SEAT', CAP)
    real_run = subprocess.run

    def isolated(cmd, **kwargs):
        assert CLI and Path(CLI).is_absolute() and cmd[:2] == ['tao-agent', 'dispatch']
        for flag, path in [('--dispatch-file', team.LEDGER), ('--seats-file', data / 'tao-seats.json'), ('--wiki-dir', wiki)]:
            assert cmd.count(flag) == 1 and cmd[cmd.index(flag)+1] == str(path)
        assert kwargs['env']['TAO_AGENT_SEAT'] == cmd[cmd.index('--from')+1]
        return real_run([CLI, *cmd[1:]], **kwargs)
    monkeypatch.setattr(team.subprocess, 'run', Mock(side_effect=isolated))
    return tmp_path


def call(method='GET', payload=None, *, cookie=True, code=200):
    async def request():
        transport = httpx.ASGITransport(app=main.app, client=('127.0.0.1', 1234))
        cookies = {auth.COOKIE_NAME: auth.issue_token()} if cookie else {}
        async with httpx.AsyncClient(transport=transport, base_url='http://localhost', cookies=cookies) as client:
            return await client.request(method, '/api/workorders', json=payload)
    response = asyncio.run(request())
    assert response.status_code == code, response.text
    return response.json()


def act(w, action, code=200, **fields):
    response = call('PATCH', dict(id=w['id'], round=w['round'], action=action, **fields), code=code)
    return response.get('workorder')


def test_auth_disabled_missing_cookie_or_binding_read_only(board, monkeypatch):
    dump(team.LEDGER, {'version': 1, 'dispatches': [entry()]})
    before = team.LEDGER.read_bytes()
    for enabled, cookie, seat in [('0', True, CAP), ('1', False, CAP), ('1', True, ''), ('1', True, 'unknown')]:
        monkeypatch.setenv('STUDIO_AUTH_REQUIRED', enabled)
        monkeypatch.setenv('TAO_WEB_SEAT', seat)
        view = call(cookie=cookie)
        assert not view['web'] and view['workorders'][0]['actions'] == []
        call('POST', ASSIGN, cookie=cookie, code=403)
        call('PATCH', dict(id='rust:sample', round=1, status='accepted', note='已比对'), cookie=cookie, code=403)
    monkeypatch.setenv('TAO_WEB_SEAT', CAP)
    dump(team.DATA / 'seats.json', {'cap1/cap1': {'pane_id': 'w1:p2'}, 'cap1/footman1': {'pane_id': 'w1:p2'}})
    call('POST', ASSIGN, code=403)
    assert before == team.LEDGER.read_bytes()
    team.subprocess.run.assert_not_called()
    main._ensure_awake.assert_not_called()
    main.audit.assert_not_called()


def test_bypass_and_impersonation_have_no_side_effects(board, monkeypatch):
    dump(old.WO_PATH, [{'id': 'WO-old', 'status': 'queued'}])
    dump(team.LEDGER, {'version': 1, 'dispatches': [entry()]})
    before = {p: p.read_bytes() for p in board.rglob('*') if p.is_file()}
    for bad in ('from_pane_id', 'from_label', 'actor', 'wiki_dir', 'wiki_root', 'dispatch_file', 'raw_path'):
        call('POST', dict(ASSIGN, **{bad: CAP}), code=422)
    for changes, code in [({'dispatch': False}, 403), ({'to_pane_id':'w2:p2'}, 403),
                          ({'goal':' '}, 409), ({'query':'班次'}, 409), ({'page':'notes/../cases.md'}, 409)]:
        call('POST', dict(ASSIGN, **changes), code=code)
    call('POST', dict(DIRECT, complexity='complex', reviewer=CAP), code=403)
    patch = dict(id='rust:sample', round=1, status='accepted', note='已比对')
    call('PATCH', dict(patch, id='WO-old'), code=403)
    call('PATCH', dict(patch, actor=CAP), code=422)
    call('PATCH', dict(patch, round=0), code=409)
    call('PATCH', dict(patch, round=True), code=422)
    monkeypatch.setenv('TAO_WEB_SEAT', EXEC)
    call('POST', ASSIGN, code=403)
    call('PATCH', patch, code=403)
    assert call()['workorders'][1]['actions'] == []
    assert before == {p: p.read_bytes() for p in board.rglob('*') if p.is_file()}
    team.subprocess.run.assert_not_called()
    main.pane_meta.assert_not_called()
    main._ensure_awake.assert_not_called()
    main.audit.assert_not_called()


@pytest.mark.parametrize('actor', [CAP, EXEC, OTHER])
def test_complex_review_requires_native_channel(board, monkeypatch, actor):
    monkeypatch.setenv('TAO_WEB_SEAT', actor)
    record = entry({'reviewer': OTHER, 'complexity': 'complex', 'wiki_root': str(team.WIKI)})
    dump(team.LEDGER, {'version': 1, 'dispatches': [record]})
    order = call()['workorders'][0]
    assert 'approve' not in order['actions'] and 'wiki_root' not in order['loop']
    act(order, 'approve', code=403, note='不能代替独立人')
    call('PATCH', dict(id='rust:sample', round=1, status='accepted', note='不能改状态'), code=409)
    team.subprocess.run.assert_not_called()
    main.audit.assert_not_called()


@needs_cli
def test_legacy_native_rules(board):
    dump(team.LEDGER, {'version': 1, 'dispatches': [entry()]})
    order = call()['workorders'][0]
    assert order['loop'] is None and order['actions'] == ['approve', 'return']
    out = call('PATCH', dict(id=order['id'], round=1, status='accepted', note='核对旧单'))
    assert out['workorder']['status'] == 'accepted'


@needs_cli
def test_direct_receipt_review_and_raw(board):
    w = call('POST', DIRECT)['workorder']
    assert w['status'] == 'running' and w['loop']['think']['wiki']['status'] == 'read'
    act(w, 'submit', code=409, note='缺少实测')
    w = act(w, 'submit', **ACT)
    assert w['status'] == 'receipt_pending' and w['loop']['act']['evidence'] == ACT['evidence']
    w = act(w, 'approve', note='已按两个样例复核')
    assert w['status'] == 'optimize' and w['loop']['review']['self_check']
    act(w, 'optimize', code=409, kind='add', note='缺少判断和行动')
    w = act(w, 'optimize', kind='add', **OPT)
    raw = w['loop']['optimize']['raw_path']
    assert w['status'] == 'accepted' and raw.startswith('raw/') and (team.WIKI / raw).is_file()
    act(w, 'optimize', code=403, kind='add', **OPT)
    assert len(list((team.WIKI / 'raw').glob('*.md'))) == 1
    main._ensure_awake.assert_not_called()


@needs_cli
def test_assignment_failure_before_wake_and_cross_round_stop(board, monkeypatch):
    call('POST', dict(ASSIGN, page='notes/missing.md'), code=409)
    call('POST', dict(ASSIGN, page='', query='other-topic'), code=409)
    main._ensure_awake.assert_not_called()
    main.audit.assert_not_called()
    w = call('POST', dict(ASSIGN, page='', query='other-topic', gap='样例未说明其他主题'))['workorder']
    assert w['status'] == 'queued' and w['loop']['think']['wiki']['gap']
    main._ensure_awake.assert_awaited_once_with({'pane_id':'w1:p2'})
    # Only seat delivery is simulated. Rust owns all other dispatch transitions.
    reg = json.loads(team.LEDGER.read_text())
    reg['dispatches'][0]['accepted_at_ms'] = 123
    dump(team.LEDGER, reg)
    monkeypatch.setenv('TAO_WEB_SEAT', EXEC)
    w = act(w, 'block', **ACT)
    assert w['status'] == 'blocked'
    monkeypatch.setenv('TAO_WEB_SEAT', CAP)
    act(w, 'approve', code=403, note='受阻不能通过')
    act(w, 'return', code=409, note='不能复用缺口')
    w2 = act(w, 'return', note='补查另一页', page='notes/cases.md', tradeoff='使用刚核实的样例页')
    assert w2['round'] == 2 and len(w2['loop']['history']) == 1
    before = team.LEDGER.read_bytes()
    act(w, 'stop', code=409, note='拒绝过期轮次')
    assert before == team.LEDGER.read_bytes()
    reg = json.loads(before)
    reg['dispatches'][0]['accepted_at_ms'] = 456
    dump(team.LEDGER, reg)
    monkeypatch.setenv('TAO_WEB_SEAT', EXEC)
    w2 = act(w2, 'block', **ACT)
    monkeypatch.setenv('TAO_WEB_SEAT', CAP)
    w2 = act(w2, 'stop', note='不具备进一步验证条件')
    assert w2['status'] == 'optimize' and w2['loop']['review']['verdict'] == 'stop'
    act(w2, 'optimize', kind='reuse', code=409, **OPT)
    assert act(w2, 'optimize', kind='unverified', **OPT)['status'] == 'failed'


@needs_cli
def test_complex_direct_cannot_approve_even_as_reviewer(board, monkeypatch):
    w = call('POST', dict(DIRECT, complexity='complex', reviewer=OTHER))['workorder']
    w = act(w, 'submit', **ACT)
    before = team.LEDGER.read_bytes()
    for seat in (CAP, OTHER):
        monkeypatch.setenv('TAO_WEB_SEAT', seat)
        act(w, 'approve', code=403, note='网页不能代验')
    assert before == team.LEDGER.read_bytes()


def simulate_delivery(state='start'):
    reg = json.loads(team.LEDGER.read_text())
    reg['dispatches'][0].update(state=state, accepted_at_ms=111)
    dump(team.LEDGER, reg)


@needs_cli
def test_third_rejection_commits_pause_not_another_retry(board):
    w = call('POST', dict(DIRECT, issue='summary', method='initial'))['workorder']
    w = act(w, 'submit', **ACT)
    act(w, 'return', code=409, note='要求复测', method='alternative')
    w = act(w, 'return', note='两项证据重查', method='alternative', change='由检查汇总改为逐项比对')
    assert w['round'] == 2 and w['loop']['retry']['method'] == 'alternative'
    for expected_round in (3, 3):
        simulate_delivery()
        w = act(w, 'submit', **ACT)
        w = act(w, 'return', note='仍有样例需要重查')
        assert w['round'] == expected_round
    assert w['status'] == 'blocked' and w['actions'] == ['stop']
    assert w['loop']['escalation']['rounds'] == [1, 2, 3]
    before = team.LEDGER.read_bytes()
    audit_count = main.audit.call_count
    act(w, 'return', code=403, note='仍有样例需要重查')
    assert before == team.LEDGER.read_bytes() and main.audit.call_count == audit_count
    assert act(w, 'stop', note='三次失败后停止尝试')['status'] == 'optimize'


@needs_cli
def test_timeout_without_receipt_does_not_count_as_failure(board):
    w = call('POST', DIRECT)['workorder']
    for i in range(3):
        simulate_delivery('timeout')
        w = act(w, 'return', note='仅有超时没有实际回执')
        assert w['round'] == i+2 and not w['loop']['escalation']


@needs_cli
def test_approval_after_seat_swap_preserves_authorship(board, monkeypatch):
    w = call('POST', dict(ASSIGN, complexity='simple'))['workorder']
    simulate_delivery()
    monkeypatch.setenv('TAO_WEB_SEAT', EXEC)
    w = act(w, 'submit', **ACT)
    table = team.DATA / 'tao-seats.json'
    doc = json.loads(table.read_text())
    a, b = doc['bindings'][:2]
    a['person'], b['person'] = b['person'], a['person']
    dump(table, doc)
    monkeypatch.setenv('TAO_WEB_SEAT', CAP)
    before = team.LEDGER.read_bytes()
    act(w, 'approve', code=409, note='换席不能代替独立验收')
    assert before == team.LEDGER.read_bytes()


@needs_cli
def test_raw_failure_held_retry_and_dedup(board):
    def reviewed():
        w = call('POST', DIRECT)['workorder']
        w = act(w, 'submit', **ACT)
        return act(w, 'approve', note='按样例逐项复核')
    w = reviewed()
    raw = team.WIKI / 'raw'
    raw.write_text('模拟错误类型的收件箱')
    act(w, 'optimize', code=409, kind='correct', **OPT)
    pending = call()['workorders'][0]
    assert pending['status'] == 'optimize' and pending['loop']['optimize']['raw_error']
    act(w, 'optimize', code=409, kind='unverified', **OPT)
    raw.rename(team.WIKI / 'invalid-raw')
    done = act(w, 'optimize', kind='correct', **OPT)
    again = act(reviewed(), 'optimize', kind='correct', **OPT)
    assert done['loop']['optimize']['raw_path'] == again['loop']['optimize']['raw_path']
    assert again['loop']['optimize']['duplicate'] and len(list(raw.glob('*.md'))) == 1


@needs_cli
def test_wake_failure_is_not_a_second_assignment(board):
    main._ensure_awake.side_effect = RuntimeError('simulate unavailable pane')
    result = call('POST', ASSIGN)
    assert result['warning'] and result['workorder']['status'] == 'queued'
    assert len(call()['workorders']) == 1 and team.subprocess.run.call_count == 1


@needs_cli
def test_private_ledger_fields_never_returned_to_web(board):
    created = call('POST', DIRECT)
    submitted = act(created['workorder'], 'submit', **ACT)
    internal = json.loads(team.LEDGER.read_text())['dispatches'][0]['team']['loop']
    private = ('seats_file', 'author_people', 'wiki_root')
    assert all(internal[key] for key in private)
    for response in (created, submitted, call()):
        encoded = json.dumps(response)
        assert not any(key in encoded for key in private)
        assert str(board) not in encoded
