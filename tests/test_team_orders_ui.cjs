// No browser or rendering. Exercise the shipped board functions with an in-memory view.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../frontend/app.js'), 'utf8');
const section = source.slice(source.indexOf('/* ---------------- 工单板 ---------------- */'), source.indexOf('function addFootman('));
const web = {seat:'cap1:cap1', pane_id:'w1:p1', can_direct:true,
  targets:[{seat:'cap1:footman1',pane_id:'w1:p2',label:'成员'}], reviewers:[{seat:'cap2:cap1', label:'队长'}]};
const order = {native:true, id:'rust:abc', round:1, status:'optimize', actions:['optimize'], title:'样例',
  loop:{mode:'assign', complexity:'simple', think:{goal:'目标内容', wiki:{page:'notes/test.md', status:'read'}},
    act:{note:'执行记录', evidence:'样例通过'}, review:{actor:'cap1:cap1',verdict:'approve',note:'已核对'}}};
function fixture() {
  const nodes = new Map();
  const $ = id => { if (!nodes.has(id)) nodes.set(id, {}); return nodes.get(id); };
  const ctx = {S:{woWeb:web, workorders:[order]}, $, setInterval:()=>{},
    esc:val => String(val ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')};
  vm.runInNewContext(section, ctx);
  return ctx;
}

test('only server actions; old records and unprivileged views are read-only', () => {
  const c = fixture();
  assert.match(c.woCard(order, 0), /data-wo-op="optimize"/);
  assert.doesNotMatch(c.woCard({...order,native:false,loop:null}, 0), /data-wo-op="optimize"/);
  c.S.woWeb = {};
  assert.equal(c.canOpenOrder(), false);
  assert.doesNotMatch(c.woCard(order, 0), /data-wo-op="optimize"/);
  assert.match(c.woCard({...order,loop:null,note:'旧备注'},0), /旧备注/);
});

test('review, failed stop, pending publication and actual outcome are distinct', () => {
  const c = fixture();
  const pending = c.woCard(order,0);
  for (const s of ['成果已通过，待复盘','执行记录','样例通过','已核对']) assert.ok(pending.includes(s));
  const stopped = {...order,loop:{...order.loop,review:{verdict:'stop',actor:'cap1:cap1',note:'暂停'}}};
  assert.match(c.woCard(stopped,0), /已停试，待复盘/);
  const held = {raw_error:'投递遇阻', kind:'add', judgment:'原判断', action:'原行动', note:'保留建议'};
  const retry = {...order,loop:{...order.loop,optimize:held}};
  const html = c.woCard(retry,0);
  assert.match(html,/投递失败/);
  assert.doesNotMatch(html,/已投收件箱/);
  assert.equal(c.woPayload({order:retry,op:'optimize'},{kind:'reuse'}).action_review,'原行动');
  const blocked = {...order,status:'blocked',actions:['stop'],loop:{...order.loop,escalation:{}}};
  assert.match(c.woCard(blocked,0),/已停试，需报 J/);
  assert.doesNotMatch(c.woCard({...blocked,status:'timeout'},0),/已停试，需报 J/);
});

test('submitted data does not synthesize an actor, source root or retry identity', () => {
  const c = fixture();
  const payload = c.woPayload({op:'create',web},{mode:'assign',target:'seat0',basis:'page',page:'notes/test.md',issue:'',method:''});
  assert.deepEqual(payload,{mode:'assign',to_pane_id:'w1:p2',dispatch:true,page:'notes/test.md'});
  const direct = c.woPayload({op:'create',web},{mode:'direct',reviewer:'seat0'});
  assert.equal(direct.reviewer, 'cap2:cap1');
  assert.equal(direct.to_pane_id, undefined);
  const back = c.woPayload({op:'return',order},{basis:'keep',issue:'',method:'',change:'',note:'复测'});
  assert.deepEqual(back,{action:'return',id:order.id,round:1,note:'复测'});
  assert.match(c.woFields(null,'create','</textarea><script>',web), /&lt;\/textarea&gt;&lt;script&gt;/);
});

test('polling preserves edits; stale round, failed poll and revoked grant disable writes', async () => {
  const c = fixture();
  c.woDraft = {web,order,op:'optimize'};
  c.$('wo-editor').innerHTML = '编辑中';
  c.api = async () => ({web, workorders:[structuredClone(order)]});
  await c.loadWorkorders();
  assert.equal(c.$('wo-save').disabled,false);
  c.api = async () => ({web,workorders:[{...order,round:2}]});
  await c.loadWorkorders();
  assert.equal(c.$('wo-save').disabled,true);
  c.api = async () => {throw new Error('offline');};
  await c.loadWorkorders();
  assert.equal(c.$('wo-save').disabled,true);
  c.api = async () => ({web:{},workorders:[order]});
  await c.loadWorkorders();
  assert.equal(c.$('wo-save').disabled,true);
  assert.equal(c.$('wo-editor').innerHTML,'编辑中');
});
