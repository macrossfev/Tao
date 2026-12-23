/* Seat-bound TaskHub. An open workbench never retargets a draft to a new seat. */
window.openTaskHub = function (pane, api, escapeText, onClose, displayName) {
  'use strict';
  if (!pane || document.getElementById('taskhub')) return;
  const esc = value => escapeText(value).replace(/"/g,'&quot;');
  const root = document.createElement('section');
  root.dataset.owner = pane.seat_key;
  root.dataset.pid = pane.pane_id;
  root.id = 'taskhub';
  root.setAttribute('aria-labelledby', 'hub-name');
  const url = '/api/panes/' + encodeURIComponent(pane.pane_id) + '/taskhub';
  const $ = sel => root.querySelector(sel);
  const button = (op, label, attr = '') => `<button type="button" data-op="${op}" ${attr}>${esc(label)}</button>`;
  const primary = 'class="hub-primary"';
  const area = (label, name, text, rows = 3) => `<label>${label}<textarea aria-label="${esc(label)}" rows="${rows}" name="${name}">${esc(text || '')}</textarea></label>`;
  const input = (label, name, text, more = '') => `<label>${label}<input name="${name}" value="${esc(text || '')}" ${more}></label>`;
  const wrap = html => `<div class="hub-line">${html}</div>`;
  const block = text => `<pre>${esc(text || '')}</pre>`;
  const field = name => $('[name="' + name + '"]').value.trim();
  const domains = ['公司','科研','开发','生活'];
  let state, id, project, busy = false, dirty = false, tab = '待办', full = false, editing = '';
  root.innerHTML = `<div class="hub-line hub-header"><h2 id="hub-name">TaskHub 任务台 · ${esc(displayName || pane.label)} 台账</h2>
    <span id="hub-time"></span>${button('tab','办结历史','data-tab="办结历史"')}${button('exit','回到对话')}</div>
    <div role="status" aria-live="polite"></div>
    <div id="hub-page"></div><datalist id="hub-domains">${domains.map(d => `<option>${d}</option>`).join('')}</datalist>`;
  document.querySelector('main').appendChild(root);
  const message = text => { $('[role=status]').textContent = text; };
  const discard = () => !dirty || confirm('当前编辑尚未保存，放弃这些修改？');
  root.close = () => { root.remove(); onClose(); };
  root.leave = () => { if (busy || !discard()) return false; root.close(); return true; };
  root.stats = () => {
    const box = document.getElementById('hub-stats');
    if (!state || !box || !root.isConnected) return;
    const tasks = state.tasks.filter(t => !t.closed);
    const values = [['总任务', tasks.length], ['待确认',tasks.filter(t => t.status === '待确认').length],
      ...domains.map(d => [d, tasks.filter(t => t.domain === d).length]), ['流水未归档',Object.keys(state.flow).length + ' 天']];
    const html = '<strong>任务统计</strong>' + values.map(([key,val]) => `<div>${key}<span>${val}</span></div>`).join('');
    if (box.innerHTML !== html) box.innerHTML = html;
  };
  const changes = new Set();
  root.oninput = e => {
    if (e.target.type === 'file') return;
    changes.add(e.target.name);
    dirty = true;
  };
  function protect(allowed) {
    if ([...changes].some(name => !allowed.includes(name))) throw Error('请先保存其他栏目的修改，再执行此操作。');
  }
  root.addEventListener('keydown', e => { e.stopPropagation(); if (e.key === 'Escape') root.leave(); });
  function list() {
    return state.tasks.filter(t => !!t.closed === (tab === '办结历史'));
  }
  function current() { return list().find(t => t.id === id); }
  function projectUrl() { return url + '/project?' + new URLSearchParams({tid:id, seat:state.seat}); }
  function link(group, name) {
    const href = projectUrl() + '&' + new URLSearchParams({group,name});
    return `<a href="${esc(href)}" download>${esc(name)}</a>`;
  }
  function projectFiles(t, locked) {
    if (!project) return '<p>工作夹不可用，请核对需求单和材料目录后刷新。</p>';
    const links = (key, title) => wrap(`<strong>${title} ${project[key].length}</strong>` + project[key].map(n => link(key,n)).join(''));
    const meta = `<p>${esc(project.path)}</p>` + wrap(link('readme','README.md')) + links('materials','材料') + links('results','成果');
    if (locked) return meta + `<details><summary>查看需求单</summary>${block(project.md)}</details>`;
    return `<h3>项目需求</h3>` + wrap(button('switch', full ? '只填目标' : '编辑完整单') +
      `<span>${project.pending ? project.pending + ' 项待澄清，答完后在行尾标 ✅' : '没有待澄清项'}</span>`) +
      area(full ? '完整需求单' : '任务目标', 'need', full ? project.md : project.goal, full ? 15 : 3) +
      wrap(button('need','保存需求') + '<label class="hub-pick">上传材料<input type="file" multiple aria-label="上传材料"></label>' +
        button('ready','需求已齐') + button('dispatch','派工给 ' + pane.label, primary)) + meta;
  }
  function detail(t) {
    if (!t) return '<p>选中一条记录查看详情。</p>';
    const locked = ['派送中','处理中','投递待核'].includes(t.status);
    let text = wrap(`<h3>${t.id}　${t.folder ? '项目' : '执行'}</h3><strong>${esc(t.status)}</strong>`);
    if (t.report) text += '<h3>席位回执</h3>' + block(t.report);
    if (t.closed) {
      return text + block(`${t.title}\n${t.closed} 办结　耗时：${t.hours ? t.hours + ' 小时' : '未填'}\n执行情况：${t.progress}\n备注：${t.note}\n复盘：${t.review}`) + (t.folder ? projectFiles(t,true) : '');
    }
    if (locked) {
      text += block(t.title) + '<p>回到对话核对进展。收到回执后刷新，转为待确认。</p>' + button('release','已核对，解除派工标记');
    } else {
      text += input('事项','title',t.title,'maxlength="250"') + wrap(input('领域','domain',t.domain,'list="hub-domains"') + input('截止','deadline',t.deadline,'placeholder="日期或节点"')) +
        area('执行情况','progress',t.progress,2) + wrap(button('edit','保存事项和进展') + button('finish','办结…') + button('remove','移出待办…'));
      text += '<section id="hub-finish" hidden>' + input('耗时（小时，可不填）','hours','','inputmode="decimal"') + area('复盘备注','review','',2) +
        wrap(button('complete', t.folder ? '确认办结并移交工作夹' : '确认办结并归档', primary) + button('cancel','取消')) + '</section>';
    }
    if (t.folder) text += projectFiles(t,locked);
    return text + '<details><summary>备注' + (t.note ? '（已记录）' : '') + '</summary>' + area('现有备注','note',t.note) + button('note','保存备注') + area('追加新内容','extra','',2) + button('append','带日期追加') + '</details>';
  }
  function drawTasks(page) {
    const tasks = list(), history = tab === '办结历史';
    let toolbar = '', rows = '';
    if (!history) {
      toolbar = `<form class="hub-line" id="hub-create"><select name="category" aria-label="新任务领域">${domains.map(d => `<option>${d}</option>`).join('')}</select>
        <select name="kind" aria-label="新任务类型"><option value="">自动识别</option><option value="P">项目 P</option><option value="D">执行 D</option></select>
        <input name="newTitle" aria-label="新任务" placeholder="新任务，回车添加" maxlength="250" required><button class="hub-primary">添加</button>${button('cleanup','整理待办')}${button('reload','刷新')}</form>`;
    }
    const plan = state.plan.split('\n').filter(Boolean);
    const days = Object.keys(state.flow);
    const fold = (key, label, summary, content, open) => {
      const prev = $('#' + key);
      return `<details id="${key}" ${(prev ? prev.open : open) ? 'open' : ''}><summary>${label}<small>${summary}</small></summary><div class="hub-body">${content}</div></details>`;
    };
    if (!history) {
      toolbar += fold('hub-plan','明日计划', plan.length + ' 条', area('每行一项','plan',state.plan,Math.max(2, Math.min(plan.length,7))) + button('plan','保存计划',primary), plan.length);
      toolbar += fold('hub-flow','流水',days.length + ' 天未归档　办结和执行情况自动记入当天',drawFlow(),days.length || editing);
    }
    for (const domain of new Set([...domains, ...tasks.map(t => t.domain)])) {
      const items = tasks.filter(t => t.domain === domain);
      if (history && !items.length) continue;
      if (!history) items.sort((a,b) => a.id[0].localeCompare(b.id[0]) || Number(b.id.slice(1)) - Number(a.id.slice(1)));
      else items.sort((a,b) => b.closed.localeCompare(a.closed));
      rows += `<section class="hub-group"><h3>${esc(domain)}<small>${items.length}</small></h3>`;
      if (!items.length) rows += '<p>（空）</p>';
      for (const t of items) {
        const locked = ['派送中','处理中','投递待核'].includes(t.status);
        const check = history ? '' : `<input type="checkbox" data-op="select" data-finish="1" data-id="${t.id}" aria-label="办结 ${t.id}" ${locked ? 'disabled' : ''}>`;
        const summary = [t.deadline && '截止 ' + t.deadline, t.status, t.counts && `材料 ${t.counts[0]} / 成果 ${t.counts[1]}`, t.fileError && '工作夹异常'].filter(Boolean).map(esc).join('　');
        rows += `<div class="hub-row">${check}<button type="button" data-op="select" data-id="${t.id}" aria-expanded="${t.id === id}"><small>${t.id}</small><span>${esc(t.title)}</span><small>${summary}</small></button></div>`;
        if (t.progress) rows += `<p class="hub-progress">执行情况：${esc(t.progress)}</p>`;
        if (t.id === id) rows += `<div id="hub-detail">${detail(t)}</div>`;
      }
      rows += '</section>';
    }
    page.innerHTML = toolbar + (rows || '<p>还没有办结事项。</p>');
    $('[aria-expanded=true][data-id]')?.scrollIntoView({block:'nearest'});
  }
  function drawFlow() {
    const days = Object.keys(state.flow).sort().reverse();
    return wrap('<input name="flow" aria-label="随手记" placeholder="随手记一笔…">' + button('flow','记入流水',primary)) +
      '<div class="hub-days">' + days.map(day => {
        const text = state.flow[day].join('\n');
        const attr = `data-day="${day}"`;
        return `<h3>${day}</h3>` + (editing === day ? area('本日流水','flowEdit',text,6) + wrap(button('saveFlow','保存本日',attr) + button('delFlow','移除本日…',attr)) : block(text) + wrap(button('editFlow','编辑',attr) + button('archive','预览归档',attr)));
      }).join('') + '</div>' + Object.keys(state.journal).sort().reverse().map(month => `<details><summary>月志 ${month}</summary>` + Object.entries(state.journal[month]).map(([day,lines]) => `<h3>${day}</h3>` + block(lines.join('\n'))).join('') + '</details>').join('');
  }
  async function draw() {
    const page = $('#hub-page');
    $('#hub-time').textContent = (state.updated ? '更新 ' + state.updated + '　' : '') + '共 ' + list().length + ' 项';
    root.stats();
    const history = tab === '办结历史';
    const toggle = $('.hub-header [data-op=tab]');
    toggle.dataset.tab = toggle.textContent = history ? '待办' : '办结历史';
    if (!current()) id = null;
    project = null;
    if (current()?.folder) {
      try { project = await api(projectUrl(),{cache:'no-store'}); }
      catch (_) { message('无法读取项目文件，请核对工作夹并刷新。'); }
    }
    drawTasks(page);
    dirty = false; changes.clear();
  }
  async function reload() {
    const next = await api(url,{cache:'no-store'});
    if (next.seat !== pane.seat_key) throw Error('席位已变化，请关闭台账后重开。');
    state = next;
    await draw();
  }
  async function post(op, data = {}, file) {
    const args = {seat:state.seat,rev:state.rev,id,op,...data};
    const type = file ? 'application/octet-stream' : 'application/json';
    return api(url + (file ? '?' + new URLSearchParams(args) : ''), {
      method:'POST', headers:{'X-Tao-TaskHub':'1','Content-Type':type}, body:file || JSON.stringify(args)
    });
  }
  async function run(fn) {
    if (busy) return;
    busy = true;
    root.setAttribute('aria-busy','true');
    $('#hub-page').inert = true;
    message('正在处理…');
    try {
      await fn();
      if ($('[role=status]').textContent === '正在处理…') message('');
    } catch (error) {
      let reason = error.message;
      try { reason = JSON.parse(reason).detail || reason; } catch (_) { /* network */ }
      message(reason || '操作失败，请刷新后重试');
    } finally {
      busy = false;
      root.removeAttribute('aria-busy');
      $('#hub-page').inert = false;
    }
  }
  async function act(op, el) {
    const day = el.dataset.day;
    if (op === 'exit') { if (discard()) root.close(); return; }
    if (['reload','tab','select','switch','editFlow'].includes(op)) {
      if (!discard()) return;
      if (op === 'reload') return reload();
      if (op === 'tab') { tab = el.dataset.tab; id = null; }
      if (op === 'select') id = !el.dataset.finish && el.dataset.id === id ? null : el.dataset.id;
      editing = op === 'editFlow' ? day : '';
      full = op === 'switch' && !full;
      await draw();
      if (id && el.dataset.finish) { $('#hub-finish').hidden = false; $('#hub-finish').scrollIntoView({block:'nearest'}); }
      return;
    }
    if (op === 'cleanup') {
      const issues = list().filter(q => q.fileError || q.status === '待确认' || (/^\d{4}-\d{2}-\d{2}/.test(q.deadline) && q.deadline.slice(0,10) < state.day));
      message(`需跟进 ${issues.length} 项：${issues.map(q => q.id).join('、') || '无'}。未归档流水 ${Object.keys(state.flow).length} 天。办结即归档。`);
      return;
    }
    if (op === 'finish' || op === 'cancel') {
      $('#hub-finish').hidden = op === 'cancel';
      if (op === 'finish') $('#hub-finish').scrollIntoView({block:'nearest'});
      return;
    }
    protect(({add:['newTitle','category','kind'], edit:['title','domain','deadline','progress'],
      append:['extra'], note:['note'], need:['need'], complete:['hours','review','progress'],
      flow:['flow'], plan:['plan'], saveFlow:['flowEdit'], delFlow:['flowEdit']})[op] || []);
    let data = {};
    switch (op) {
      case 'add': data = {title:field('newTitle'),domain:field('category'),kind:field('kind')}; break;
      case 'edit': data = {title:field('title'),domain:field('domain'),deadline:field('deadline'),progress:field('progress')}; break;
      case 'append': case 'note': data = {text:field(op === 'note' ? 'note' : 'extra'),append:op === 'append'}; op = 'note'; break;
      case 'need': data = {text:field('need'),original:project.md,full}; break;
      case 'dispatch': case 'ready':
        if (dirty) throw Error('请先保存页面上的修改。');
        if (op === 'dispatch' && !confirm(`把 ${id} 派给 ${pane.label}？席位会读取需求和材料，提交成果后由你验收。`)) return;
        data = {confirm:true}; break;
      case 'release': case 'remove':
        if (!confirm(op === 'release' ? '已核对席位不再处理此单？解除标记不会停止席位。' : `将 ${id} 移出待办？不计入办结，保留工作夹。`)) return;
        data = {confirm:true}; break;
      case 'complete': data = {hours:field('hours'),review:field('review'),progress:field('progress'),confirm:true}; break;
      case 'flow': case 'plan': data = {text:field(op)}; break;
      case 'saveFlow': case 'delFlow':
        if (op === 'delFlow' && !confirm('从流水移除 ' + day + ' 整天的内容？')) return;
        data = {day,text:op === 'delFlow' ? '' : field('flowEdit'),confirm:op === 'delFlow'}; op = 'editFlow'; break;
      case 'archive':
        if (!confirm(`将 ${day} 的以下流水归入 ${day.slice(0,7)} 月志？\n\n${state.flow[day].join('\n')}`)) return;
        data = {day}; break;
      default: return;
    }
    const result = await post(op,data);
    if (result.id) { id = result.id; full = false; }
    if (op === 'plan' || op === 'flow') id = null;
    if (op === 'add' && !result.id) { message(result.message); return; }
    editing = '';
    message(result.message || '已保存');
    await reload();
  }
  root.onclick = e => {
    const el = e.target.closest('[data-op]');
    if (el?.type === 'checkbox') e.preventDefault();
    if (el) run(() => act(el.dataset.op,el));
  };
  root.onsubmit = e => { e.preventDefault(); run(() => act('add',e.target)); };
  root.onchange = e => {
    if (e.target.type !== 'file' || !e.target.files.length) return;
    const files = Array.from(e.target.files);
    run(async () => {
      protect([]);
      if (field('need') !== (full ? project.md : project.goal).trim()) throw Error('先保存需求，再选择材料。');
      for (const file of files) {
        await post('upload',{name:file.name},file);
        state.rev++;
      }
      message(`已上传 ${files.length} 份材料`);
      await reload();
    });
  };
  run(reload);
};
