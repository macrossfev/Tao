/* tao v0.3 · 主交互逻辑。
   新增：三态视图（对话/对照分屏/终端实况）、战队树状导航＋同屏监工、
   Token 配额胶囊＋席位遥测（model/effort/上下文）、在线切换 model/effort、
   终端直接键入＋虚拟按键＋TrueColor＋智能滚屏、工单板＋一键派单、
   历史会话回看、多行输入＋斜杠补全＋Ctrl+K 命令面板、blocked/done 跨席提醒。 */
(function () {
  'use strict';
  /* UI-BASE-2 打回补做：提示条/历史条/网格空态是「应用每拍 innerHTML 重绘的骨架文案」，图标不靠引擎事后替换——
     渲染点直接出图标（icons.js 的 window.uiIcon 口子，同一套 SVG）；icons.js 不在时回退原表情（引擎那时也不存在）。 */
  function ticon(name, emo) {
    return window.uiIcon ? '<span class="t-icon">' + window.uiIcon(name) + '</span>' : emo;
  }

  var S = {
    packs: [], pack: null, packId: null,
    snapshot: null, paneId: null,
    view: 'chat', // chat | split | term | squad | footman-grid
    squadWs: null, // 同屏监工的 workspace_id
    activeWs: null, // 当前选中战队（workspace label）
    wsTab: 'captain', // captain | footman | squad | plain（Lab 等非战队）
    focusPid: null, // footman 班组内单兵聚焦的 pane_id（null=网格总览）
    termSource: 'recent', collapseBlank: true,
    ws: null, wsOk: false,
    current: null, outbox: Object.create(null), lastPush: 0, followChat: true,
    skills: null, skillFilter: { q: '', cat: '' },
    quota: null, quotaOpen: false,
    llm: null, llmOpen: false, llmNotifyClosed: false,
    workorders: [], woOpen: false,
    unread: {}, prevStatus: {}, notifyQueue: [],
    collapsed: {}, // workspace 折叠状态
    historyOpen: false, historyList: null, historyMode: null,
    termBuf: '', paletteOpen: false,
    models: ['glm-5.4[1m]', 'glm-5.3-flash[1m]', 'glm-4.7'],
    efforts: ['low', 'medium', 'high', 'max'],
    slashItems: [],
    fgLastFetch: 0, // footman 网格回显节流
    fgMode: {}, // v0.5.1 每格独立翻面模式（pid → 'chat' | 'tui'，默认 chat）
    feedTarget: null, // v0.5.1 群聊 @发送对象 pane_id（成员增删时保留）
    feedSig: null, // v0.5.1 群聊内容签名（仅变化时更新 DOM）
    feedLastFetch: 0 // 群聊拉取节流
  };

  function $(id) { return document.getElementById(id); }
  function esc(s) { return window.TAO_ANSI.escHtml(String(s == null ? '' : s)); }

  function toast(msg) {
    var t = $('toast');
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast._h);
    toast._h = setTimeout(function () { t.hidden = true; }, 3500);
  }

  var loginShown = false;
  var loginBusy = false;
  var booted = false;
  var authRequired = false; // v0.14：initAuth() 从 /api/auth/me 记下门禁开关
  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      if (r.status === 401) {
        // v0.14 补做 F1：401 只有「门禁开着且响应体是门禁的 {"detail":"unauthorized"}」
        // 才弹登录卡；其余业务 401（如保险箱口令不对→403 之外的历史接口）照旧抛错，
        // 由调用方出「解锁失败：口令不对」类提示，不再盖登录卡。
        if (authRequired) {
          return r.text().then(function (t) {
            var d = null;
            try { d = JSON.parse(t); } catch (e) { /* 非门禁响应体 */ }
            if (d && d.detail === 'unauthorized') showLogin();
            throw new Error(t.slice(0, 200));
          });
        }
      }
      if (!r.ok) return r.text().then(function (t) { throw new Error(t.slice(0, 200)); });
      return r.json();
    });
  }

  /* ---------------- v0.6 口令登录卡 ---------------- */

  function showLogin() {
    if (loginShown) return;
    loginShown = true;
    $('tao-start').querySelector('span').textContent = '请登录';
    var m = $('modal');
    m.innerHTML = '<div class="modal-card" style="width:min(400px,92vw)">' +
      '<h3>🔐 Tao 工作台</h3>' +
      '<p class="muted small">请输入管理员口令登录（口令在服务器 /run/tao.env，启动脚本只在终端打印一次）。</p>' +
      '<input type="password" id="login-pw" autocomplete="current-password" placeholder="口令" style="width:100%">' +
      '<div id="login-err" class="login-err" hidden></div>' +
      '<div class="modal-actions"><button id="login-go">登录</button></div></div>';
    m.hidden = false;
    var pw = $('login-pw');
    setTimeout(function () { pw.focus(); }, 60);
    function fail(msg) {
      var e = $('login-err');
      if (e) { e.textContent = msg; e.hidden = false; }
    }
    function submit() {
      if (loginBusy) return;
      loginBusy = true;
      fetch('/api/auth/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: pw.value })
      }).then(function (r) {
        loginBusy = false;
        if (r.ok) {
          loginShown = false;
          m.hidden = true; m.innerHTML = '';
          if (booted) location.reload();
          else boot();
          return;
        }
        return r.json().catch(function () { return {}; }).then(function (d) {
          fail((d && d.detail) || ('登录失败 ' + r.status));
        });
      }).catch(function () { loginBusy = false; fail('网络错误，稍后再试'); });
    }
    $('login-go').onclick = submit;
    pw.onkeydown = function (ev) {
      if (ev.isComposing || ev.key !== 'Enter') return; // 输入法组字态回车不误发
      ev.preventDefault();
      submit();
    };
  }

  function initAuth() {
    fetch('/api/auth/me', { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        authRequired = !!(d && d.auth_required); // v0.14：记门禁态供 api() 判 401
        if (d && d.auth_required && !d.logged_in) showLogin();
        else boot();
      })
      .catch(function () { boot(); });
  }
  function post(path, body) {
    return api(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
  }
  function patch(path, body) {
    return api(path, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
  }

  /* ---------------- 安全 Markdown ---------------- */

  function mdInline(s) {
    s = esc(s);
    // v0.15.2：{{vault:名字}} 代码渲染成徽章（只显示名字，绝不展开真值）
    s = s.replace(/\{\{vault:([A-Za-z0-9_]+)\}\}/g,
      '<span class="vault-badge" title="密钥代码：真值在保险箱里，取用走 vault resolve">🔒 vault:$1</span>');
    s = s.replace(/`([^`]+)`/g, '<code class="md-code">$1</code>');
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    return s;
  }

  function mdHtml(src) {
    var lines = String(src || '').split('\n');
    var out = [], inCode = false, codeBuf = [], listMode = null;
    function flushList() {
      if (listMode) { out.push('</' + listMode + '>'); listMode = null; }
    }
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (/^```/.test(ln)) {
        if (inCode) {
          out.push('<pre class="md-pre"><code>' + esc(codeBuf.join('\n')) + '</code></pre>');
          codeBuf = []; inCode = false;
        } else { flushList(); inCode = true; }
        continue;
      }
      if (inCode) { codeBuf.push(ln); continue; }
      var h = ln.match(/^(#{1,4})\s+(.*)$/);
      if (h) { flushList(); out.push('<div class="md-h md-h' + h[1].length + '">' + mdInline(h[2]) + '</div>'); continue; }
      var ul = ln.match(/^\s*[-*]\s+(.*)$/);
      var ol = ln.match(/^\s*\d+\.\s+(.*)$/);
      if (ul || ol) {
        var want = ul ? 'ul' : 'ol';
        if (listMode !== want) { flushList(); out.push('<' + want + ' class="md-list">'); listMode = want; }
        out.push('<li>' + mdInline((ul || ol)[1]) + '</li>');
        continue;
      }
      flushList();
      if (ln.trim() === '') out.push('<div class="md-sp"></div>');
      else out.push('<div class="md-p">' + mdInline(ln) + '</div>');
    }
    if (inCode) out.push('<pre class="md-pre"><code>' + esc(codeBuf.join('\n')) + '</code></pre>');
    flushList();
    return out.join('');
  }

  // Mode owns both the workspace layout and its palette. Old theme IDs never become a third option.
  var workbenches = {pro: 'tao-code', simple: 'tao-chat', multi: 'tao-multi'};
  // The persisted mode controls existing capabilities. The desktop selects navigation and working surface.
  function desktop() {
    if (S.ui && S.ui.mode === 'simple') return S.ui.theme === workbenches.multi ? 'multi' : 'simple';
    return 'pro';
  }
  function chooseDesktop(key) {
    S.ui.mode = key === 'pro' ? 'pro' : 'simple';
    S.ui.theme = workbenches[key];
  }
  function desktopPane(pid) {
    var target = paneById(pid);
    if (!target) return;
    if (typing && typing.pid !== pid) typing = null;
    if ($('taskhub') && !$('taskhub').leave()) return;
    if (desktop() === 'simple') S.tree.ws[target.ws_label] = true;
    selectPane(pid, null, true);
    setView(preferredView());
    if (S.view === 'term') $('term-ime').focus({preventScroll:true});
  }
  function deskButton(p, content) {
    return '<button type="button" data-desk-pid="' + esc(p.pane_id) + '" aria-current="' + (S.paneId === p.pane_id) + '" title="' + esc(p.ws_label + ' / ' + p.label) + '">' + content + '</button>';
  }
  function deskStatus(p) {
    return '<span class="desk-status"><span class="dot ' + statusClass(p.agent_status) + '"></span>' + esc(statusText(p.agent_status)) + '</span>';
  }
  function populateDesk(el, html) {
    if (el._deskMarkup === html && el.firstChild) return;
    var top = el.scrollTop;
    el.innerHTML = html; el._deskMarkup = html; el.scrollTop = top;
  }
  function codeNavigator(nav) {
    var spaces = S.snapshot.workspaces || [];
    var html = spaces.map(function (ws, i) {
      var panes = wsPanes(ws.label);
      return '<section class="code-space"><h3><span>' + (i + 1) + '</span>' + esc(ws.label) + '</h3>' + panes.map(function (p) {
        return deskButton(p, '<span class="code-name">' + esc(p.label) + '</span>' + deskStatus(p));
      }).join('') + '</section>';
    }).join('');
    populateDesk(nav, '<div class="code-space-head">工作空间<button id="new-ws-btn" type="button" aria-label="新建空间">+</button></div><div class="code-tree">' + (html || '暂无工作空间') + '</div><button type="button" data-desk-action="palette">命令面板 <kbd>Ctrl K</kbd></button>');
  }
  function taskProjects() {
    return (S.snapshot.workspaces || []).map(function (ws) {
      var lead = wsTreeLead(ws.label) || wsPanes(ws.label)[0];
      if (!lead || lead.role_type === 'shell' && !uiFeatOn('terminal')) return '';
      var open = treeOpenOf(S.tree.ws, ws.label, ws.label === curWsLabel());
      var rows = open ? seatConvRowsHtml(lead) : '';
      if (open && wsIsResident(ws.label)) rows = wsPanes(ws.label).map(function(p){return deskButton(p, esc(roleOf(p.label).display_name));}).join('');
      return '<section class="task-project"><div class="task-project-heading"><button type="button" class="task-disclose" data-ui-tw="ws:' + esc(ws.label) + '" aria-expanded="' + open + '" aria-label="展开或收起 ' + esc(ws.label) + '"><svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="m6 3 5 5-5 5" fill="none" stroke="currentColor" stroke-width="1.5"/></svg></button>' +
        deskButton(lead, '<svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true"><path d="M2 5h6l2 2h8v9H2Z" fill="none" stroke="currentColor" stroke-width="1.5"/></svg><span>' + esc(ws.label) + '</span>') + '</div>' +
        (open ? '<div class="task-rows">' + (rows || '<span class="task-empty">还没有任务记录</span>') + '</div>' : '') + '</section>';
    }).join('');
  }
  function taskNavHtml() {
    return '<div class="task-links"><button type="button" id="ui-conv-new"><svg viewBox="0 0 20 20" width="18" height="18" stroke="currentColor" fill="none" stroke-width="1.5" aria-hidden="true"><path d="M10 3H3v14h14v-7M8 12l1-4 6-6 3 3-6 6Z"/></svg>新对话</button><button type="button" data-desk-action="palette"><svg viewBox="0 0 20 20" width="18" height="18" stroke="currentColor" fill="none" stroke-width="1.5" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.75"/><path d="m13 13 5 5"/></svg>搜索与命令<kbd>Ctrl K</kbd></button><button type="button" data-desk-action="skills">技能</button></div>' +
      '<div class="project-head">项目<button type="button" id="new-ws-btn" aria-label="新建项目空间" title="新建项目空间">+</button></div><div id="ui-conv-list" aria-label="项目与任务">' + taskProjects();
  }
  function face(p, cls) {
    var u = avatarUrl(p) || avatarUrl({label:'solo1',agent_status:p.agent_status});
    return u ? '<img class="' + cls + '" src="' + esc(u) + '" alt="">' : '<span class="' + cls + '">' + esc((p.label || '?').slice(0,1)) + '</span>';
  }
  function ownsHub(p) { return p && (p.role_type === 'captain' || p.role_type === 'solo'); }
  function toggleHub() {
    if ($('taskhub')) return $('taskhub').leave();
    var p = currentPaneMeta();
    if (desktop() !== 'multi' || !ownsHub(p)) return;
    window.openTaskHub(p, api, esc, function(){ showSeatDirectory(currentPaneMeta(), true); }, roleOf(p.label).display_name);
  }
  function studioIcon(name) {
    var lines = {
      hub:'M5 4h14v17H5z M9 2h6v4H9z M8 11l2 2 5-5 M8 17h8',
      new:'M12 5H4v15h15v-8 M10 14l1-4 8-8 3 3-8 8z',
      history:'M3 11a9 9 0 1 1 2 7 M3 5v6h6 M12 7v5l4 2',
      terminal:'M3 4h18v16H3z M7 9l3 3-3 3 M13 15h4',
      files:'M3 6h7l2 2h9v12H3z M3 10h18',
      style:'M3 7h6m4 0h8M3 17h11m4 0h3M9 4h4v6H9zM14 14h4v6h-4z',
      panel:'M3 4h18v16H3z M15 4v16 M6 12h6m-3-3 3 3-3 3'
    };
    return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="'+lines[name]+'"/></svg>';
  }
  function profileMarkup(p) {
    var role = roleOf(p.label), character = speaker(p);
    var action = function (key, label) {
      return '<button type="button" data-desk-action="'+key+'">'+studioIcon(key)+label+'</button>';
    };
    var meta = [['空间',p.ws_label],['席位',p.label],['模型',p.model || '未设置'],['思考',p.effort || '默认']];
    return '<div class="agent-portrait">'+face(p,'agent-large')+'</div>' +
      '<div class="studio-identity"><h2>'+esc(role.display_name)+'</h2><span class="agent-state">'+deskStatus(p)+'</span></div>' +
      '<div class="character-name">'+esc(role.title || p.role_type)+'<span>'+esc(p.label)+'</span></div>' +
      (ownsHub(p) ? '<button class="hub-open" type="button" data-desk-action="taskhub">'+studioIcon('hub')+'<span>任务台</span><span>返回对话</span></button><div id="hub-stats"></div>' : '') +
      '<div class="studio-links">'+action('new','新对话')+action('history','历史会话')+action('terminal','独立终端')+'</div>' +
      (character ? '<div class="studio-voice"><p>'+esc(character.voice)+'</p>'+action('style','将风格写入草稿')+'</div>' : '') +
      '<details class="studio-spec"><summary>席位信息</summary><dl>'+meta.map(function(pair){return '<dt>'+pair[0]+'</dt><dd>'+esc(pair[1])+'</dd>';}).join('')+'</dl></details>';
  }
  function bridgeMode() {
    return desktop() === 'multi' && document.body.dataset.studio === 'standard';
  }
  function bridgePeople(current) {
    return S.snapshot.workspaces.map(function (ws) {
      var team = wsPanes(ws.label).slice().sort(byLabel);
      var resident = wsTypeOf(ws) === 'resident';
      var lead = resident ? (team.find(x=>x.pane_id === S.lastResident) || team[0]) : team.find(ownsHub);
      if (!lead) return '';
      var role = roleOf(lead.label), isTeam = lead.role_type === 'captain';
      var title = resident ? '常驻服务' : role.display_name;
      var hint = resident ? '维护、桌面与知识库' : isTeam ? '队长 · ' + wsFootmen(ws.label).length + ' 位执行成员' : '独立工作';
      var active = !!current && current.ws_label === ws.label;
      return '<button type="button" data-desk-pid="' + esc(lead.pane_id) + '" aria-current="'+active+'" title="'+esc(ws.label)+'">' +
        (resident ? studioIcon('files') : face(lead,'crew-face')) + '<span class="crew-person"><strong>'+esc(title)+'</strong><small>'+esc(hint)+'</small></span>' +
        (resident ? '' : '<span class="crew-code">'+esc(lead.label)+'</span>') + '</button>';
    }).join('');
  }
  function bridgePortrait(p) {
    var r = roleOf(p.label), c = speaker(p);
    var job = {captain:'队长',solo:'独立成员',resident:'常驻服务',footman:'执行成员'}[p.role_type] || p.role_type;
    var work = ownsHub(p) ? '<button type="button" class="hub-open" data-desk-action="taskhub">'+studioIcon('hub')+
      '<span>任务台<small>建任务、查进度和成果</small></span><span>返回对话</span></button><div id="hub-stats"></div>' : '';
    return '<div class="crew-art"><div class="crew-orbit" aria-hidden="true"></div>'+face(p,'crew-portrait')+
      '<div class="crew-sign"><div class="crew-status">'+deskStatus(p)+'</div><h2>'+esc(r.display_name)+'</h2><p>'+esc(job)+'　'+esc(p.label)+'</p></div></div>'+work;
  }
  function bridgeTitle(p) {
    var bar = $('bridge-title');
    if (!bridgeMode() || !p) { bar.hidden = true; return; }
    bar.hidden = false;
    var group = S.view === 'squad', r = roleOf(p.label), c = speaker(p);
    var title = group ? '全队同屏' : esc(r.display_name);
    var hint = group ? '查看派工和回复，选择成员就能发消息' : ({captain:'交给队长安排，或切到执行成员直接沟通',solo:'独立处理你的任务',footman:'直接发给这位执行成员',resident:'常驻服务'})[p.role_type] || esc(p.label);
    function action(key, text) {return '<button type="button" data-desk-action="'+key+'">'+studioIcon(key)+text+'</button>';}
    var html = '<div class="bridge-heading"><h2>'+title+'</h2><p>'+hint+'</p></div>' +
      (group ? '' : action('history','历史会话') + action('new','新对话')) +
      '<details class="bridge-more"><summary>更多</summary><div><strong>'+esc(p.label)+'</strong><p>'+esc(p.model || '未设置模型')+' / '+esc(p.effort || '默认')+'</p>' +
      (c && !group ? '<p>'+esc(c.voice)+'</p>'+action('style','将风格写入草稿') : '')+action('terminal','独立终端')+'</div></details>';
    populateDesk(bar,html);
    var target = $('bridge-target');
    target.textContent = '发给 ' + r.display_name + '（' + p.label + '）';
  }
  function studioLayout(pack) {
    var main = document.querySelector('main'), l = pack.suite.layout;
    var show = l.workspace !== 'hidden' && (bridgeMode() ? !!S.showBridgeFiles : !S.hideDirectory);
    var panels = [['profile',l.profile,l.profileWidth], ['workspace',show ? l.workspace : 'hidden',l.workspaceWidth]];
    var cols = [['rail','',l.rail]].concat(panels.filter(x=>x[1]==='left'),[['stage','',0]],panels.filter(x=>x[1]==='right'));
    main.style.gridTemplateAreas = '"'+cols.map(x=>x[0]).join(' ')+'"';
    main.style.gridTemplateColumns = cols.map(x=>x[2]?'min('+x[2]+'px,'+(x[0]==='rail'?'9':'21')+'vw)':'minmax(0,1fr)').join(' ');
    document.body.dataset.workspace = show ? l.workspace : 'hidden';
    var btn = $('studio-files');
    btn.hidden = l.workspace === 'hidden';
    btn.setAttribute('aria-expanded',String(show));
    btn.title = show ? '收起工作目录' : '展开工作目录';
    btn.innerHTML = studioIcon('panel') + (show ? '收起目录' : '工作目录');
  }
  function studioByline(p,m) {
    if (desktop() !== 'multi' || !p || document.body.dataset.dialogue === 'plain') return '';
    var time = (m.ts_text || '').match(/\b\d\d:\d\d(?::\d\d)?\b/);
    return '<div class="studio-byline"><strong>'+esc(roleOf(p.label).display_name)+'</strong>'+(time ? '<time>'+time[0]+'</time>' : '')+'</div>';
  }
  function multiNavigator(nav) {
    var p = currentPaneMeta();
    var hub = $('taskhub');
    if (hub && (!ownsHub(p) || p.seat_key !== hub.dataset.owner || p.pane_id !== hub.dataset.pid)) hub.close();
    $('hub-fallback').hidden = !ownsHub(p);
    if (p && p.role_type === 'resident') S.lastResident = p.pane_id;
    bridgeTitle(p);
    if (bridgeMode()) {
      populateDesk(nav, '<div class="crew-label">切换成员</div><div class="agent-list">'+bridgePeople(p)+'</div><button type="button" id="new-ws-btn" aria-label="新建空间">＋ 新建空间</button>');
    } else populateDesk(nav, '<div class="agent-list">' + multiRail(p) + '</div><button type="button" id="new-ws-btn" aria-label="新建空间">+</button>');
    showSeatDirectory(p, false);
    if (!p) { $('agent-info').replaceChildren(); return; }
    var expanded = $('agent-info').querySelector('.studio-spec[open]');
    populateDesk($('agent-info'), bridgeMode() ? bridgePortrait(p) : profileMarkup(p));
    if (!bridgeMode() && expanded && $('agent-info').dataset.pid === p.pane_id) $('agent-info').querySelector('.studio-spec').open = true;
    $('agent-info').dataset.pid = p.pane_id;
    if ($('taskhub')) $('taskhub').stats();
  }
  // Only fetch expanded folders. A delayed response must never replace another seat's tree.
  var folderView = { identity: '', revision: 0 };
  function showSeatDirectory(p, force) {
    var key = p ? JSON.stringify([p.pane_id, p.cwd, p.label]) : 'empty';
    if (!force && key === folderView.identity) return;
    folderView.identity = key;
    var revision = ++folderView.revision;
    var root = $('workspace-activity');
    $('workspace-seat').textContent = p ? p.label : '未选择席位';
    $('workspace-path').textContent = p && p.cwd || '工作目录不可用';
    root.replaceChildren();
    if (!p || !p.cwd) return;
    function loadFolder(el, path) {
      el.textContent = '正在读取…';
      api('/api/panes/' + encodeURIComponent(p.pane_id) + '/directory?path=' + encodeURIComponent(path), {cache:'no-store'}).then(function(data) {
        if (folderView.revision !== revision) return;
        if (data.pane_id !== p.pane_id || data.cwd !== p.cwd.replace(/\/+$/, '')) throw Error('目录已变化');
        el.textContent = data.entries.length ? '' : '暂无可显示的文件';
        data.entries.forEach(function(entry) {
          if (entry.directory) {
            var folder = document.createElement('details'), label = document.createElement('summary'), branch = document.createElement('div');
            label.textContent = entry.name;
            folder.append(label,branch); el.appendChild(folder);
            folder.ontoggle = function(){
              if (folder.open && !branch.hasChildNodes()) loadFolder(branch, path ? path + '/' + entry.name : entry.name);
            };
          } else {
            var file = document.createElement('div'); file.className = 'seat-file';
            file.textContent = entry.name; el.appendChild(file);
          }
        });
        if (data.truncated) el.append('仅显示前 500 项');
      }).catch(function(){ if (folderView.revision === revision) el.textContent = '无法读取目录，请刷新重试'; });
    }
    loadFolder(root, '');
  }
  function multiRail(p) {
    return S.snapshot.workspaces.map(function(ws){
      var seats = wsPanes(ws.label).sort(byLabel);
      if (wsTypeOf(ws) === 'resident') {
        if (!seats.length) return '';
        var selected = p && p.ws_label === ws.label;
        var target = seats.find(function(a){return a.pane_id === S.lastResident;}) || seats[0];
        return '<button type="button" data-desk-pid="' + esc(target.pane_id) + '" aria-current="' + !!selected + '" title="常驻文件夹" aria-label="常驻文件夹"><svg aria-hidden="true" width="44" height="44" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 13a3 3 0 0 1 3-3h11l5 5h16a3 3 0 0 1 3 3v18a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3Z"/><path d="M5 21h38"/></svg><span>常驻</span></button>';
      }
      return seats.filter(function(a){return a.role_type === 'captain' || a.role_type === 'solo';}).map(function(a){
        var btn = deskButton(a, face(a,'agent-mini') + '<span>' + esc(a.label) + '</span><i class="dot ' + statusClass(a.agent_status) + '"></i>');
        if (p && p.role_type === 'footman' && p.ws_label === a.ws_label) btn = btn.replace('aria-current="false"','aria-current="true"');
        return btn;
      }).join('');
    }).join('');
  }
  var mirror = { pid:null, timer:null, serial:0 };
  function stopMirror() {
    clearInterval(mirror.timer); mirror.timer = null; mirror.pid = null; mirror.serial++;
    $('terminal-peer').hidden = true; $('peer-output').textContent = '';
    $('peer-toggle').setAttribute('aria-expanded','false');
  }
  function startMirror(pid) {
    var other = paneById(pid);
    if (!other || pid === S.paneId || S.view !== 'term' || desktop() !== 'pro') return stopMirror();
    stopMirror(); mirror.pid = pid;
    var seq = mirror.serial, busy = false, out = $('peer-output');
    $('terminal-peer').hidden = false; $('peer-toggle').setAttribute('aria-expanded','true');
    $('peer-label').textContent = other.ws_label + ' / ' + other.label;
    out.textContent = '正在连接终端…';
    function update() {
      if (busy || document.hidden || seq !== mirror.serial) return;
      busy = true;
      api('/api/panes/' + encodeURIComponent(pid) + '/read?lines=120&source=visible').then(function(d){
        if (seq !== mirror.serial) return;
        var follow = isPinned(out);
        out.innerHTML = (d.raw_ansi ? termRows(d).join('\n') : '') || '等待输出';
        if (follow) out.scrollTop = out.scrollHeight;
      }).catch(function(){ if (seq === mirror.serial) out.textContent = '终端暂时断开，正在重连…'; }).finally(function(){busy=false;});
    }
    update(); mirror.timer = setInterval(update,2500);
  }
  function syncDesktop() {
    if (!S.snapshot || document.body.hasAttribute('data-term-win')) return;
    var p = currentPaneMeta(), key = desktop();
    if (key === 'pro') {
      $('terminal-title').textContent = p ? p.ws_label + ' / ' + p.label : '未选择终端';
      var peers = S.snapshot.panes.filter(function(q){return q.pane_id !== S.paneId;});
      var select = $('peer-pick'), prev = select.value;
      var opts = peers.map(function(q){return '<option value="' + esc(q.pane_id) + '">' + esc(q.ws_label + ' / ' + q.label) + '</option>';}).join('');
      if (select._opts !== opts) { select.innerHTML = opts; select._opts = opts; if (peers.some(function(q){return q.pane_id === prev;})) select.value = prev; }
      if (mirror.pid && !peers.some(function(q){return q.pane_id === mirror.pid;})) stopMirror();
      $('peer-toggle').disabled = !peers.length; select.disabled = !peers.length;
    } else if (key === 'simple') {
      var live = p && seatConvsOf(p).find(function(c){return c.state === 'current';});
      $('task-heading').textContent = (S.conv.open && S.conv.open.title) || (live && live.title) || '新对话';
      $('task-project').textContent = p ? p.ws_label : '';
    }
  }
  function bindDesktops() {
    $('multi-shortcuts').onclick = function (event) {
      var button = event.target.closest('[data-shortcut]');
      if (button) $(button.dataset.shortcut).click();
    };
    document.addEventListener('click',function(e){
      var menu = document.querySelector('.bridge-more[open]');
      if (menu && !menu.contains(e.target)) menu.open=false;
    });
    $('peer-toggle').onclick = function () { if (mirror.pid) stopMirror(); else startMirror($('peer-pick').value); };
    $('peer-pick').onchange = function () { if (mirror.pid) startMirror(this.value); };
    $('peer-swap').onclick = function () {
      var old = S.paneId, next = mirror.pid;
      if (!next || !paneById(next)) return stopMirror();
      stopMirror(); desktopPane(next); $('peer-pick').value = old; startMirror(old);
    };
    $('peer-close').onclick = stopMirror;
    document.querySelector('main').addEventListener('click', function (e) {
      var menu = e.target.closest('.bridge-more');
      if (menu && e.target.closest('button')) menu.open = false;
      var hit = e.target.closest('[data-desk-pid]');
      if (hit) { desktopPane(hit.dataset.deskPid); return; }
      var btn = e.target.closest('[data-desk-action]'); if (!btn) return;
      var actions = {taskhub:toggleHub, style:useReplyStyle, inspector:function(){
        if (desktop() !== 'multi' || !S.pack.suite) return;
        var stream = S.view === 'squad' ? $('feed-stream') : $('chat-stream');
        var bottom = isPinned(stream);
        if (bridgeMode()) S.showBridgeFiles = !S.showBridgeFiles; else S.hideDirectory = !S.hideDirectory;
        studioLayout(S.pack);
        if (bottom) stream.scrollTop = stream.scrollHeight;
      },
        voice:useReplyStyle, palette:openPalette, history:function(){ $('hist-btn').click(); }, new:convNew, terminal:openTermWindow,
        files:function(){ $('mount-btn').click(); }, versions:function(){ $('git-log-btn').click(); }, skills:function(){ $('skills-btn').click(); },
        refresh:function(){ showSeatDirectory(currentPaneMeta(), true); }, context:function(){ setView(S.view === 'chat' ? 'term' : 'chat'); }};
      if (actions[btn.dataset.deskAction]) actions[btn.dataset.deskAction]();
    });
  }

  // A suite may change presentation, never seat identities, permissions, or system instructions.
  var standardMulti, customMulti, portraitUrls = [];
  function suiteStore(op, value) {
    return new Promise(function(resolve,reject) {
      var req = indexedDB.open('tao.desktop.suites',1);
      req.onupgradeneeded = function(){ req.result.createObjectStore('packs'); };
      req.onerror = function(){ reject(req.error); };
      req.onsuccess = function(){
        var db=req.result, tx=db.transaction('packs',op==='get'?'readonly':'readwrite'), store=tx.objectStore('packs');
        var r=op==='get'?store.get('current'):store.put(value,'current');
        tx.oncomplete=function(){db.close();resolve(r.result);};
        tx.onabort=function(){db.close();reject(tx.error);};
      };
    });
  }
  function buildLocalPack(text) {
    var m=window.TaoSuite.parse(text), urls=[];
    var pack=window.TaoSuite.materialize(m,standardMulti,function(id,e,data){
      var bytes=Uint8Array.from(atob(data),function(c){return c.charCodeAt(0);});
      var url=URL.createObjectURL(new Blob([bytes],{type:'image/png'}));urls.push(url);return url;
    });
    return {pack:pack,urls:urls};
  }
  function selectLocalPack(local) {
    var previous=portraitUrls; portraitUrls=local?local.urls:[];customMulti=local && local.pack;
    S.packById[workbenches.multi]=customMulti || standardMulti;
    if (S.packs) S.packs=S.packs.map(function(p){return p.id===workbenches.multi?S.packById[p.id]:p;});
    previous.forEach(function(u){URL.revokeObjectURL(u);});
  }
  async function loadLocalPack() {
    standardMulti=S.packById[workbenches.multi];
    try {
      await import('/packs/multi-format.js?v=1');
      var text=await suiteStore('get');
      if (text) selectLocalPack(buildLocalPack(text));
    } catch(e) { toast('本地套包不可用，已使用内置多元包'); }
  }
  async function installLocalPack(file) {
    if(S._installing || S._uiModeSaving || !S.ui) return;
    var next=null, err=$('suite-result'); S._installing=true;
    try {
      if(file) {
        if(file.size>32*1024*1024) throw Error('套包不能超过 32 MiB');
        err.textContent='正在读取人物和表情…';
        var text=await file.text();next=buildLocalPack(text);
        for(var url of next.urls){var img=new Image();img.src=url;await img.decode();}
        await suiteStore('put',text);
      } else await suiteStore('put',null);
      selectLocalPack(next); next=null;
      if(desktop()==='multi') {applyUi();renderStageBar();renderChat(true);renderUiLook();}
      else setUiMode('multi',null);
      toast('已载入「'+S.packById[workbenches.multi].suite.name+'」');
    } catch(e) {
      if(next)next.urls.forEach(function(u){URL.revokeObjectURL(u);});
      err.textContent='导入失败，原包保留。'+e.message;
    } finally { S._installing=false; }
  }
  function suiteSettings() {
    var suite=S.packById[workbenches.multi].suite;
    if(!suite) return '';
    return '<section class="suite-settings"><h3>多元台套包</h3><strong>'+esc(suite.name)+'</strong> <span>'+esc(suite.version)+' · '+Object.keys(suite.characters).length+' 位人物</span>'+
      '<p>套包包含布局、配色、对话样式和人物表情。导入只对当前浏览器生效。</p>'+
      '<input hidden type="file" id="suite-file" accept=".taopack"><button type="button" class="ui-btn sec" id="suite-import">导入套包…</button>'+
      (customMulti?' <button type="button" class="ui-btn sec" id="suite-default">用回内置包</button>':'')+
      '<div id="suite-result" role="status"></div></section>';
  }
  function applySuite(pack,active) {
    var main=document.querySelector('main'), body=document.body;
    if(!active || !pack.suite) {
      main.style.removeProperty('grid-template-areas');main.style.removeProperty('grid-template-columns');
      delete body.dataset.studio;delete body.dataset.dialogue;delete body.dataset.profile;delete body.dataset.workspace;delete body.dataset.scheme;return;
    }
    var l=pack.suite.layout,d=pack.suite.dialogue;
    body.style.setProperty('--suite-user',JSON.stringify(d.userLabel));
    body.dataset.studio = customMulti ? 'custom' : 'standard';
    body.dataset.profile=l.profile;body.dataset.dialogue=d.style;body.dataset.scheme=l.scheme;
    studioLayout(pack);
    body.style.setProperty('--dialogue-avatar',d.avatarSize+'px');body.style.setProperty('--dialogue-gap',d.gap+'px');body.style.setProperty('--dialogue-size',d.fontSize+'px');
  }
  function speaker(p) {
    if(!p || desktop()!=='multi' || !S.pack || !S.pack.suite) return null;
    var r=S.pack.roles[roleKeyOf(p.label)] || S.pack.roles.solo1;
    return S.pack.suite.characters[r.character];
  }
  function messagePortrait(p,text) {
    var c=speaker(p);
    if(!c || !window.TaoSuite) return avatarHtml(p,'sm');
    var e=window.TaoSuite.emotion(S.pack.suite,text);
    return '<img class="avatar sm" data-emotion="'+esc(e)+'" src="'+esc(stableFaceUrl(p.label,e)||uiAvatarUrl(p.label)||c.faces[e])+'" alt="'+esc(c.name)+'">';
  }
  function useReplyStyle() {
    var c=speaker(currentPaneMeta()),inp=$('prompt-input');
    if(!c || inp.disabled || $('composer').hidden) return;
    var instruction='回复风格：'+c.voice;
    if(!inp.value.includes(instruction)) inp.value+=(inp.value?'\n':'')+instruction+'\n';
    autoGrow(inp);inp.focus();
  }

  function loadWorkbenches() {
    return Promise.all(Object.values(workbenches).map(function (id) {
      return api('/api/packs/' + id).then(function (pack) {
        if (pack.id !== id || (pack._validation_errors || []).length) throw Error('无法加载工作台：' + id);
        S.packById[id] = pack;
        return pack;
      });
    })).then(function (packs) { S.packs = packs; return loadLocalPack(); });
  }
  function applyWorkbench(mode) {
    var id = workbenches[mode], pack = S.packById[id];
    if (!pack) return;
    var last = document.body.dataset.desk;
    if (mode !== 'multi' && $('taskhub')) $('taskhub').close();
    document.body.dataset.desk = mode;
    if (last !== mode) {
      stopMirror();
      folderView.identity = ''; folderView.revision++;
    }
    S.pack = pack; S.packId = id;
    applySuite(pack, mode === 'multi');
    if (S.ui) S.ui.theme = id;
    var root = document.documentElement;
    Object.keys(pack.theme).forEach(function (k) { root.style.setProperty(k, pack.theme[k]); });
    document.querySelector('meta[name="theme-color"]').content = pack.theme['--bg'];
    document.title = 'Tao · ' + pack.name;
    $('greeting').textContent = pack.name;
    $('work-tools').setAttribute('aria-expanded', 'false');
    document.body.removeAttribute('data-tools');
    renderQuick();
  }
  function preferredView() {
    var p = currentPaneMeta();
    if (S.conv.open || S.historyMode) return 'chat';
    if (p && p.role_type === 'shell') return 'term';
    return desktop() === 'pro' ? 'term' : 'chat';
  }
  /* ---------------- 角色/状态 ---------------- */

  function roleKeyOf(label) {
    if (!label) return '';
    if (S.pack && S.pack.roles && S.pack.roles[label]) return label;
    if (/^footman/i.test(label)) return 'footman';
    if (/^solo/i.test(label)) return 'solo1';
    if (/^cap/i.test(label)) return 'cap1';
    return label;
  }
  function roleOf(label) {
    var k = roleKeyOf(label);
    if (S.pack && S.pack.roles && S.pack.roles[k]) return S.pack.roles[k];
    return { display_name: label || 'Pane', title: '', avatars: null };
  }
  function statusText(st) {
    if (S.pack && S.pack.status_text && S.pack.status_text[st]) return S.pack.status_text[st];
    return st || 'unknown';
  }
  function statusClass(st) {
    return { idle: 'st-idle', working: 'st-working', blocked: 'st-blocked', done: 'st-done', unknown: 'st-unknown' }[st] || 'st-unknown';
  }
  function avatarUrl(p) {
    var r = roleOf(p.label);
    var st = p.agent_status || 'idle';
    if (r.avatars) return r.avatars[st] || r.avatars.idle || '';
    return '';
  }
  function avatarHtml(p, cls) {
    var u = avatarUrl(p);
    if (!u) return '<span class="avatar ' + (cls || '') + '"></span>';
    return '<img class="avatar ' + (cls || '') + '" src="' + esc(u) + '" alt="" onerror="this.style.visibility=\'hidden\'">';
  }
  function roleBadge(p) {
    var rt = p.role_type || '';
    if (rt === 'captain') return '<span class="role-badge rb-captain">👑 队长</span>';
    if (rt === 'footman') return '<span class="role-badge rb-footman">🛠 footman</span>';
    if (rt === 'shell') return '<span class="role-badge rb-shell">⌨ shell</span>';
    return '';
  }

  /* ---------------- 跨席提醒（blocked/done） ---------------- */

  function checkNotifications(snap) {
    (snap.panes || []).forEach(function (p) {
      var st = p.agent_status || 'unknown';
      var prev = S.prevStatus[p.pane_id];
      if (prev && prev !== st && (st === 'blocked' || st === 'done')) {
        if (p.pane_id !== S.paneId) {
          S.unread[p.pane_id] = st;
          S.notifyQueue.push({
            pane_id: p.pane_id, label: p.label, ws: p.ws_label, st: st,
            text: (st === 'blocked' ? '⏸ ' : '✅ ') + (p.ws_label || '') + '/' + p.label +
                  ' ' + (st === 'blocked' ? '等待确认（blocked）' : '已完工（done）')
          });
          renderNotify();
        }
      }
      S.prevStatus[p.pane_id] = st;
    });
  }

  function renderNotify() {
    var bar = $('notify-bar');
    if (!S.notifyQueue.length) { bar.hidden = true; bar.innerHTML = ''; return; }
    var n = S.notifyQueue[S.notifyQueue.length - 1];
    bar.hidden = false;
    bar.innerHTML = '<span class="notify-text">' + esc(n.text) + '</span>' +
      '<button class="notify-go" data-pid="' + esc(n.pane_id) + '">前往 →</button>' +
      '<button class="notify-x" title="关闭">✕</button>';
    bar.querySelector('.notify-go').onclick = function () {
      selectPane(n.pane_id); dismissNotify();
    };
    bar.querySelector('.notify-x').onclick = dismissNotify;
  }
  function dismissNotify() {
    S.notifyQueue.pop();
    renderNotify();
  }

  /* ---------------- 快照与树状导航 ---------------- */

  function setSnapshot(snap) {
    S.snapshot = snap;
    checkNotifications(snap);
    renderTree(); renderWsTabs(); renderStageBar(); renderFeed();
    if (S.view === 'footman-grid') renderFootmanGrid();
  }

  function wsPanes(wsLabel) {
    return (S.snapshot ? S.snapshot.panes : []).filter(function (p) { return p.ws_label === wsLabel; });
  }
  function wsOfLabel(wsLabel) {
    return (S.snapshot ? S.snapshot.workspaces : []).find(function (w) { return w.label === wsLabel; }) || null;
  }
  /* v0.4 空间模式：team | solo | resident | shell（norm_snapshot 已透传，缺失回落 team） */
  function wsTypeOf(w) {
    return (w && w.ws_type) || 'team';
  }
  function byLabel(a, b) {
    return String(a.label || '').localeCompare(String(b.label || ''), undefined, { numeric: true });
  }
  /* 本战队 footmen：统一按 label 自然序（footman1→2→3），胶囊/Tab/子条/网格共用 */
  function wsFootmen(wsLabel) {
    return wsPanes(wsLabel)
      .filter(function (p) { return p.role_type === 'footman'; })
      .sort(byLabel);
  }
  /* v0.4 网格席位集：team=footmen；resident=全部平级常驻席（自然序） */
  function gridSeats(wsLabel) {
    var ws = wsOfLabel(wsLabel);
    if (ws && wsTypeOf(ws) === 'resident') return wsPanes(wsLabel).slice().sort(byLabel);
    return wsFootmen(wsLabel);
  }
  function wsAggregate(wsLabel) {
    var ps = wsPanes(wsLabel);
    if (!ps.length) return 'unknown';
    var order = ['working', 'blocked', 'idle', 'done', 'unknown'];
    for (var i = 0; i < order.length; i++) {
      if (ps.some(function (p) { return p.agent_status === order[i]; })) return order[i];
    }
    return 'unknown';
  }

  function microBar(p) {
    var pct = p.context_pct;
    var ctx = p.context_tokens;
    if (!ctx) return '<span class="micro muted">—</span>';
    var warn = pct > 70 ? ' ctx-warn' : '';
    return '<span class="micro' + warn + '" title="上下文 ' + ctx + ' / ' + (p.context_limit || '?') + ' tok">' +
      '<span class="micro-bar"><span class="micro-fill" style="width:' + Math.min(100, pct || 0) + '%"></span></span>' +
      Math.round(pct || 0) + '%</span>';
  }

  /* v0.3.1 兵力胶囊：🛠 ×N ＋每兵迷你状态点（blocked 红 / 未读 done 绿） */
  function troopPillHtml(w, footmen) {
    if (!footmen.length) return '';
    var blocked = footmen.filter(function (f) { return f.agent_status === 'blocked'; });
    var unreadDone = footmen.filter(function (f) { return f.agent_status === 'done' && S.unread[f.pane_id]; });
    var dots = footmen.map(function (f) {
      var cls = statusClass(f.agent_status);
      if (S.unread[f.pane_id]) cls += ' md-unread';
      return '<span class="mini-dot ' + cls + '" title="' + esc(f.label + ' · ' + statusText(f.agent_status)) + '"></span>';
    }).join('');
    var warn = blocked.length ? '<span class="pill-warn">⚠ ' + blocked.length + '待确认</span>' : '';
    var green = (!blocked.length && unreadDone.length) ? '<span class="pill-done"></span>' : '';
    return '<span class="troop-pill' + (blocked.length ? ' pill-hot' : '') +
      '" data-pill="' + esc(w.label) + '" title="footman 班组（' + footmen.length + ' 兵）· 点击进入 2 列网格">' +
      '🛠 ×' + footmen.length + ' ' + dots + warn + green + '</span>';
  }

  /* v0.4 左侧空间栏：按 group 两段渲染（上段「业务与专席」/下段「常驻与工具」），
     按模式差异化卡片（team=队长卡＋兵力胶囊 / solo=🔧 独狼卡 / resident=1 张合集卡 / shell=⌨ 终端卡），
     依旧零 footman 卡片 */
  function wsCardHtml(w) {
    var wl = w.label;
    var ps = wsPanes(wl);
    var t = wsTypeOf(w);
    var active = (S.activeWs === wl) ? ' active' : '';
    var head;
    if (t === 'team') {
      var cap = ps.find(function (p) { return p.role_type === 'captain'; }) || null;
      if (cap) {
        head = avatarHtml(cap) +
          '<span class="meta"><span class="name">👑 ' + esc(roleOf(cap.label).display_name) + '</span>' +
          '<span class="sub"><span class="dot ' + statusClass(cap.agent_status) + '"></span>' +
          '<span class="model-mini">' + esc((cap.model || '—').replace('[1m]', '')) +
          ' · ' + esc(cap.effort || '—') + '</span>' + microBar(cap) + '</span></span>';
      } else {
        head = '<span class="meta"><span class="name">' + esc(wl) + '</span></span>';
      }
      return '<div class="team-card' + active + '" data-team="' + esc(wl) + '"' +
        ' data-wsid="' + esc(w.workspace_id) + '" data-hascap="' + (cap ? '1' : '0') + '">' +
        head + troopPillHtml(w, wsFootmen(wl)) + '</div>';
    }
    if (t === 'solo') {
      var s0 = ps[0];
      head = s0 ? avatarHtml(s0) +
        '<span class="meta"><span class="name">🔧 ' + esc(s0.label) +
        (ps.length > 1 ? ' <span class="ws-n">×' + ps.length + '</span>' : '') + '</span>' +
        '<span class="sub"><span class="dot ' + statusClass(s0.agent_status) + '"></span>' +
        '<span class="model-mini">' + esc((s0.model || '—').replace('[1m]', '')) +
        ' · ' + esc(s0.effort || '—') + '</span></span></span>' :
        '<span class="meta"><span class="name">' + esc(wl) + '</span></span>';
      return '<div class="team-card solo-card' + active + '" data-team="' + esc(wl) + '"' +
        ' data-wsid="' + esc(w.workspace_id) + '" data-hascap="0">' + head + '</div>';
    }
    if (t === 'resident') {
      var dots = ps.map(function (p) {
        return '<span class="mini-dot ' + statusClass(p.agent_status) + '"></span>';
      }).join('');
      head = '<span class="meta"><span class="name">🏠 ' +
        (wl === 'Resident' ? '常驻服务' : esc(wl)) + ' <span class="ws-n">· ' +
        ps.length + '席</span></span>' +
        '<span class="sub"><span class="dot ' + statusClass(wsAggregate(wl)) + '"></span>' + dots + '</span></span>';
      return '<div class="team-card resident-card' + active + '" data-team="' + esc(wl) + '"' +
        ' data-wsid="' + esc(w.workspace_id) + '" data-hascap="0">' + head + '</div>';
    }
    var sh0 = ps[0];
    head = sh0 ? avatarHtml(sh0) +
      '<span class="meta"><span class="name">⌨ ' + esc(sh0.label) + '</span>' +
      '<span class="sub"><span class="dot ' + statusClass(sh0.agent_status) + '"></span></span></span>' :
      '<span class="meta"><span class="name">' + esc(wl) + '</span></span>';
    return '<div class="team-card shell-card' + active + '" data-team="' + esc(wl) + '"' +
      ' data-wsid="' + esc(w.workspace_id) + '" data-hascap="0">' + head + '</div>';
  }

  /* 四十.26：两个模式同一棵左栏树——渲染统一落 renderRail（下面 43 班段），这里只留委托
     （renderTree 名字保留：初始化与快照刷新的调用点不动）。 */
  function renderTree() {
    return renderRail();
  }

  /* v0.3.1 全链路同步：任何选席动作统一反查 ws，自动同步 activeWs / wsTab / focusPid；
     v0.4：shell 席自动切全宽 term 视图 */
  function selectPane(pid, tabOverride) {
    if (!pid) return;
    var p = S.snapshot ? S.snapshot.panes.find(function (x) { return x.pane_id === pid; }) : null;
    var isShell = !!(p && p.role_type === 'shell');
    if (p) {
      S.activeWs = p.ws_label;
      if (tabOverride) {
        S.wsTab = tabOverride;
        S.focusPid = (tabOverride === 'footman') ? pid : null;
      } else if (p.role_type === 'captain') {
        S.wsTab = 'captain'; S.focusPid = null;
      } else if (p.role_type === 'footman') {
        S.wsTab = 'footman'; S.focusPid = pid;
      } else {
        S.wsTab = 'plain'; S.focusPid = null;
      }
    }
    S.paneId = pid;
    S.current = null; S.followChat = true; S.lastPush = 0;
    S.termSelectAt = Date.now(); S.termErr = false; S.termAutoRetried = false;   // 第 48b 班：8 秒没第一包 → 自动 HTTP 补取一次
    delete S.unread[pid];
    S.historyMode = null; S.historyList = null;
    S.termBuf = '';
    if (S.view === 'squad' || S.view === 'footman-grid' || (uiSimple() && !isShell && S.view === 'term' && !uiFeatOn('terminal'))) {
      // v0.5.1：从网格/同屏切回单席默认纯对话（仅 shell 席自动进 term）
      setView(preferredView());
    } else if (isShell && S.view !== 'term') {
      setView('term');
    }
    renderTree(); renderWsTabs();
    $('chat-stream').innerHTML = '';
    if (S.view === 'term' || S.view === 'split') renderTerm(true); else $('term-screen').innerHTML = '';   // 第 48b 班补充单 1：停在终端/分屏时换选格，终端区立刻写「正在取终端内容…」（原先清空后没人重画，第一包没到就是空白）
    renderStageBar();
    if (S.ws && S.wsOk) {
      S.ws.send(JSON.stringify({ type: 'watch', pane_id: pid }));
    } else {
      fetchPane();
    }
    if (S.view === 'term' || S.view === 'split') armTermRetry();   // 第 48b 班：选了格停在终端/分屏，8 秒后没内容自动补取一次
  }

  /* v0.3.1/v0.4 进入网格总览（team=footman 班组；resident=全部一览）。
     进组即拉首帧回显＋单一 2.5s 轮询；tabKey: 'footman' | 'all' */
  function openGrid(wsLabel, tabKey) {
    var seats = gridSeats(wsLabel);
    if (!seats.length) {
      toast(tabKey === 'all' ? '该空间暂无席位' : '该组队暂无 footman，先「＋ 加兵」扩编');
      return;
    }
    S.activeWs = wsLabel;
    S.wsTab = tabKey; S.focusPid = null;
    S.fgLastFetch = 0; // 切空间强制首帧立即拉回显
    setView('footman-grid');
    renderTree(); renderWsTabs();
    if (!S._fgTimer) {
      S._fgTimer = setInterval(function () {
        if (S.view === 'footman-grid') renderFootmanGrid();
      }, 2500);
    }
  }
  function openFootmanGrid(wsLabel) { openGrid(wsLabel, 'footman'); }
  function openAllGrid(wsLabel) { openGrid(wsLabel, 'all'); }

  S.isMobile = function () { return window.matchMedia('(max-width: 860px)').matches; };

  /* ---------------- 遥测顶栏 ---------------- */

  function currentPaneMeta() {
    if (!S.snapshot || !S.paneId) return null;
    return S.snapshot.panes.find(function (p) { return p.pane_id === S.paneId; }) || null;
  }

  function renderStageBar() {
    var p = currentPaneMeta();
    var bar = $('stage-bar');
    if (!p) { $('seat-title').textContent = ''; return; }
    $('seat-title').innerHTML = esc(roleOf(p.label).display_name) + roleBadge(p) +
      '<span class="dot ' + statusClass(p.agent_status) + '"></span>' +
      '<span class="status-text">' + esc(statusText(p.agent_status)) + '</span>' +
      // v0.5：休眠席明确徽标（0 内存·发消息自动唤醒）
      ((p.engine === 'stopped') ? ' <span class="pill-stopped">⚪ 休眠（0内存·发消息自动唤醒）</span>' : '');
    // v0.4：shell 席隐藏 AI 专属控件（模型/思考/上下文/会话/历史/启动真引擎；保留 /clear、重启、关闭）
    var isShell = p.role_type === 'shell';
    var telEl = document.querySelector('.stage-tel');
    if (telEl) telEl.hidden = isShell;
    $('hist-btn').hidden = isShell;
    var tel = (S.current && S.current.telemetry) || p;
    var model = tel.model || p.model || '';
    var eff = tel.effort || p.effort || '';
    $('model-select').value = S.models.indexOf(model) >= 0 ? model : '';
    $('effort-select').value = S.efforts.indexOf(eff) >= 0 ? eff : '';
    var sid = tel.session_short_id || p.session_short_id || '';
    $('session-id').textContent = sid ? '⎘ ' + sid : '';
    $('session-id').title = '当前 8 位会话 ID';
    var pct = tel.context_pct != null ? tel.context_pct : (p.context_pct || 0);
    var ct = tel.context_tokens != null ? tel.context_tokens : (p.context_tokens || 0);
    var warn = pct > 70;
    $('ctx-bar').className = 'ctx-bar' + (warn ? ' warn' : '');
    $('ctx-fill').style.width = Math.min(100, pct || 0) + '%';
    $('ctx-text').textContent = '上下文 ' + (ct ? (ct >= 1000 ? Math.round(ct / 100) / 10 + 'k' : ct) : 0) + ' tok · ' + Math.round(pct || 0) + '%' + (warn ? ' ⚠ 建议清屏' : '');
    $('ctx-text').className = warn ? 'ctx-text warn' : 'ctx-text';
    var src = (S.current && S.current.source) || '-';
    var sb = $('source-badge');
    sb.textContent = 'source: ' + src + ((S.current && S.current.session_state === 'fresh') ? ' · 新会话' : '');
    sb.className = 'source-badge ' + (src === 'jsonl' ? 'src-jsonl' : 'src-pty');
    var lbtn = $('launch-btn');
    // DEV-TAO-3：engine 上报实判值（tao/claude/stopped）——tao 与 claude 都是「真引擎在座」
    lbtn.hidden = isShell || ((p.engine || '') === 'claude') || ((p.engine || '') === 'tao');
    // v0.5：休眠席按钮语义改为「立即唤醒」
    lbtn.textContent = (p.engine === 'stopped') ? '▶ 立即唤醒' : '▶ 启动真引擎';
    // DEV-TAO-4 一：正在生成（引擎心跳）时亮「停下」
    var sbtn = $('stop-btn');
    if (sbtn) sbtn.hidden = isShell || !(p && p.turn_active);
    $('close-btn').hidden = p.role_type === 'captain';
  }

  /* ---------------- 对话视图（v0.5.1 纯人话：彻底去 tool/thinking 噪音） ---------------- */

  function dispatchBtnHtml() {
    var p = currentPaneMeta();
    if (!p || S.historyMode || !canOpenOrder() || S.woWeb.pane_id !== p.pane_id) return '';
    return '<button class="dispatch-btn" type="button">从回复新建工单</button>';
  }

  /* DEV-TAO-4 二③：消息里的本地图片引用 → 受控出口画图（后端只放 /share 下、只放图片后缀） */
  function chatImgsHtml(m) {
    if (!m.images || !m.images.length) return '';
    return '<div class="chat-imgs">' + m.images.map(function (im) {
      var src = '/api/images/local?path=' + encodeURIComponent(im.path || '');
      return '<a href="' + src + '" target="_blank" rel="noopener"><img class="chat-img" loading="lazy" src="' + src + '" alt="' + esc(im.path || '图片') + '" title="' + esc(im.path || '') + '"></a>';
    }).join('') + '</div>';
  }

  function bubbleHtml(m) {
    // v0.5.1：tool/thinking 执行噪音一律不渲染（只渲染 user/assistant/ask/system）
    // 44U：带 ask 的工具卡不在噪音之列，画成「一问一答」（只在简洁模式）
    if (m.role === 'tool' || m.role === 'thinking') return (m.ask && uiSimple()) ? qaHtml(m) : '';
    if (m.role === 'user') {
      return '<div class="bubble-row user"><div class="bubble user">' + esc(m.text) + uiAttsHtml(m) + chatImgsHtml(m) + '</div></div>';
    }
    if (m.role === 'system') {
      return '<div class="bubble-row system"><div class="bubble">' + esc(m.text) + '</div></div>';
    }
    if (m.role === 'ask') {
      return '<div class="bubble-row"><div class="bubble ask">' + esc(m.text) +
        '<div class="ask-actions"><button data-key="y">确认 y</button><button data-key="n">拒绝 n</button></div></div></div>';
    }
    var p = currentPaneMeta();
    var html = '<div class="bubble-row">';
    if (p) html += messagePortrait(p, m.text);
    html += '<div class="bubble agent md">' + studioByline(p,m) + mdHtml(m.text) + chatImgsHtml(m) +
      (m.role === 'assistant' && m.text ? '<div class="bubble-foot">' + dispatchBtnHtml() + '</div>' : '') +
      '</div></div>';
    return html;
  }

  /* v0.24.1（README 三十九.2）：三个滚动区一条规则——贴着底部（离底 ≤ 8 像素）才重画并跟随；
     不贴底就不动现有内容（不重画、不拉走），只显示「↓ 回到底部」。 */
  function isPinned(el) {
    return el.scrollHeight - el.scrollTop - el.clientHeight <= 8;
  }

  /* 滚动区的 scroll 事件：回到贴底就收起按钮、换成最新内容；不贴底就显示按钮 */
  function onScrollFollow(el, btn, rerender) {
    if (isPinned(el)) {
      if (!btn.hidden) { btn.hidden = true; rerender(); }
    } else {
      btn.hidden = false;
    }
  }

  // 仅预览本轮可明确定位的正文。绝不把终端日志、工具参数、上一轮或其他席位带进正式记录。
  function replyPreview(p) {
    if (!p || !p.telemetry || p.telemetry.engine !== 'tao' || !p.telemetry.turn_active || p.pending_question) return '';
    var rows = p.messages || [], user = rows[rows.length - 1];
    if (!user || user.role !== 'user' || !user.text || user.attachments || /[\r\n]/.test(user.text)) return '';
    var text = (p.plain_text || '').replace(/\r/g, ''), at = text.lastIndexOf('\n› ');
    var tail = text.slice(at < 0 ? 0 : at + 1), start = '› ' + user.text + '\n';
    if (!tail.startsWith(start)) return '';
    var draft = tail.slice(start.length).trim();
    if (/(^|\n)(?:⚙|›|\[tao-agent\]|\[seat_doc\])|[\x00-\x08\x1b]/.test(draft)) return '';
    return draft.slice(0, 4000);
  }

  // 以本次发送前的最后一条用户记录为界；旧的整帧推送不能撤掉回显。
  function syncOutbox(p) {
    var queue = S.outbox[p.pane_id];
    if (!queue) return;
    var users = (p.messages || []).filter(function (m) { return m.role === 'user'; });
    var index = 0;
    S.outbox[p.pane_id] = queue.filter(function (item) {
      var start = item.sid && p.session_id !== item.sid ? 0 : item.count;
      for (var i = Math.max(index, start); i < users.length; i++) {
        if ((users[i].text || '').trim() === item.key) { index = i + 1; return false; }
      }
      return true;
    });
  }

  function renderChat(force) {
    var stream = $('chat-stream');
    if (!force) {
      // 人在上面看：不动现有内容，只把「↓ 回到底部」显示出来
      //（force＝人自己要看最新：发消息、进出历史回看、点了席位上的按钮）
      if (!S.followChat && !isPinned(stream)) { $('chat-scroll-bottom').hidden = false; return; }
      var sel = window.getSelection && window.getSelection();
      if (sel && !sel.isCollapsed && stream.contains(sel.anchorNode)) return;
    }
    S.followChat = true;
    $('chat-scroll-bottom').hidden = true;
    if (S.historyMode && S.historyList) {
      var hh = '<div class="history-banner">' + ticon('history', '📜') + ' 历史会话回看（只读） · <button id="back-live">返回实时</button></div>';
      S.historyList.messages.filter(function (m) { return m.role !== 'tool' && m.role !== 'thinking'; })
        .forEach(function (m) { hh += bubbleHtml(m); });
      stream.innerHTML = hh;
      var bl = $('back-live');
      if (bl) bl.onclick = function () { S.historyMode = null; S.historyList = null; renderChat(true); };
      bindAskButtons();
      if (force) stream.scrollTop = stream.scrollHeight; // 进历史回看时强制贴底
      return;
    }
    var pending = S.outbox[S.paneId] || [], p = S.current || {}, t = p.telemetry || {};
    var busy = !p.pending_question && p.agent_status !== 'blocked' && (t.turn_active || p.agent_status === 'working');
    if (!S.current && !pending.length) { renderStageBar(); return; }
    if (!busy && !pending.length && p.session_state === 'fresh' && !(p.messages || []).length) {
      stream.innerHTML = '<div class="fresh-banner">' + (speaker(currentPaneMeta()) ? esc(speaker(currentPaneMeta()).greeting) : (uiSimple() ? '想先处理什么任务？' : '会话已就绪。输入任务，或直接在终端操作。')) + '</div>';
      renderStageBar();
      return;
    }
    var msgs = (p.messages || []).filter(function (m) {
      if (m.role === 'tool' && m.ask) return uiSimple(); // 44U：问答卡只在简洁模式进气泡流
      return m.role !== 'tool' && m.role !== 'thinking'; // v0.5.1 彻底过滤执行噪音
    });
    var html = '';
    msgs.forEach(function (m) { html += bubbleHtml(m); });
    var draft = replyPreview(p);
    if (draft) html += '<div class="bubble-row"><div class="bubble agent live-draft" style="white-space:pre-wrap">' + esc(draft) + '</div></div>';
    pending.forEach(function (item) { html += bubbleHtml({role:'user', text:item.text}); });
    if (busy || pending.length) {
      var status = draft ? '正在回复…' : (p.live_activity || t.live_activity || '正在思考…');
      if (pending.length) status = pending[pending.length - 1].sent ? '已发送，等待接收…' : '发送中…';
      html += '<div class="live-strip" role="status"><span class="live-strip-txt">' + esc(status) +
        '</span><button id="live-tui-btn" title="展开右侧 TUI 实况对照">打开右侧 TUI</button></div>';
    }
    stream.innerHTML = html;
    var lt = $('live-tui-btn');
    if (lt) lt.onclick = function () { setView('split'); };
    bindAskButtons(); bindDispatchButtons();
    renderStageBar();
    stream.scrollTop = stream.scrollHeight;
  }

  function bindAskButtons() {
    var stream = $('chat-stream');
    Array.prototype.forEach.call(stream.querySelectorAll('[data-key]'), function (btn) {
      btn.onclick = function () { sendKey(btn.getAttribute('data-key')); };
    });
  }

  function bindDispatchButtons() {
    var stream = $('chat-stream');
    Array.prototype.forEach.call(stream.querySelectorAll('.dispatch-btn'), function (btn) {
      btn.onclick = function () { openDispatch(btn); };
    });
  }

  function openDispatch(btn) {
    if (!canOpenOrder() || S.woWeb.pane_id !== S.paneId) return;
    var bubble = btn.closest('.bubble').cloneNode(true);
    bubble.querySelectorAll('.bubble-foot, .studio-byline').forEach(function (el) { el.remove(); });
    editWorkorder(null, 'create', bubble.textContent.trim());
  }

  /* ---------------- 终端实况（TrueColor＋智能滚屏＋直接键入） ---------------- */

  function collapseBlankLines(htmlLines) {
    if (!S.collapseBlank) return htmlLines.join('\n');
    var out = [], run = 0;
    htmlLines.forEach(function (l) {
      var empty = l.replace(/<[^>]+>/g, '').trim() === '';
      if (empty) {
        run++;
        if (run <= 2) out.push(l);
        else if (run === 3) out.push('<span class="blank-gap">⋯ 空行已折叠</span>');
      } else {
        run = 0;
        out.push(l);
      }
    });
    return out.join('\n');
  }

  // Preserve raw PTY text and ANSI spans. Match complete turns rather than guessing
  // from colour: Tao does not always print a prompt before the next user turn.
  var typing = null;
  function echoKey(s) { return s.replace(/^\s*›\s?/, '').replace(/^�+/, '').replace(/\s+/g, ''); }
  function termRows(payload) {
    var lines = payload.raw_ansi.split('\n'), plain = lines.map(function (line) { return window.TAO_ANSI.strip(line); });
    var html = lines.map(function (line) { return window.TAO_ANSI.toHtml(line); });
    if ((payload.telemetry || {}).engine !== 'tao') return html;
    var keys = plain.map(echoKey), marks = [], end = keys.length;
    while (end && !keys[end-1]) end--;
    var draft = typing && typing.pid === payload.pane_id ? typing : null;
    function match(text, live) {
      var target = echoKey(text);
      if (!target) return;
      for (var last = end - 1; last >= 0; last--) {
        var start = last, len = 0;
        while (start >= 0 && target.endsWith(keys[start], target.length - len)) {
          len += keys[start].length;
          if (len === target.length) {
            for (var j = start; j <= last; ++j) marks[j] = live ? 'writing' : 'sent';
            end = start;
            return;
          }
          start--;
        }
        if (live) return;
      }
    }
    if (draft) match(draft.text, true);
    if (payload.source === 'jsonl') {
      var turns = (payload.messages || []).filter(function(m){ return m.role === 'user' || m.role === 'assistant'; });
      for (var i = turns.length-1; i >= 0 && end; --i) {
        var m = turns[i];
        if (m.role === 'user') match(m.text || '', false);
        else {
          var first = echoKey((m.text || '').trim().split('\n')[0]);
          if (first && first.length > 2) {
            for (var k=end-1; k>=0; --k) if (keys[k] === first && !/^\s*›/.test(plain[k])) { end=k; break; }
          }
        }
      }
    }
    return html.map(function(row, idx) {
      var state = marks[idx] || (/^\s*›(?:\s|$)/.test(plain[idx]) ? 'sent' : '');
      return state ? '<span class="term-mine ' + state + '">' + row + '</span>' : row;
    });
  }

  function renderTerm(force) {
    var pre = $('term-screen');
    // 第 48b 班（README 四十.30.2）：终端区没内容也要画栏＋写一句原因（原来 S.current 为空直接返回、连栏都不画）
    if (!S.current) { $('scroll-bottom').hidden = true; termEmpty(pre); renderTermBar(); return; }
    // v0.24.1（README 三十九.2）：人在上面看——不动现有内容，只把「↓ 回到底部」显示出来（force 的来路见 renderChat）
    if (!force && !isPinned(pre)) { $('scroll-bottom').hidden = false; return; }
    // 用户正选中终端文字时跳过重绘，防 0.45s 刷新清空选区
    if (window.getSelection && String(window.getSelection().toString()) !== '') return;
    $('scroll-bottom').hidden = true;
    var raw = S.current.raw_ansi || '';
    // 第 48b 班：取到了、去掉空白后没有内容（含全是空行）→ 写一句原因，不只剩「⋯ 空行已折叠」
    if (window.TAO_ANSI.strip(raw).replace(/\r/g, '').trim() === '') {
      termEmpty(pre);
      renderTermBar();
      return;
    }
    pre.innerHTML = collapseBlankLines(termRows(S.current));
    renderTermBar();
    pre.scrollTop = pre.scrollHeight;
  }

  /* 第 48b 班（README 四十.30.2 第 2 条）：终端区没内容时写一句原因（占位 class=term-empty，有真实内容时不出现） */
  function termEmpty(pre) {
    if (!pre) pre = $('term-screen');
    if (!pre) return;
    var html;
    if (!S.paneId) {
      html = '还没选伙伴——在左栏选一位，再看终端';
    } else if (S.termErr || (!S.current && Date.now() - (S.termSelectAt || 0) > 8000)) {
      html = '<button type="button" id="term-empty-retry" class="term-empty-retry">终端内容没取到——点这里重试</button>';
    } else if (!S.current) {
      html = '正在取终端内容…';
    } else {
      var p = currentPaneMeta();
      html = '终端里还没有内容 · ' + esc(p ? roleOf(p.label).display_name : (S.current.label || '')) +
        '现在' + esc(statusText(S.current.agent_status));
    }
    pre.innerHTML = '<div class="term-empty">' + html + '</div>';
    var r = $('term-empty-retry');
    if (r) r.onclick = function () { S.termErr = false; S.termAutoRetried = false; fetchPane(true); };
  }

  function renderTermBar() {
    var tb = $('term-bar');
    if (!tb) return;
    tb.innerHTML =
      '<button id="tb-visible" class="' + (S.termSource === 'visible' ? 'on' : '') + '">当前屏</button>' +
      '<button id="tb-recent" class="' + (S.termSource === 'recent' ? 'on' : '') + '">历史回卷</button>' +
      '<button id="tb-blank" class="' + (S.collapseBlank ? 'on' : '') + '">精简空行</button>' +
      '<button id="tb-raw">原始网格</button>' +
      '<button id="tb-close">✕ 关闭</button>' +
      '<span class="muted small">点击终端直接键入 · Enter 发送</span>';
    // v0.24.1：人点了这四个按钮＝要看最新，强制重画并贴底
    $('tb-visible').onclick = function () { S.termSource = 'visible'; fetchPane(true); };
    $('tb-recent').onclick = function () { S.termSource = 'recent'; fetchPane(true); };
    $('tb-blank').onclick = function () { S.collapseBlank = true; renderTerm(true); };
    $('tb-raw').onclick = function () { S.collapseBlank = false; renderTerm(true); };
    // 第 48b 班（README 四十.30.2 第 1 条）：「✕ 关闭」放最右，与点「💬 对话」标签同效（独立终端窗口里这颗钮被 CSS 藏掉）
    $('tb-close').onclick = function () { setView('chat'); };
  }

  var KEYMAP = {
    Enter: ['enter'], Backspace: ['backspace'], Tab: ['tab'], Escape: ['esc'],
    ArrowUp: ['up'], ArrowDown: ['down'], ArrowLeft: ['left'], ArrowRight: ['right'],
  };

  function bindTermInput() {
    /* v0.5：中文输入法直输代理——隐藏 textarea 承接焦点与组字（xterm.js 同方案），
       div tabindex 无法激活 IME 的硬伤由此绕开。 */
    var box = $('term-box');
    var ime = $('term-ime');
    if (!ime) return;
    var composing = false;
    function sendText(t) {
      if (!S.paneId || !t) return;
      if (currentPaneMeta()?.engine === 'tao') {
        var previous = typing?.pid === S.paneId ? typing.text : '';
        typing = {pid:S.paneId, text:(previous + t).slice(-8192)};
      }
      post('/api/panes/' + encodeURIComponent(S.paneId) + '/input', { text: t })
        .catch(function (e) { toast('键入失败: ' + e.message); });
    }
    // 点击终端聚焦 IME 代理；拖选文字时不抢焦点（保持可复制）
    box.addEventListener('mouseup', function () {
      if (window.getSelection && window.getSelection().toString()) return;
      ime.focus({ preventScroll: true });
    });
    ime.addEventListener('compositionstart', function () { composing = true; });
    ime.addEventListener('compositionend', function (ev) {
      composing = false;
      var s = (ev.data != null && ev.data !== '') ? ev.data : ime.value;
      if (s) sendText(s);
      ime.value = '';
    });
    // 非组字态：英文/符号逐段直发
    ime.addEventListener('input', function (ev) {
      if (composing || ev.isComposing) return;
      var v = ime.value;
      if (v) { sendText(v); ime.value = ''; }
    });
    // 控制键直发 keys；组字态（ev.isComposing）直接 return 不误发
    ime.addEventListener('keydown', function (ev) {
      if (ev.isComposing || composing) return;
      if (typing && typing.pid === S.paneId) {
        if (ev.key === 'Backspace') typing.text = Array.from(typing.text).slice(0,-1).join('');
        else if (ev.key === 'Enter' || (ev.ctrlKey && /[cdl]/.test(ev.key))) typing = null;
      }
      if (!S.paneId) return;
      if (ev.ctrlKey && (ev.key === 'c' || ev.key === 'd' || ev.key === 'l')) {
        ev.preventDefault();
        sendInputKeys(['ctrl+' + ev.key]);
        return;
      }
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (ev.key === 'Tab' && ev.shiftKey) {
        ev.preventDefault();
        sendInputKeys(['shift+tab']);
        return;
      }
      if (KEYMAP[ev.key]) {
        ev.preventDefault();
        sendInputKeys(KEYMAP[ev.key]);
      }
    });
    // v0.24.1：贴底才跟随（README 三十九.2）——回到贴底就换成最新并收起按钮，不贴底就显示按钮
    var pre = $('term-screen');
    $('scroll-bottom').onclick = function () {
      pre.scrollTop = pre.scrollHeight;
      $('scroll-bottom').hidden = true;
      renderTerm(true);
    };
    pre.addEventListener('scroll', function () {
      onScrollFollow(pre, $('scroll-bottom'), function () { renderTerm(true); });
    });
  }

  function sendInputKeys(keys) {
    if (!S.paneId) return;
    post('/api/panes/' + encodeURIComponent(S.paneId) + '/input', { keys: keys })
      .catch(function (e) { toast('按键失败: ' + e.message); });
  }

  function bindVkeys() {
    var bar = $('vkeys');
    if (!bar || bar._bound) return;
    bar._bound = true;
    var keys = ['shift+tab', 'tab', 'up', 'down', 'esc', 'ctrl-c', 'enter', 'y', 'n'];
    keys.forEach(function (k) {
      var b = document.createElement('button');
      b.textContent = k === 'shift+tab' ? 'Shift+Tab' :
        k === 'ctrl-c' ? 'Ctrl+C' : k === 'esc' ? 'Esc' :
        k === 'enter' ? 'Enter' : k === 'tab' ? 'Tab' :
        k === 'up' ? '↑' : k === 'down' ? '↓' : k;
      b.onclick = function () {
        if (k === 'esc') sendInputKeys(['esc']);
        else sendKey(k);
      };
      bar.appendChild(b);
    });
  }

  /* ---------------- 视图切换 ---------------- */

  function setView(v) {
    if (v !== 'term') stopMirror();
    S.view = v;
    if (bridgeMode()) bridgeTitle(currentPaneMeta());
    $('stage').setAttribute('data-view', v);
    $('squad-view').className = 'view' + (v === 'squad' ? ' active' : '');
    $('footman-grid-view').className = 'view' + (v === 'footman-grid' ? ' active' : '');
    Array.prototype.forEach.call(document.querySelectorAll('#view-switch button'), function (b) {
      b.className = b.getAttribute('data-view') === v ? 'active' : '';
      b.setAttribute('aria-selected', String(b.className === 'active'));
    });
    if (v === 'chat') renderChat();
    else if (v === 'term') { renderTerm(); armTermRetry(); }   // 第 48b 班：进终端视图挂 8 秒补取
    else if (v === 'split') { renderChat(); renderTerm(); armTermRetry(); } // 对照分屏左右两栏都必须渲染
    else if (v === 'squad') renderFeed();
    else if (v === 'footman-grid') renderFootmanGrid();
  }

  /* ---------------- 战队内 Tab 栏＋footman 班组（v0.3.1 Herdr 原生两级导航） ---------------- */

  /* v0.4 按 ws_type 差异化渲染战队内 Tab 栏：
     team=👑 队长 | 🛠️ footman (N) | 👥 全队同屏 | ＋ 加兵
     solo=🔧 平级各席 | ＋ 平行席 | ⬆ 升为战队（不出现 footman/同屏/派单）
     resident=🏠 平级各常驻席 | ⊞ 全部一览 | ＋ 加常驻席
     shell=⌨ 平级终端 Tab | ＋ 新终端 */
  function renderWsTabs() {
    var el = $('ws-tabs');
    var sub = $('footman-subbar');
    if (!S.snapshot || !S.activeWs) { el.innerHTML = ''; sub.hidden = true; return; }
    var ws = wsOfLabel(S.activeWs);
    if (!ws) { el.innerHTML = ''; sub.hidden = true; return; }
    var ps = wsPanes(ws.label).slice().sort(byLabel);
    var t = wsTypeOf(ws);
    var cap = ps.find(function (p) { return p.role_type === 'captain'; });
    var fts = wsFootmen(ws.label);
    var html = '';
    if (t === 'team' || (t !== 'solo' && t !== 'resident' && t !== 'shell' && cap)) {
      // 战队型 Workspace：👑 队长 | 🛠️ footman (N) | 👥 全队同屏 | ＋ 加兵
      html += '<button class="ws-tab' + (S.wsTab === 'captain' ? ' active' : '') + '" data-wstab="captain">' + (bridgeMode() ? '队长 ' : '👑 ') +
        esc(cap ? cap.label : ws.label) + ' <span class="dot ' + statusClass(cap ? cap.agent_status : 'unknown') + '"></span></button>';
      if (desktop() === 'multi') {
        fts.forEach(function(f) {
          html += '<button class="ws-tab' + (S.paneId === f.pane_id && S.wsTab === 'footman' ? ' active' : '') + '" data-plainpid="' + esc(f.pane_id) + '">' + esc(bridgeMode() ? f.label.replace(/^footman/i,'执行 ') : f.label) + ' <span class="dot ' + statusClass(f.agent_status) + '"></span></button>';
        });
      } else if (fts.length) {
        var dots = fts.map(function (f) {
          return '<span class="mini-dot ' + statusClass(f.agent_status) + '"></span>';
        }).join('');
        html += '<button class="ws-tab' + (S.wsTab === 'footman' ? ' active' : '') + '" data-wstab="footman">🛠️ footman (' +
          fts.length + ') ' + dots +
          (fts.some(function (f) { return f.agent_status === 'blocked'; }) ? ' <span class="pill-warn">⚠</span>' : '') +
          '</button>';
      }
      html += '<button class="ws-tab' + (S.wsTab === 'squad' ? ' active' : '') + '" data-wstab="squad">全队同屏</button>';
      html += '<button class="ws-tab ws-add" data-wsadd="1" title="扩编 footmanN（2 列规则真调 herdr pane split）">' + (bridgeMode() ? '＋ 加成员' : '＋ 加兵') + '</button>';
    } else if (t === 'solo') {
      ps.forEach(function (p) {
        html += '<button class="ws-tab' + (p.pane_id === S.paneId ? ' active' : '') +
          '" data-plainpid="' + esc(p.pane_id) + '">🔧 ' + esc(p.label) +
          ' <span class="dot ' + statusClass(p.agent_status) + '"></span></button>';
      });
    } else if (t === 'resident') {
      ps.forEach(function (p) {
        html += '<button class="ws-tab' + (p.pane_id === S.paneId ? ' active' : '') +
          '" data-plainpid="' + esc(p.pane_id) + '">🏠 ' + esc(p.label) +
          ' <span class="dot ' + statusClass(p.agent_status) + '"></span></button>';
      });
      html += '<button class="ws-tab' + (S.wsTab === 'all' ? ' active' : '') + '" data-wsall="1" title="2 列增量网格总览全部常驻席">⊞ 全部一览</button>';
      html += '<button class="ws-tab ws-add" data-wsseat="resident" title="追加常驻席">＋ 加常驻席</button>';
    } else {
      // shell：平级终端 Tab ＋ 新终端
      ps.forEach(function (p) {
        html += '<button class="ws-tab' + (p.pane_id === S.paneId ? ' active' : '') +
          '" data-plainpid="' + esc(p.pane_id) + '">⌨ ' + esc(p.label) +
          ' <span class="dot ' + statusClass(p.agent_status) + '"></span></button>';
      });
      html += '<button class="ws-tab ws-add" data-wsseat="shell" title="新开一个真实 bash 终端">＋ 新终端</button>';
    }
    el.innerHTML = html;
    Array.prototype.forEach.call(el.querySelectorAll('[data-wstab]'), function (b) {
      b.onclick = function () {
        var tab = b.getAttribute('data-wstab');
        if (tab === 'captain' && cap) selectPane(cap.pane_id);
        else if (tab === 'footman') openGrid(ws.label, 'footman');
        else if (tab === 'squad') openSquad(ws.workspace_id);
      };
    });
    var add = el.querySelector('[data-wsadd]');
    if (add) add.onclick = function () { addFootman(ws.workspace_id); };
    var allBtn = el.querySelector('[data-wsall]');
    if (allBtn) allBtn.onclick = function () { openGrid(ws.label, 'all'); };
    Array.prototype.forEach.call(el.querySelectorAll('[data-wsseat]'), function (b) {
      b.onclick = function () { addSeatDialog(ws, b.getAttribute('data-wsseat')); };
    });
    Array.prototype.forEach.call(el.querySelectorAll('[data-plainpid]'), function (b) {
      b.onclick = function () { var id = b.getAttribute('data-plainpid'); if (desktop() === 'multi') desktopPane(id); else selectPane(id); };
    });
    // footman 子胶囊条：⊞ 全部网格 | footman1 ● | footman2 ● | …（一键网格↔单兵秒切；team 专属）
    if (desktop() !== 'multi' && t === 'team' && S.wsTab === 'footman' && fts.length) {
      var subHtml = '<button class="ft-sub' + (S.focusPid ? '' : ' active') +
        '" data-ftall="1" title="2 列分屏总览">⊞ 全部网格 (' + fts.length + ')</button>';
      fts.forEach(function (f) {
        var unread = (f.agent_status === 'done' && S.unread[f.pane_id]) ? ' md-unread' : '';
        subHtml += '<button class="ft-sub' + (S.focusPid === f.pane_id ? ' active' : '') +
          '" data-ftpid="' + esc(f.pane_id) + '">' + esc(f.label) +
          ' <span class="mini-dot ' + statusClass(f.agent_status) + unread + '" title="' +
          esc(statusText(f.agent_status)) + '"></span></button>';
      });
      sub.innerHTML = subHtml;
      sub.hidden = false;
      var all = sub.querySelector('[data-ftall]');
      if (all) all.onclick = function () {
        S.focusPid = null;
        setView('footman-grid');
        renderWsTabs();
      };
      Array.prototype.forEach.call(sub.querySelectorAll('[data-ftpid]'), function (b) {
        b.onclick = function () { selectPane(b.getAttribute('data-ftpid')); };
      });
    } else {
      sub.hidden = true; sub.innerHTML = '';
    }
  }

  /* 格卡回显共用：raw_ansi 按 TAO_ANSI 逐行转 TrueColor HTML，从后往前取最近 10 行非空行 */
  function fetchFgLines(pid, pre) {
    api('/api/panes/' + encodeURIComponent(pid) + '/read?lines=60&source=visible')
      .then(function (d) {
        var htmls = (d.raw_ansi || '').split('\n').map(function (l) { return window.TAO_ANSI.toHtml(l); });
        var kept = [];
        for (var i = htmls.length - 1; i >= 0 && kept.length < 10; i--) {
          if (htmls[i].replace(/<[^>]+>/g, '').trim() !== '') kept.unshift(htmls[i]);
        }
        pre.innerHTML = kept.length ? kept.join('\n') : '（待机中…）';
      }).catch(function () { /* 静默 */ });
  }

  /* v0.5.1 格卡 chat 模式：clean=1 纯人话，最近 3 条任务/回复干净短块 */
  function fetchFgChat(pid, box) {
    api('/api/panes/' + encodeURIComponent(pid) + '/read?lines=40&clean=1')
      .then(function (d) {
        var msgs = (d.messages || []).slice(-3);
        var html = '';
        msgs.forEach(function (m) {
          html += '<div class="fg-msg ' + (m.role === 'user' ? 'fg-msg-u' : 'fg-msg-a') + '">' +
            '<span class="fg-msg-role">' + (m.role === 'user' ? '任务' : '回复') + '</span>' +
            '<span class="fg-msg-text">' + esc(String(m.text || '').slice(0, 260)) + '</span></div>';
        });
        if (d.agent_status === 'working') {
          html += '<div class="fg-live">⚙ ' + esc(d.live_activity || '正在执行…') + '</div>';
        }
        if (!html) html = '<div class="fg-idle">' + ticon('sparkles', '✨') + ' 空闲待命，等待派单…</div>';
        box.innerHTML = html;
      }).catch(function () { /* 静默 */ });
  }

  /* v0.5.1 格卡正文按当前翻面模式构建（默认 chat；增量刷新只动正文区，不碰输入框） */
  function fgBodyHtml(p) {
    var pid = p.pane_id;
    if ((S.fgMode[pid] || 'chat') === 'tui') {
      return '<pre class="fg-lines" data-lines="' + esc(pid) + '">…</pre>';
    }
    return '<div class="fg-chat" data-chat="' + esc(pid) + '"><div class="fg-idle">' + ticon('sparkles', '✨') + ' 空闲待命，等待派单…</div></div>';
  }
  function fgModeLabel(pid) { return (S.fgMode[pid] || 'chat') === 'chat' ? '🖥 TUI' : '💬 对话'; }
  function fetchFgBody(card, p) {
    var pid = p.pane_id;
    if ((S.fgMode[pid] || 'chat') === 'tui') {
      var pre = card.querySelector('.fg-lines[data-lines]');
      if (pre) fetchFgLines(pid, pre);
    } else {
      var chat = card.querySelector('.fg-chat[data-chat]');
      if (chat) fetchFgChat(pid, chat);
    }
  }

  /* 2 列分屏多兵网格：成员集合变化才重建卡片；日常刷新只增量更新状态灯/微条/回显，
     绝不 innerHTML 覆盖格内快捷发单 <input>（防打断输入硬红线） */
  function renderFootmanGrid() {
    var box = $('footman-grid');
    if (S.view !== 'footman-grid' || !S.snapshot) return;
    var wl = S.activeWs;
    var ws = wsOfLabel(wl);
    if (!ws) { box.innerHTML = '<div class="muted" style="padding:14px">空间不存在</div>'; return; }
    var fts = gridSeats(wl);
    if (!fts.length) { box.innerHTML = '<div class="muted" style="padding:14px">该空间暂无席位</div>'; return; }
    var wantIds = fts.map(function (p) { return p.pane_id; }).sort().join(',');
    var haveIds = Array.prototype.map.call(
      box.querySelectorAll('.fg-card'), function (c) { return c.getAttribute('data-pid'); }
    ).sort().join(',');
    var rebuilt = false;
    if (wantIds !== haveIds) {
      box.innerHTML = '';
      box.classList.toggle('single', fts.length === 1);
      fts.forEach(function (p) { box.appendChild(buildFgCard(p)); });
      rebuilt = true;
    }
    // 增量更新：仅状态灯、模型/effort、上下文微条、头像表情、启动按钮可见性
    fts.forEach(function (p) {
      var card = box.querySelector('.fg-card[data-pid="' + p.pane_id + '"]');
      if (!card) return;
      var dot = card.querySelector('.fg-dot');
      if (dot) dot.className = 'dot fg-dot ' + statusClass(p.agent_status);
      var mm = card.querySelector('.fg-model');
      if (mm) mm.textContent = (p.model || '—').replace('[1m]', '') + ' · ' + (p.effort || '—');
      var mb = card.querySelector('.fg-mb');
      if (mb) mb.innerHTML = microBar(p);
      var av = card.querySelector('img.avatar');
      var u = avatarUrl(p);
      if (av && u && av.getAttribute('src') !== u) av.setAttribute('src', u);
      var lb = card.querySelector('[data-fg-launch]');
      // DEV-TAO-3：tao 与 claude 都算已启动（engine 上报实判值）
      if (lb) lb.hidden = (p.engine || '') === 'claude' || (p.engine || '') === 'tao';
      // DEV-TAO-4 一：正在生成（引擎心跳）才亮 ⛔
      var sb2 = card.querySelector('[data-fg-stop]');
      if (sb2) sb2.hidden = !p.turn_active;
    });
    // 正文回显（chat=clean 纯人话 / tui=TrueColor TUI）：重建新卡强制立即拉取；日常 2.5s 节流
    var now = Date.now();
    if (rebuilt || now - S.fgLastFetch > 2500) {
      S.fgLastFetch = now;
      fts.forEach(function (p) {
        var card = box.querySelector('.fg-card[data-pid="' + p.pane_id + '"]');
        if (card) fetchFgBody(card, p);
      });
    }
  }

  function buildFgCard(p) {
    var card = document.createElement('div');
    card.className = 'fg-card';
    card.setAttribute('data-pid', p.pane_id);
    var launched = (p.engine || '') === 'claude' || (p.engine || '') === 'tao'; // DEV-TAO-3
    card.innerHTML =
      '<div class="fg-head">' + avatarHtml(p) +
      '<span class="fg-name">' + esc(roleOf(p.label).display_name) + '</span>' +
      '<span class="dot fg-dot ' + statusClass(p.agent_status) + '"></span>' +
      '<span class="fg-model">' + esc((p.model || '—').replace('[1m]', '')) + ' · ' + esc(p.effort || '—') + '</span>' +
      '<span class="fg-mb">' + microBar(p) + '</span>' +
      '<span class="fg-actions">' +
      '<button data-fg-mode title="本格翻面：纯对话 ↔ TUI 实况">' + esc(fgModeLabel(p.pane_id)) + '</button>' +
      '<button data-fg-launch' + (launched ? ' hidden' : '') + ' title="启动真引擎">▶</button>' +
      '<button data-fg-stop' + (p.turn_active ? '' : ' hidden') + ' title="停下正在生成（Ctrl+C）">⛔</button>' +
      '<button data-fg-clear title="一键 /clear 开新会话">⏭</button>' +
      '<button data-fg-focus title="单席放大（完整对话/分屏/终端交互）">⤢</button>' +
      '<button data-fg-close title="关闭该兵（非核心席位）">✕</button>' +
      '</span></div>' +
      '<div class="fg-body">' + fgBodyHtml(p) + '</div>' +
      '<div class="fg-prompt">' +
      '<input data-fg-input placeholder="快捷发单：Enter 发送…" autocomplete="off">' +
      '<button data-fg-send>发单</button>' +
      '</div>';
    var pid = p.pane_id;
    card.querySelector('[data-fg-mode]').onclick = function () {
      // v0.5.1 单格翻面：chat ↔ tui（只重绘正文区，绝不动输入框）
      var nxt = (S.fgMode[pid] || 'chat') === 'chat' ? 'tui' : 'chat';
      S.fgMode[pid] = nxt;
      this.textContent = fgModeLabel(pid);
      var body = card.querySelector('.fg-body');
      if (body) {
        body.innerHTML = fgBodyHtml(p);
        fetchFgBody(card, p);
      }
    };
    card.querySelector('[data-fg-focus]').onclick = function () {
      selectPane(pid, null, true);   // 第 53a 班：网格「单席放大」＝简洁模式点 footman 查看/对话的正式入口（A6 不拦）
    };
    card.querySelector('[data-fg-launch]').onclick = function () {
      toast('正在为 ' + p.label + ' 拉起真实引擎…');
      post('/api/panes/' + encodeURIComponent(pid) + '/launch-tao', {})
        .then(function (r) {   // UX20-2b1：读返回体——launched:false 被拒时说实话、不报已启动（与专业模式 launch-btn 同口径）
          if (r && r.launched === false) { toast('未拉起：' + (r.reason || '旧引擎没退或没法确认席位状态，席位没动')); return; }
          toast(p.label + ' 真实引擎已拉起');
        })
        .catch(function (e) { toast('拉起失败: ' + e.message); });
    };
    card.querySelector('[data-fg-clear]').onclick = function () {
      post('/api/panes/' + encodeURIComponent(pid) + '/clear', {})
        .then(function () { toast(p.label + ' 已发 /clear'); })
        .catch(function (e) { toast('清屏失败: ' + e.message); });
    };
    // DEV-TAO-4 一：格上「停下」＝后端发 Ctrl+C（幂等，空闲席多按无害）
    card.querySelector('[data-fg-stop]').onclick = function () {
      post('/api/panes/' + encodeURIComponent(pid) + '/stop', {})
        .then(function (r) {
          toast(r.turn_active ? '已给 ' + p.label + ' 发停下：本轮会中断，已产出内容保留'
                              : p.label + ' 当前没有在生成（信号无害）');
        })
        .catch(function (e) { toast('停下失败: ' + e.message); });
    };
    card.querySelector('[data-fg-close]').onclick = function () {
      api('/api/panes/' + encodeURIComponent(pid), { method: 'DELETE' })
        .then(function () { toast(p.label + ' 已关闭'); api('/api/snapshot').then(setSnapshot); })
        .catch(function (e) { toast('关闭失败: ' + e.message); });
    };
    var inp = card.querySelector('[data-fg-input]');
    function sendIt() {
      var text = inp.value.replace(/\s+$/, '');
      if (!text) return;
      inp.value = '';
      post('/api/panes/' + encodeURIComponent(pid) + '/prompt', { text: text })
        .then(function () {
          toast('已直发 ' + p.label);
          // 发单后 600ms 主动回刷本卡正文（按当前翻面模式），格内发单即时看到响应
          setTimeout(function () {
            if (S.view === 'footman-grid') fetchFgBody(card, p);
          }, 600);
        })
        .catch(function (e) { toast('发单失败: ' + e.message); });
    }
    card.querySelector('[data-fg-send]').onclick = sendIt;
    inp.addEventListener('keydown', function (ev) {
      if (ev.isComposing) return; // 输入法组字态回车不误发（硬红线）
      if (ev.key === 'Enter') { ev.preventDefault(); sendIt(); }
      ev.stopPropagation(); // 格内输入不吃全局快捷键
    });
    return card;
  }

  /* ---------------- 团队群聊时间线（v0.5.1 全队同屏重构） ---------------- */

  function openSquad(wsId) {
    S.squadWs = wsId;
    var ws = (S.snapshot ? S.snapshot.workspaces : []).find(function (w) { return w.workspace_id === wsId; });
    if (ws) { S.activeWs = ws.label; S.wsTab = 'squad'; S.focusPid = null; }
    S.feedSig = null; S.feedLastFetch = 0;
    S.feedRequest = (S.feedRequest || 0) + 1;
    $('feed-stream').textContent = '正在读取协作记录…';
    if (ws) renderFeedMembers(ws, []);
    setView('squad');
    renderTree(); renderWsTabs(); renderFeed();
    if (!S._squadTimer) {
      S._squadTimer = setInterval(function () {
        if (S.view === 'squad') renderFeed();
      }, 2500);
    }
  }

  /* 全队成员排序：队长在前，footman 自然序，其余殿后 */
  function feedMembersOrdered(ws) {
    var rank = { captain: 0, footman: 1 };
    return wsPanes(ws.label).slice().sort(function (a, b) {
      var ra = rank[a.role_type] != null ? rank[a.role_type] : 2;
      var rb = rank[b.role_type] != null ? rank[b.role_type] : 2;
      return ra !== rb ? ra - rb : String(a.label || '').localeCompare(String(b.label || ''), 'zh-CN', { numeric: true });
    });
  }

  function feedRoleTag(label, roleType) {
    if (roleType === 'captain') return '👑 ' + label;
    if (roleType === 'footman') return '🛠️ ' + label;
    return String(label || '');
  }

  function feedRoleIcon(roleType) {
    if (roleType === 'captain') return '👑';
    if (roleType === 'footman') return '🛠️';
    return '🔧';
  }

  /* 顶部成员胶囊条 ＋ @发送对象下拉（成员增删时保留当前选择不重置） */
  function renderFeedMembers(ws, members) {
    var box = $('feed-members');
    var byPid = {};
    (members || []).forEach(function (m) { byPid[m.pane_id] = m; });
    var ps = feedMembersOrdered(ws);
    var html = '';
    ps.forEach(function (p) {
      var m = byPid[p.pane_id] || {};
      html += '<button class="feed-chip" data-feedpid="' + esc(p.pane_id) + '" title="查看此席">' +
        face(p, 'feed-face') + '<span><strong>' + esc(p.label) + '</strong><small>' +
        (p.role_type === 'captain' ? '队长' : '执行') + ' · ' + esc(statusText(m.agent_status || p.agent_status)) +
        '</small></span><span class="dot ' + statusClass(p.agent_status) + '"></span></button>';
    });
    if (box._markup !== html) { box.innerHTML = html; box._markup = html; }
    Array.prototype.forEach.call(box.querySelectorAll('[data-feedpid]'), function (b) {
      b.onclick = function () { selectPane(b.getAttribute('data-feedpid')); };
    });
    // @发送对象：默认队长；保留已有选择
    var sel = $('feed-target');
    var captain = ps.find(function (p) { return p.role_type === 'captain'; }) || null;
    // v0.5.2：仅成员 pane_id:label 签名变化才重建 <option>，平时轮询绝不动展开中的下拉
    var sig = ps.map(function (p) { return p.pane_id + ':' + (p.label || ''); }).join('|');
    if (sel.getAttribute('data-sig') !== sig) {
      var opts = '';
      ps.forEach(function (p) {
        opts += '<option value="' + esc(p.pane_id) + '">' +
          esc(p.label + ' · ' + roleOf(p.label).display_name) + '</option>';
      });
      sel.innerHTML = opts;
      sel.setAttribute('data-sig', sig);
    }
    var want = S.feedTarget && ps.some(function (p) { return p.pane_id === S.feedTarget; })
      ? S.feedTarget
      : (captain ? captain.pane_id : (ps[0] ? ps[0].pane_id : ''));
    sel.value = want;
    S.feedTarget = want;
    sel.onchange = function () { S.feedTarget = sel.value; };
  }

  function feedBubbleHtml(it, byPid) {
    var who = byPid[it.pane_id] || null;
    var av = who ? avatarHtml(who, 'sm') : '';
    var tag = feedRoleTag(roleOf(it.label).display_name, it.role_type);
    var cap = it.captain_label || '队长';
    if (it.kind === 'human_to_captain' || it.kind === 'human_to_agent') {
      return '<div class="feed-row human"><div class="feed-col">' +
        '<div class="feed-head">你 → ' + esc(tag) + ' · ' + esc(it.ts_text) + '</div>' +
        '<div class="feed-bubble human-bubble">' + esc(it.text) + '</div></div></div>';
    }
    if (it.kind === 'dispatch_to_footman') {
      return '<div class="feed-row dispatch"><div class="feed-dispatch-card">' +
        '<div class="feed-head">' + esc(cap) + '　派给　' + esc(it.label) + ' · ' + esc(it.ts_text) + '</div>' +
        '<div class="feed-dispatch-body">' + esc(it.text) + '</div></div></div>';
    }
    if (it.kind === 'footman_reply') {
      return '<div class="feed-row footman">' + av + '<div class="feed-col">' +
        '<div class="feed-head">' + esc(it.label) + '　回复　' + esc(cap) + ' · ' + esc(it.ts_text) + '</div>' +
        '<div class="feed-bubble footman-bubble md">' + mdHtml(it.text) + '</div></div></div>';
    }
    var cls = it.kind === 'captain_reply' ? 'captain' : 'agent';
    return '<div class="feed-row ' + cls + '">' + av + '<div class="feed-col">' +
      '<div class="feed-head">' + esc(tag) + ' · ' + esc(it.ts_text) + '</div>' +
      '<div class="feed-bubble ' + cls + '-bubble md">' + mdHtml(it.text) + '</div></div></div>';
  }

  function renderFeed() {
    if (S.view !== 'squad' || !S.snapshot) return;
    var ws = (S.snapshot.workspaces || []).find(function (w) { return w.workspace_id === S.squadWs; });
    if (!ws) { $('feed-stream').innerHTML = '<div class="muted">组队不存在</div>'; return; }
    var now = Date.now();
    if (!S.feedSig && now - S.feedLastFetch < 400) return; // 防重复首帧抖动
    if (S.feedSig && now - S.feedLastFetch < 2000) return; // 2.5s 轮询内防抖
    S.feedLastFetch = now;
    var ticket = S.feedRequest = (S.feedRequest || 0) + 1;
    api('/api/workspaces/' + encodeURIComponent(ws.workspace_id) + '/feed?limit=100')
      .then(function (d) {
        if (ticket !== S.feedRequest || S.view !== 'squad' || S.squadWs !== ws.workspace_id) return;
        var members = d.members || [];
        // v0.5.2 前端双保险：只渲染队长↔footman 协同流，不渲染人↔队长对话
        var items = (d.items || []).filter(function (x) {
          return x.kind === 'dispatch_to_footman' || x.kind === 'footman_reply';
        });
        renderFeedMembers(ws, members);
        var sig = members.map(function (m) {
          return m.pane_id + ':' + m.agent_status + ':' + (m.live_activity || '');
        }).join('|') + '##' + items.map(function (x) {
          return x.ts_raw + ':' + x.pane_id + ':' + x.kind + ':' + x.text;
        }).join('|');
        if (sig === S.feedSig) return; // 内容未变化不动 DOM
        // 划选文本时绝不重绘（保复制）
        if (window.getSelection().toString()) return;
        S.feedSig = sig;
        var stream = $('feed-stream');
        var nearBottom = isPinned(stream); // v0.24.1：贴底判据统一（原来离底不到 60 像素就算在底部）
        var byPid = {};
        wsPanes(ws.label).forEach(function (p) { byPid[p.pane_id] = p; });
        var html = '';
        if (!items.length) {
          html = '<div class="feed-empty"><strong>还没有团队派工</strong><br>选择下方的执行成员发送任务，派单和回复会按时间显示在这里。</div>';
        } else {
          items.forEach(function (it) { html += feedBubbleHtml(it, byPid); });
        }
        stream.innerHTML = html;
        // 智能滚底：本来就在底部才跟随，上翻阅读时不打断
        if (nearBottom) stream.scrollTop = stream.scrollHeight;
      }).catch(function () {
        if (S.view === 'squad' && ticket === S.feedRequest && !S.feedSig) $('feed-stream').textContent = '协作记录暂时无法读取，正在重试…';
      });
  }

  /* 群聊发话：@对象 → POST /prompt，600ms 后主动刷新群聊流 */
  function sendFeedMsg() {
    var inp = $('feed-input');
    var text = inp.value.replace(/\s+$/, '');
    if (!text) return;
    var pid = $('feed-target').value || S.feedTarget;
    if (!pid) { toast('先选发送对象'); return; }
    inp.value = '';
    autoGrow(inp);
    post('/api/panes/' + encodeURIComponent(pid) + '/prompt', { text: text })
      .then(function () {
        toast('已在群里发出');
        setTimeout(function () {
          if (S.view === 'squad') { S.feedSig = null; S.feedLastFetch = 0; renderFeed(); }
        }, 600);
      })
      .catch(function (e) { toast('发送失败: ' + e.message); });
  }

  function bindFeedComposer() {
    var inp = $('feed-input');
    $('feed-send').onclick = sendFeedMsg;
    inp.addEventListener('keydown', function (ev) {
      if (ev.isComposing) return; // 输入法组字回车不误发
      if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); sendFeedMsg(); }
    });
    inp.addEventListener('input', function () { autoGrow(inp); });
  }

  /* ---------------- WebSocket ---------------- */

  function setConn(ok) {
    $('conn').className = 'conn ' + (ok ? 'on' : 'off');
  }

  function connectWS() {
    var proto = location.protocol === 'https:' ? 'wss' : 'ws';
    var ws;
    try {
      ws = new WebSocket(proto + '://' + location.host + '/ws/live');
    } catch (e) { setConn(false); return; }
    S.ws = ws;
    ws.onopen = function () {
      S.wsOk = true; setConn(true);
      ws.send(JSON.stringify({ type: 'watch', pane_id: S.paneId }));
    };
    ws.onclose = function (ev) {
      S.wsOk = false; setConn(false);
      if (ev && ev.code === 4401) { showLogin(); return; } // v0.6 会话失效
      setTimeout(connectWS, 2500);
    };
    ws.onerror = function () { S.wsOk = false; };
    ws.onmessage = function (ev) {
      var msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'snapshot') setSnapshot(msg.snapshot);
      else if (msg.type === 'pane' && msg.pane_id === S.paneId) { S.lastPush = Date.now(); renderPaneContent(msg); }
      else if (msg.type === 'error') toast('服务端: ' + msg.detail);
    };
  }

  /* 第 48b 班（README 四十.30.2 第 2 条）：选了格停在终端/分屏超过 8 秒没收到这一格的新内容 → 自动走一次 HTTP 取数（只补一次，不循环） */
  function armTermRetry() {
    if (S.termTimer) clearTimeout(S.termTimer);
    S.termTimer = setTimeout(function () {
      if ((S.view === 'term' || S.view === 'split') && S.paneId && (!S.current || S.termErr) && !S.termAutoRetried) {
        S.termAutoRetried = true;
        fetchPane(true);
      }
    }, 8000);
  }

  function fetchPane(forceTerm) {
    if (!S.paneId) return;
    var requested = S.paneId, before = S.current;
    api('/api/panes/' + encodeURIComponent(requested) + '/read?lines=300&format=ansi&source=' + S.termSource)
      .then(function (p) { if (requested === S.paneId && before === S.current) renderPaneContent(p, forceTerm); })
      .catch(function () { if (requested === S.paneId) { S.termErr = true; renderTerm(true); } });   // 第 48b 班：取数失败留痕再重画，不再静默
  }

  function pollFallback() {
    // 连接仍开但没有本席推送时也补读；不重发用户请求。
    if (S.wsOk) {
      if (S.paneId && (S.view === 'chat' || S.view === 'split') && Date.now() - S.lastPush > 1800) fetchPane();
      return;
    }
    api('/api/snapshot').then(setSnapshot).catch(function () { });
    fetchPane();
  }

  function renderPaneContent(payload, forceTerm) {
    S.current = payload;
    S.termErr = false;   // 第 48b 班：取到了就清掉出错标记
    syncOutbox(payload);
    if (S.view === 'chat') renderChat();
    else if (S.view === 'squad') renderFeed();
    else if (S.view === 'footman-grid') { /* 网格由 setSnapshot 增量驱动 */ }
    else if (S.view === 'split') { renderChat(); renderTerm(forceTerm); }
    else renderTerm(forceTerm);
    renderStageBar();
  }

  /* ---------------- 发送（多行 textarea＋斜杠补全） ---------------- */

  /* v0.24.1：人自己对席位发了话或下了命令（确认／拒绝、/clear、重启、启动引擎）＝要看最新——直接贴底重画 */
  function backToLatest() {
    renderChat(true);
    if (S.view === 'term' || S.view === 'split') renderTerm(true);
  }

  function sendPrompt(text, clearFirst, attachments) {
    var pid = S.paneId;
    if (!pid || (!text && !attachments)) return;
    var current = S.current || {}, queue = S.outbox[pid] || (S.outbox[pid] = []);
    var item = {text:text || '（附件）', key:Array.from(text.trim()).slice(0, 4000).join('').trim(),
      sid:current.session_id, count:(current.messages || []).filter(function(m) { return m.role === 'user'; }).length};
    queue.push(item);
    function redraw(force) {
      if (pid === S.paneId && (S.view === 'chat' || S.view === 'split')) renderChat(force);
    }
    function drop() {
      var items = S.outbox[pid], i = items.indexOf(item);
      if (i < 0) return false;
      items.splice(i, 1);
      redraw(false);
      return true;
    }
    redraw(true);
    var body = {text:text, clear_first:!!clearFirst};
    if (attachments) body.attachments = attachments;
    post('/api/panes/' + encodeURIComponent(pid) + '/prompt', body).then(function () {
      item.sent = true;
      if (attachments) {
        S.attach[pid] = (S.attach[pid] || []).filter(function (a) { return !attachments.includes(a.id); });
        if (pid === S.paneId) renderAttachRow();
      }
      if (/^\//.test(text.trim())) drop(); // 本地指令不一定产生 user 记录
      else if (S.outbox[pid].includes(item)) {
        redraw(false);
        setTimeout(function () {
          if (drop() && pid === S.paneId) toast('尚未看到会话回显，请查看终端确认，不要重复发送。');
        }, 30000);
      }
      if (pid === S.paneId) fetchPane();
    }, function (e) {
      if (!drop()) return;
      var inp = $('prompt-input');
      if (pid === S.paneId && !inp.value && text) { inp.value = text; autoGrow(inp); }
      toast(attachments ? uiUploadErrText(e) : '发送未确认：' + e.message);
    });
  }

  function sendKey(key) {
    if (!S.paneId) return;
    backToLatest(); // v0.24.1：人发了话，直接回到底部看最新
    post('/api/panes/' + encodeURIComponent(S.paneId) + '/keys', { key: key })
      .catch(function (e) { toast('按键失败: ' + e.message); });
  }

  function sendInput() {
    var inp = $('prompt-input');
    var text = inp.value.replace(/\s+$/, '');
    if (!text) return;
    inp.value = '';
    autoGrow(inp);
    hideSlash();
    sendPrompt(text, $('clear-first').checked);
  }

  function autoGrow(t) {
    t.style.height = 'auto';
    t.style.height = Math.min(140, t.scrollHeight) + 'px';
  }

  /* 斜杠补全：内置指令＋已开技能 */
  function buildSlashItems() {
    var items = [
      { name: '/clear', desc: '新会话清屏' },
      { name: '/effort low|medium|high|max', desc: '切思考程度' },
      { name: '/compact', desc: '压缩上下文' },
      { name: '/status', desc: '状态' }
    ];
    if (S.skills) {
      S.skills.skills.filter(function (s) { return s.enabled; }).forEach(function (s) {
        items.push({ name: '/' + s.id, desc: (s.category || '') + ' ' + (s.description || '').slice(0, 40) });
      });
    }
    S.slashItems = items;
  }

  function hideSlash() {
    $('slash-pop').hidden = true;
  }

  function renderSlash(q) {
    var pop = $('slash-pop');
    if (!q || q[0] !== '/') { hideSlash(); return; }
    var ql = q.toLowerCase();
    var hits = S.slashItems.filter(function (it) { return it.name.toLowerCase().indexOf(ql) >= 0; }).slice(0, 8);
    if (!hits.length) { hideSlash(); return; }
    pop.innerHTML = hits.map(function (it, i) {
      return '<div class="slash-item" data-i="' + i + '"><b>' + esc(it.name) + '</b> <span class="muted">' + esc(it.desc) + '</span></div>';
    }).join('');
    pop.hidden = false;
    Array.prototype.forEach.call(pop.querySelectorAll('.slash-item'), function (el) {
      el.onclick = function () {
        $('prompt-input').value = hits[+el.getAttribute('data-i')].name + ' ';
        hideSlash();
        $('prompt-input').focus();
      };
    });
  }

  /* ---------------- 快捷操作 ---------------- */

  function renderQuick() {
    var row = $('quick-row');
    row.innerHTML = '';
    var quick = (S.pack && S.pack.quick) || { '/clear': '清屏' };
    Object.keys(quick).forEach(function (cmd) {
      var b = document.createElement('button');
      b.innerHTML = esc(cmd) + '<span class="hint">' + esc(quick[cmd]) + '</span>';
      b.onclick = function () { sendPrompt(cmd, false); };
      row.appendChild(b);
    });
  }

  /* ---------------- Token 配额 ---------------- */

  function loadQuota(force) {
    return api('/api/quota' + (force ? '?refresh=1' : '')).then(function (q) {
      S.quota = q;
      renderQuota();
    }).catch(function (e) {
      $('quota-capsule').textContent = '⚡ 配额不可用';
    });
  }

  function barHtml(cell, title) {
    if (!cell) return '<div class="q-row muted">' + title + '：无数据</div>';
    var lv = cell.level || 'green';
    return '<div class="q-row"><b>' + title + '</b>' +
      '<span class="q-bar"><span class="q-fill lv-' + lv + '" style="width:' + Math.min(100, cell.used_pct || 0) + '%"></span></span>' +
      '已用 ' + cell.used_pct + '% · 剩 ' + cell.remaining_pct + '%' +
      ' · 用时 ' + cell.time_elapsed_pct + '%' +
      ' · diff ' + (cell.diff_pct > 0 ? '+' : '') + cell.diff_pct +
      ' · 重置 ' + esc(cell.reset_in_text) + '</div>';
  }

  function renderQuota() {
    var q = S.quota;
    var cap = $('quota-capsule');
    if (!q || !q.ok) { cap.textContent = '⚡ 配额不可用'; return; }
    cap.textContent = q.capsule || '⚡ GLM 配额';
    if (!S.quotaOpen) return;
    var seats = q.seats || {};
    var panel = $('quota-panel');
    panel.innerHTML =
      barHtml(q.five_hour, '5h 窗') +
      barHtml(q.weekly, '周窗') +
      '<div class="q-seats">沙箱累计：会话 ' + (seats.sessions || 0) +
      ' · 输入 ' + (seats.input || 0) + ' · 输出 ' + (seats.output || 0) +
      ' · 缓存读 ' + (seats.cache_read || 0) +
      ' · 上下文合计 ' + (seats.context_total || 0) + ' tok</div>' +
      '<div class="q-actions"><button id="q-refresh">手动刷新</button></div>';
    panel.hidden = false;
    $('q-refresh').onclick = function () { loadQuota(true); };
  }

  /* ---------------- v0.21 首页启动器 ---------------- */

  var LLM_CAPSULE_TEXT = {
    ready: '🟢 启动器·就绪', checking: '🟡 启动器·检测中', locked: '🟡 启动器·待解锁',
    unconfigured: '⚪ 启动器·未配置', error: '🔴 启动器·异常'
  };
  var LLM_DOT_CLASS = { ready: 'lv-green', checking: 'lv-yellow', locked: 'lv-yellow',
    unconfigured: 'lv-red', error: 'lv-red' };
  var LLM_STATE_TEXT = {
    ready: '就绪', checking: '检测中', locked: '待解锁', unconfigured: '未配置', error: '异常'
  };

  function loadLlm() {
    return api('/api/llm').then(function (st) {
      S.llm = st;
      renderLlm();
      // v0.23：第一次进来还没接入大模型 → 自动展开启动器（接入 API 在前，飞书与保险箱在后）
      if (st.state === 'unconfigured' && !S.llmAutoOpened) {
        S.llmAutoOpened = true;
        S.llmOpen = true;
        S.quotaOpen = false;
        $('quota-panel').hidden = true;
        $('llm-panel').hidden = false;
        renderLlm();
      }
    }).catch(function () {
      $('llm-capsule').textContent = '🚦 启动器不可用';
    });
  }

  function llmModelPlan(st) {
    if (!st) return '';
    if (st.model === 'auto') return '按角色分工（各席沿用默认模型）';
    return '全部席位同一个模型：' + st.model;
  }

  /* 第 50 班（README 四十.33.1）：预设卡统一渲染——#llm-panel 与向导第三步共用。
     卡面＝名称、一句说明、默认模型、拿密钥入口、大陆直连标签、费用口径（注 2026-12）；
     灰卡（disabled）不可选、常显「下一版开放」原因；「自定义」卡展开接口地址与手填模型。
     attr＝卡上的 data 属性名（面板 data-llm-preset／向导 data-wz-preset，量尺各认各的）。 */
  function llmPresets() {
    return (S.llm && S.llm.presets) || [];
  }
  function llmPresetById(id) {
    return llmPresets().find(function (p) { return p.id === id; }) || null;
  }
  function llmCardHtml(p, attr, selId) {
    var grey = !!p.disabled;
    var h = '<div class="ui-card llm-pcard' + (grey ? ' llm-pgrey' : '') + '" role="radio" tabindex="0"' +
      ' ' + attr + '="' + esc(p.id) + '" aria-checked="' + String(p.id === selId) + '"' +
      (grey ? ' aria-disabled="true"' : '') + '>';
    h += '<b>' + esc(p.label) + '</b>';
    if (p.desc) h += '<small>' + esc(p.desc) + '</small>';
    h += '<span class="llm-pmeta">' +
      (p.models && p.models.length ? '默认模型：' + esc(p.models[0]) + '｜' : '') +
      (p.cn_direct ? '大陆直连' : '需海外网络') +
      (p.pricing ? '｜' + esc(p.pricing) : '') + '</span>';
    if (p.key_url && !grey) h += '<a class="llm-pkey" href="' + esc(p.key_url) + '" target="_blank" rel="noopener">拿密钥 ↗</a>';
    if (grey) h += '<span class="llm-pgrey-reason">下一版开放：' + esc(p.disabled_reason || '') + '</span>';
    return h + '</div>';
  }
  function llmCardsHtml(attr, selId) {
    var out = llmPresets().map(function (p) { return llmCardHtml(p, attr, selId); }).join('');
    return out + '<div class="ui-card llm-pcard llm-pcustom" role="radio" tabindex="0" ' + attr +
      '="custom" aria-checked="' + String(selId === 'custom') + '"><b>自定义</b>' +
      '<small>自己填接口地址与模型名，懂行的人用</small>' +
      '<span class="llm-pmeta">上面几家都不合适时选这个</span></div>';
  }
  function llmMarkCards(attr, id) {
    Array.prototype.forEach.call(document.querySelectorAll('[' + attr + ']'), function (c) {
      c.setAttribute('aria-checked', String(c.getAttribute(attr) === id));
    });
  }
  /* 联动更新模型下拉：面板 #llm-model-select 无 auto 项（单一模式专用）；向导 #ui-wz-model 首项 auto */
  function llmFillModelSelect(sel, preset, keepAuto) {
    if (!sel) return;
    var models = (preset && preset.models) || [];
    sel.innerHTML = (keepAuto ? '<option value="auto">按角色分工（推荐）</option>' : '') +
      models.map(function (m) { return '<option value="' + esc(m) + '">' + esc(m) + '</option>'; }).join('');
    if (keepAuto) { sel.value = 'auto'; return; }
    sel.value = models.length ? models[0] : '';
  }

  function renderLlm() {
    var st = S.llm;
    var cap = $('llm-capsule');
    if (!st || !st.state) { cap.textContent = '🚦 启动器加载中…'; return; }
    cap.textContent = LLM_CAPSULE_TEXT[st.state] || '🚦 启动器';
    // 通栏提示：未就绪才出（本页点过 ✕ 就不再出）
    var notify = $('llm-notify');
    if (!st.ready && !S.llmNotifyClosed && st.state !== 'checking') {
      var lines = {
        unconfigured: '大模型还没配置：贴 API 密钥、实测亮灯后席位才能干活',
        locked: '保险箱已上锁：解锁后将自动复验亮灯',
        error: '模型接口不可用：' + (st.detail || '未知原因')
      };
      $('llm-notify-text').textContent = lines[st.state] || '';
      notify.hidden = !$('llm-notify-text').textContent;
    } else {
      notify.hidden = true;
    }
    if (!S.llmOpen) return;
    // 状态灯＋一句原因
    $('llm-dot').className = 'llm-dot q-fill ' + (LLM_DOT_CLASS[st.state] || 'lv-yellow');
    $('llm-dot').style.display = 'inline-block';
    var srcText = st.source === 'env' ? '容器环境' : (st.source === 'launcher' ? '启动器' : '');
    $('llm-state-line').textContent = (LLM_STATE_TEXT[st.state] || st.state) +
      (srcText ? ' · 来源：' + srcText : '');
    $('llm-detail-line').textContent = st.detail || '';
    // 就绪态信息块
    var info = $('llm-ready-info');
    if (st.ready) {
      var single = st.model && st.model !== 'auto';
      info.innerHTML = '接口地址：' + esc(st.base_url || '—') +
        '<br>模型方案：' + esc(llmModelPlan(st)) +
        '<br>上次验证：' + esc(st.checked_at || '—') +
        '<br>空闲席位已自动重启；正忙的席位请稍后手动重启' +
        (single ? '<br>界面「模型」栏显示的是席位默认名，实际以启动器为准' : '');
      info.hidden = false;
      $('llm-retest-btn').hidden = false;
    } else {
      info.hidden = true;
      $('llm-retest-btn').hidden = true;
    }
    // 表单预填：预设卡渲染＋选中态；预设带出接口地址；单一模型模式回填模型名
    $('llm-presets').innerHTML = llmCardsHtml('data-llm-preset');
    var presets = st.presets || [];
    var preset = presets[0] || null;
    if (preset && !$('llm-base').value) $('llm-base').value = preset.base_url || '';
    if (!S.llmSelId) {   // 首次渲染定选中卡：按已填接口地址匹配，否则首家可直连（智谱）
      var curBase = ($('llm-base').value || '').trim();
      var hit = presets.find(function (p) { return !p.disabled && p.base_url === curBase; });
      S.llmSelId = hit ? hit.id : ((presets.find(function (p) { return !p.disabled; }) || {}).id || 'custom');
    }
    llmMarkCards('data-llm-preset', S.llmSelId);
    var sel = $('llm-model-select');
    if (!sel.options.length) llmFillModelSelect(sel, llmPresetById(S.llmSelId), false);
    if (st.model && st.model !== 'auto') {
      document.querySelector('input[name="llm-mode"][value="single"]').checked = true;
      $('llm-single-row').hidden = false;
      // 第 30 班：预填时下拉与手填框取同一个值（29 班建议——两个控件显示不一致容易让人犹豫；
      // options 填充后 sel.value 已自动是首项，旧判断 !sel.value 恒假、下拉永不回填）
      if (!$('llm-model-custom').value) {
        $('llm-model-custom').value = st.model;
        if (Array.prototype.some.call(sel.options, function (o) { return o.value === st.model; })) sel.value = st.model;
      }
    }
  }

  function llmErrText(e) {
    try {
      var d = JSON.parse(e && e.message || '{}').detail;
      if (d && typeof d === 'object') return d.hint || d.reason || JSON.stringify(d);
      if (d) return String(d);
    } catch (err) { /* 原样出 */ }
    return String(e && e.message || e);
  }

  function bindLlmPanel() {
    $('llm-capsule').onclick = function () {
      S.llmOpen = !S.llmOpen;
      $('llm-panel').hidden = !S.llmOpen;
      if (S.llmOpen) { S.quotaOpen = false; $('quota-panel').hidden = true; loadLlm(); }
    };
    $('llm-notify-go').onclick = function () {
      S.llmOpen = true; $('llm-panel').hidden = false; loadLlm();
    };
    $('llm-notify-x').onclick = function () {
      S.llmNotifyClosed = true; $('llm-notify').hidden = true;
    };
    $('llm-presets').onclick = function (ev) {   // 第 50 班（四十.33.1）：点卡联动 base＋模型下拉；灰卡不可选
      if (ev.target.closest('a')) return;   // 拿密钥链接照常跳转，不当选卡
      var c = ev.target.closest('[data-llm-preset]');
      if (!c || c.getAttribute('aria-disabled') === 'true') return;
      var id = c.getAttribute('data-llm-preset');
      S.llmSelId = id;
      llmMarkCards('data-llm-preset', id);
      if (id === 'custom') { var d = $('llm-adv'); if (d) d.open = true; $('llm-base').focus(); return; }
      var p = llmPresetById(id);
      if (p && p.base_url) $('llm-base').value = p.base_url;
      llmFillModelSelect($('llm-model-select'), p, false);
    };
    Array.prototype.forEach.call(document.querySelectorAll('input[name="llm-mode"]'), function (r) {
      r.addEventListener('change', function () {
        $('llm-single-row').hidden = document.querySelector('input[name="llm-mode"]:checked').value !== 'single';
      });
    });
    $('llm-save-btn').onclick = function () {
      var mode = document.querySelector('input[name="llm-mode"]:checked').value;
      var model = mode === 'auto' ? 'auto'
        : ($('llm-model-custom').value.trim() || $('llm-model-select').value);
      var body = {
        api_key: $('llm-key').value,
        base_url: $('llm-base').value.trim(),
        model: model
      };
      $('llm-save-btn').disabled = true;
      $('llm-msg').textContent = '正在保存并实测（最多约 40 秒）…';
      api('/api/llm', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body) }).then(function (st) {
        $('llm-key').value = '';   // 前端永不保存、永不回显密钥：提交后立即清空
        S.llm = st;
        renderLlm();
        var failed = st.relaunch_failed || [];
        $('llm-msg').textContent = (st.ready ? '实测通过，已亮灯' : '实测未通过：' + (st.detail || '')) +
          '；空闲席位已自动重启 ' + (st.restarted || 0) + ' 个，正忙 ' + (st.busy || 0) +
          ' 个请稍后手动重启。' +
          (failed.length ? '有 ' + failed.length + ' 个席位没重启成功（' +
            failed.map(function (f) { return f.label || f.pane_id; }).join('、') +
            '）：请到该席位里点「重启」，或再点一次「保存并测试」。' : '');
      }).catch(function (e) {
        $('llm-key').value = '';
        $('llm-msg').textContent = '失败：' + llmErrText(e);
      }).then(function () { $('llm-save-btn').disabled = false; });
    };
    $('llm-retest-btn').onclick = function () {
      $('llm-msg').textContent = '正在重新实测…';
      api('/api/llm/test', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: '{}' }).then(function (r) {
        $('llm-msg').textContent = r.ok ? '实测通过：模型接口可用。'
          : '未通过：' + (r.reason || '未知原因');
        loadLlm();
      }).catch(function (e) {
        $('llm-msg').textContent = '失败：' + llmErrText(e);
      });
    };
  }

  /* ---------------- 工单板 ---------------- */
  var WO_STATUS = {
    queued: '待执行', running: '执行中', blocked: '卡住', timeout: '已超时',
    receipt_pending: '待验收', optimize: '待复盘', accepted: '已通过', rejected: '已打回',
    failed: '已停试', unverified: '已复盘，待核实'
  };
  var WO_OP = {create:'新建工单', submit:'交回结果', block:'报告卡点', approve:'通过',
    return:'打回补做', stop:'停试', optimize:'提交复盘'};
  var WO_KIND = {add:'新增', correct:'修正', supplement:'补充', simplify:'简化', retire:'停用',
    reuse:'复用有效', unverified:'待核实'};
  var woRead = 0, woDraft = null;

  function canOpenOrder() {
    var web = S.woWeb;
    return !!(!S.woStale && web && web.seat && (web.can_direct || web.targets.length));
  }

  function loadWorkorders() {
    var seq = ++woRead;
    return api('/api/workorders').then(function (d) {
      if (seq !== woRead) return;
      S.woStale = false;
      S.woWeb = d.web || {};
      S.workorders = d.workorders || [];
      $('wo-access').textContent = S.woWeb.seat ? '固定代理席：' + S.woWeb.seat : '只读：没有授权代理席';
      $('wo-btn').textContent = '团队工单 (' + S.workorders.length + ')';
      renderWorkorders();
    }).catch(function () {
      if (seq !== woRead) return;
      S.woStale = true;
      $('wo-access').textContent = '刷新失败，当前记录可能已过期。请重试。';
      renderWorkorders();
    });
  }
  setInterval(function () {
    if (!document.hidden && !$('wo-drawer').hidden) loadWorkorders();
  }, 5000);

  function woLine(name, value) {
    return value == null || value === '' ? '' : '<div class="wo-line"><b>' + esc(name) + '：</b>' + esc(value) + '</div>';
  }
  function woAttempt(c) {
    var t = c.think || {}, wiki = t.wiki || {}, act = c.act, review = c.review;
    var result = {read:'已核对指定页', search:'命中 ' + wiki.hits + ' 页', no_match:'本次未命中', unavailable:'本库不可用'};
    var html = woLine('目标', t.goal) + woLine('取舍', t.tradeoff) + woLine('检索词', wiki.query) +
      woLine('查证', result[wiki.status]) + woLine('依据', wiki.page) + woLine('实际缺口', wiki.gap);
    if (act) html += woLine(act.blocked ? '卡点' : '执行结果', act.note) + woLine('实测', act.evidence) +
      woLine('偏差', act.deviation) + woLine('建议', act.suggestion);
    if (review) html += woLine(({approve:review.self_check ? '自检通过' : '验收通过', return:'打回', stop:'停试'})[review.verdict],
      review.actor + '：' + review.note);
    return html;
  }
  function woLoop(w) {
    var c = w.loop, o = c.optimize;
    var html = woLine('方式', (c.mode === 'direct' ? '队长直办' : '委派') + (c.complexity === 'simple' ? '（简单）' : '（复杂）')) +
      woLine('直办理由', c.reason) + woLine('验收席', c.reviewer) + woAttempt(c);
    if (c.retry) html += woLine('问题', c.retry.issue) + woLine('方法', c.retry.method) + woLine('变更依据', c.retry.change);
    if (w.status === 'blocked' && c.escalation) {
      html += woLine('停试', c.escalation.message || '同一问题已达失败上限，请报 J 决定后续处理。不要自行重试。');
    }
    if (w.status === 'receipt_pending' && c.complexity === 'complex') {
      html += woLine('独立验收', '请由验收席通过原生渠道核验，网页不能代为通过。');
    }
    if (o) {
      html += woLine('判断复盘', o.judgment) + woLine('行动复盘', o.action) + woLine(WO_KIND[o.kind], o.note) +
        woLine(o.duplicate ? '收件箱已有同条建议' : '已投收件箱', o.raw_path) + woLine('投递失败', o.raw_error);
    }
    if (c.history && c.history.length) {
      html += '<details><summary>查看之前的 ' + c.history.length + ' 轮</summary>' + c.history.map(function (h) {
        return '<h4>第 ' + esc(h.round) + ' 轮</h4>' + woAttempt(h) + woLine('当轮说明', h.last_note) +
          woLine('当轮方法', h.retry && h.retry.method) + woLine('回执', h.receipt_path);
      }).join('') + '</details>';
    }
    return html;
  }
  function woCard(w, index) {
    var actions = !S.woStale && w.native && S.woWeb.seat ? w.actions || [] : [];
    var state = WO_STATUS[w.status] || w.status, cycle = w.loop;
    if (w.status === 'blocked' && cycle && cycle.escalation) state = '已停试，需报 J';
    if (w.status === 'optimize') state = (cycle && cycle.review && cycle.review.verdict === 'stop' ? '已停试' : '成果已通过') + '，待复盘';
    if (w.status === 'accepted' && cycle) state = '已通过并复盘';
    return '<article class="wo-card" data-wo-index="' + index + '">' +
      '<div class="wo-top"><b>' + esc(w.id) + (w.native ? ' 第 ' + esc(w.round) + ' 轮' : '') + '</b>' +
      '<span class="wo-status ' + (actions.length ? 'wo-running' : 'wo-queued') + '">' + esc(state) + '</span></div>' +
      '<div class="wo-route">' + esc(w.from_label || '?') + ' → ' + esc(w.workspace_label || '') + '/' + esc(w.to_label || '?') + '</div>' +
      '<div class="wo-title">' + esc(w.title) + '</div>' +
      (w.body && w.body !== w.title ? '<div class="wo-body">' + esc(w.body) + '</div>' : '') +
      (cycle ? woLoop(w) : woLine('流程', w.native ? '旧工单' : '历史记录（只读）')) +
      (w.note && !(cycle && [cycle.act, cycle.review, cycle.optimize].some(function (a) { return a && a.note === w.note; })) ? woLine('备注', w.note) : '') +
      '<div class="wo-actions">' + (w.to_pane_id ? '<button type="button" data-wo-op="goto">跳转到工位</button>' : '') +
      actions.map(function (op) {
        if (!Object.hasOwn(WO_OP, op)) return '';
        var label = op === 'optimize' && cycle && cycle.optimize ? '重试投递' : WO_OP[op];
        return '<button type="button" data-wo-op="' + op + '">' + label + '</button>';
      }).join('') + '</div></article>';
  }
  function renderWorkorders() {
    $('wo-new').hidden = !!woDraft || !canOpenOrder();
    if (woDraft) { refreshWoDraft(); return; } // polling must never remount an active form
    var list = $('wo-list');
    var html = S.workorders.length ? S.workorders.map(woCard).join('') :
      '<p>' + (canOpenOrder() ? '还没有工单。选择“新建工单”开始派单。' : '暂无工单。') + '</p>';
    if (list._html !== html) { list.innerHTML = html; list._html = html; }
  }

  function woInput(name, label, value, optional) {
    return '<label>' + label + '<textarea name="' + name + '" rows="2"' + (optional ? '' : ' required') + '>' + esc(value) + '</textarea></label>';
  }
  function woSelect(name, label, values, selected) {
    return '<label>' + label + '<select required name="' + name + '">' + Object.keys(values).map(function (key) {
      return '<option value="' + key + '"' + (selected === key ? ' selected' : '') + '>' + esc(values[key]) + '</option>';
    }).join('') + '</select></label>';
  }
  function woSeats(name, label, rows) {
    var values = {'': rows.length ? '请选择' : '没有符合条件的已绑定席位'};
    rows.forEach(function (t, i) { values['seat' + i] = t.seat + '（' + t.label + '）'; });
    return woSelect(name, label, values);
  }
  function woBasis(retry) {
    var methods = retry ? {keep:'复核上一轮依据'} : {};
    methods.page = '读取本库页面'; methods.query = '检索本库';
    return woSelect('basis', '查证方式', methods) +
      '<div data-when="page">' + woInput('page', '页面相对路径（notes/ 下的 .md 文件）') + '</div>' +
      '<div data-when="query">' + woInput('query', '检索关键词') + woInput('gap', '实际缺口（仅无命中或库不可用时填写）', '', true) + '</div>' +
      '<div data-when="change">' + woInput('tradeoff', '为什么这样做，有何取舍') + '</div>';
  }
  function woRetryFields(retry) {
    return '<details><summary>' + (retry ? '更换问题或方法（留空沿用）' : '标明问题和方法（可选）') + '</summary>' +
      woInput('issue', '问题', '', true) + woInput('method', '方法', '', true) +
      (retry ? woInput('change', '换问题或方法时，说明实质变化', '', true) : '') + '</details>';
  }
  function woFields(w, op, text, web) {
    if (op === 'create') {
      var modes = {assign:'委派执行'};
      if (web.can_direct) modes.direct = '队长直办';
      return woSelect('mode', '执行方式', modes) + '<div data-when="assign">' + woSeats('target', '执行席', web.targets) + '</div>' +
        woSelect('complexity', '验收要求', {complex:'复杂，须在原生渠道独立验收', simple:'简单，可客观核对'}) +
        '<div data-when="direct">' + woInput('reason', '为什么需要直办') + '</div>' +
        '<div data-when="reviewer">' + woSeats('reviewer', '非作者验收队长', web.reviewers) + '</div>' +
        woInput('title', '任务内容', text) + woInput('goal', '真正要达成的目标') + woBasis(false) + woRetryFields(false);
    }
    if (op === 'optimize') {
      var c = w.loop, held = c.optimize, choices = {'':'请选择本轮结论'};
      if (c.act) ['add','correct','supplement','simplify','retire'].forEach(function (k) { choices[k] = WO_KIND[k] + '，投本库收件箱'; });
      if (c.review && c.review.verdict === 'approve' && c.think.wiki.page) choices.reuse = '复用有效，复核原依据';
      choices.unverified = '待核实，保留依据';
      return (held ? '<p>投递尚未成功。修复收件箱后可原样重试，不能改判。</p>' : '') +
        woInput('judgment', '原判断是否成立', held && held.judgment) + woInput('action_review', '行动效果和改进方向', held && held.action) +
        woSelect('kind', '知识处理', choices, held ? held.kind : '') + woInput('note', '具体建议或判断依据', held && held.note);
    }
    var receipt = op === 'submit' || op === 'block';
    var fields = woInput('note', {submit:'执行结果', block:'受阻原因', approve:'验收依据', return:'打回依据和补做要求', stop:'停试依据'}[op]);
    if (receipt && w.loop) fields += woInput('evidence', '实际检查和证据') + woInput('deviation', '和预期或知识依据的偏差') + woInput('suggestion', '改进建议');
    if (op === 'return' && w.loop) fields += woBasis(true) + woRetryFields(true);
    if (op === 'stop') fields += '<p>停试不会记作通过，原发席仍须复盘。</p>';
    if (op === 'approve' && w.loop) fields += '<p>成果通过后，原发席仍须复盘。</p>';
    return fields;
  }
  function woVisibility(form) {
    var f = form.elements, basis = f.basis && f.basis.value, direct = f.mode && f.mode.value === 'direct';
    var show = {direct:direct, assign:!direct, reviewer:direct && f.complexity.value === 'complex',
      page:basis === 'page', query:basis === 'query', change:basis !== 'keep'};
    form.querySelectorAll('[data-when]').forEach(function (row) {
      row.hidden = !show[row.dataset.when];
      row.querySelectorAll('textarea,select').forEach(function (el) { el.disabled = row.hidden; });
    });
    if (f.mode) $('wo-save').textContent = direct ? '登记直办' : '确认派单';
  }
  function refreshWoDraft() {
    var d = woDraft, w = d.order;
    var latest = w && S.workorders.find(function (x) { return x.id === w.id; });
    var stale = S.woStale || JSON.stringify(S.woWeb) !== JSON.stringify(d.web) ||
      (w && (!latest || latest.round !== w.round || latest.status !== w.status ||
      !latest.actions.includes(d.op) || JSON.stringify(latest.loop) !== JSON.stringify(w.loop)));
    $('wo-stale').textContent = stale ? '工单、授权或连接已变化。草稿已保留，请核对后重新打开。' : '';
    $('wo-save').disabled = !!(stale || d.busy);
    $('wo-cancel').disabled = !!d.busy;
    return !stale && !d.busy;
  }
  function closeWoDraft() {
    woDraft = null;
    $('wo-editor').hidden = true;
    $('wo-editor').innerHTML = '';
    $('wo-list').hidden = false;
    renderWorkorders();
  }
  function editWorkorder(w, op, text) {
    $('wo-drawer').hidden = false;
    if (woDraft) { $('wo-notice').textContent = '已保留上次的草稿。请先完成或取消。'; return; }
    if (w ? !w.native || !w.actions.includes(op) || S.woStale : !canOpenOrder()) return;
    var form = $('wo-editor');
    var web = S.woWeb;
    woDraft = {order:w, op:op, web:web, busy:false};
    $('wo-new').hidden = $('wo-list').hidden = true;
    $('wo-notice').textContent = '';
    form.hidden = false;
    var held = op === 'optimize' && w.loop.optimize;
    form.innerHTML = '<h3>' + WO_OP[op] + '</h3>' + (w ? woLine('工单', w.id + ' 第 ' + w.round + ' 轮') +
      '<details><summary>' + esc(w.title) + '</summary>' + woLine('任务', w.body) + (w.loop ? woLoop(w) : woLine('备注', w.note)) + '</details>' : '') +
      '<fieldset>' + woFields(w, op, text, web) + '</fieldset>' +
      '<div id="wo-stale" role="status"></div><div id="wo-error" role="alert"></div>' +
      '<div class="wo-actions"><button id="wo-save" type="submit">' + (held ? '原样重试投递' : WO_OP[op]) +
      '</button><button id="wo-cancel" type="button">取消</button></div>';
    form.querySelector('fieldset').disabled = !!held;
    form.onchange = function () { woVisibility(form); };
    form.onsubmit = function (ev) { ev.preventDefault(); saveWorkorder(form); };
    $('wo-cancel').onclick = closeWoDraft;
    woVisibility(form);
    refreshWoDraft();
    form.scrollTop = 0;
    form.querySelector('textarea:enabled, select:enabled, button:enabled').focus();
  }
  function woPayload(d, fields) {
    var w = d.order;
    if (d.op === 'optimize' && w.loop.optimize) {
      var held = w.loop.optimize;
      fields = {judgment:held.judgment, action_review:held.action, note:held.note, kind:held.kind};
    }
    delete fields.basis;
    ['issue', 'method', 'change'].forEach(function (k) { if (!fields[k]) delete fields[k]; });
    if (w) return Object.assign(fields, {id:w.id, round:w.round, action:d.op});
    fields.dispatch = true;
    if (fields.target) fields.to_pane_id = d.web.targets[Number(fields.target.slice(4))].pane_id;
    if (fields.reviewer) fields.reviewer = d.web.reviewers[Number(fields.reviewer.slice(4))].seat;
    delete fields.target;
    return fields;
  }
  function saveWorkorder(form) {
    if (!refreshWoDraft()) return;
    var d = woDraft, data = woPayload(d, Object.fromEntries(new FormData(form)));
    d.busy = true;
    form.querySelector('fieldset').disabled = true;
    refreshWoDraft();
    $('wo-error').textContent = '';
    $('wo-notice').textContent = '正在提交，请勿重复操作…';
    (d.order ? patch : post)('/api/workorders', data).then(function (r) {
      var w = r.workorder;
      S.workorders = [w].concat(S.workorders.filter(function (x) { return x.id !== w.id; }));
      closeWoDraft();
      var paused = w.status === 'blocked' && w.loop && w.loop.escalation;
      $('wo-notice').textContent = r.warning || w.id + '：' + (paused ? '已停试，需报 J' : WO_STATUS[w.status] || w.status);
      loadWorkorders();
    }).catch(function (err) {
      d.busy = false;
      form.querySelector('fieldset').disabled = !!(d.op === 'optimize' && d.order.loop.optimize);
      var message = err.message;
      try { message = JSON.parse(message).detail || message; } catch (_) { /* plain response */ }
      $('wo-error').textContent = typeof message === 'string' ? message : '请核对必填内容和本轮工单。';
      $('wo-notice').textContent = '';
      refreshWoDraft();
      loadWorkorders();
    });
  }

  /* ---------------- 战队编排 ---------------- */

  function addFootman(wsId) {
    // v0.5：加兵默认直接拉起真引擎，扩编即战力
    toast('正在拉起真引擎…');
    post('/api/workspaces/' + encodeURIComponent(wsId) + '/footman', {
      engine: 'tao', model: 'glm-5.3-flash[1m]', effort: 'max'
    }).then(function (r) {
      toast('已扩编 ' + r.label + '（' + r.pane_id + '），真引擎已拉起');
      api('/api/snapshot').then(setSnapshot);
    }).catch(function (e) { toast('扩编失败: ' + e.message); });
  }

  /* v0.4 新建空间 4 选 1 模式卡片：选不同模式动态只显示对应字段 */
  var WS_MODES = [
    ['team', '👑 组队模式'], ['solo', '🔧 单独模式'],
    ['resident', '🏠 常驻服务坞'], ['shell', '⌨ 纯终端区']
  ];

  function openNewWorkspace(mode) {
    mode = mode || 'team';
    var modal = $('modal');
    function modeCards() {
      return '<div class="mode-grid">' + WS_MODES.map(function (m) {
        return '<button class="mode-card' + (m[0] === mode ? ' on' : '') +
          '" data-nwmode="' + m[0] + '">' + m[1] + '</button>';
      }).join('') + '</div>';
    }
    function fields() {
      // 默认席名＝下一个没用过的 cap<N>／solo<N>（从快照工作空间标签取最大号＋1）；用户仍可改
      function nextLabel(prefix) {
        var wss = (S.snapshot && S.snapshot.workspaces) || [];
        var max = 0;
        wss.forEach(function (w) {
          var m = new RegExp('^' + prefix + '(\\d+)$', 'i').exec(w.label || '');
          if (m) max = Math.max(max, parseInt(m[1], 10) || 0);
        });
        return prefix + (max + 1);
      }
      var eng = '<label>引擎</label><select id="nw-cap">' +
        '<option value="tao">立即启动真引擎（默认）</option>' +
        '<option value="stopped">休眠待命（0 内存，发消息自动唤醒）</option></select>';
      if (mode === 'team') {
        return '<label>组队名（如 cap2）</label><input id="nw-label" placeholder="cap2" value="' + nextLabel('cap') + '">' +
          '<label>队长引擎</label><select id="nw-cap"><option value="tao">立即启动真引擎（默认）</option><option value="stopped">休眠待命（0 内存，发消息自动唤醒）</option></select>' +
          '<label>初始兵数（0~4）</label><select id="nw-fc"><option>0</option><option selected>1</option><option>2</option><option>3</option><option>4</option></select>';
      }
      if (mode === 'solo') {
        return '<label>单独席名（如 solo2）</label><input id="nw-label" placeholder="solo2" value="' + nextLabel('solo') + '">' + eng;
      }
      if (mode === 'resident') {
        return '<label>常驻坞名（如 Dock）</label><input id="nw-label" placeholder="Dock">' +
          '<label>初始常驻席名（逗号分隔）</label><input id="nw-tabs" value="vnc,wiki,mechanics">';
      }
      return '<label>终端区名（如 Lab2）</label><input id="nw-label" placeholder="Lab2">' +
        '<label>初始终端名（逗号分隔，可空）</label><input id="nw-tabs" placeholder="如 term1,term2">';
    }
    function render() {
      modal.hidden = false;
      modal.innerHTML = '<div class="modal-card"><h3>＋ 新建空间</h3>' + modeCards() + fields() +
        '<div class="modal-actions"><button id="nw-go">创建</button><button id="nw-cancel" class="ghost">取消</button></div></div>';
      Array.prototype.forEach.call(modal.querySelectorAll('[data-nwmode]'), function (b) {
        b.onclick = function () { mode = b.getAttribute('data-nwmode'); render(); };
      });
      $('nw-cancel').onclick = function () { modal.hidden = true; modal.innerHTML = ''; };
      $('nw-go').onclick = function () {
        var label = (($('nw-label') || {}).value || '').trim();
        if (!label) { toast('请输入空间名'); return; }
        var body = { label: label, ws_type: mode };
        if ($('nw-cap')) body.engine = $('nw-cap').value;
        if (mode === 'team') {
          if ($('nw-fc')) body.footman_count = parseInt($('nw-fc').value, 10) || 0;
        } else if (mode === 'solo') {
          body.initial_tabs = [label]; // 单独模式固定单席：显式提交主席，不读副席输入
        } else {
          var tabs = (($('nw-tabs') || {}).value || '')
            .split(',').map(function (s) { return s.trim(); }).filter(Boolean);
          if (tabs.length) body.initial_tabs = tabs;
        }
        post('/api/workspaces', body).then(function () {
          modal.hidden = true; modal.innerHTML = '';
          toast('空间 ' + label + '（' + mode + '）已创建');
          api('/api/snapshot').then(setSnapshot);
        }).catch(function (e) { toast('创建失败: ' + e.message); });
      };
    }
    render();
  }

  /* v0.4 ＋ 平行席 / ＋ 加常驻席 / ＋ 新终端：向 solo/resident/shell 追加平级席位 */
  function addSeatDialog(ws, stype) {
    if (stype === 'solo') {
      toast('单独模式不能新增席位；已有席位和历史仍可使用');
      return;
    }
    if (stype !== 'resident' && stype !== 'shell') return; // 其它不支持类型一律不进入创建
    var modal = $('modal');
    var title = stype === 'solo' ? '＋ 平行席（' + ws.label + '）' :
      stype === 'resident' ? '＋ 加常驻席（' + ws.label + '）' : '＋ 新终端（' + ws.label + '）';
    var ph = stype === 'solo' ? '如 helper2' : stype === 'resident' ? '如 Watch' : '如 term2';
    modal.hidden = false;
    modal.innerHTML = '<div class="modal-card"><h3>' + esc(title) + '</h3>' +
      '<label>席名</label><input id="as-label" placeholder="' + ph + '">' +
      '<div class="modal-actions"><button id="as-go">创建</button><button id="as-cancel" class="ghost">取消</button></div></div>';
    $('as-cancel').onclick = function () { modal.hidden = true; modal.innerHTML = ''; };
    $('as-go').onclick = function () {
      var label = $('as-label').value.trim();
      if (!label) { toast('请输入席名'); return; }
      post('/api/workspaces/' + encodeURIComponent(ws.workspace_id) + '/seat', {
        label: label, engine: stype === 'shell' ? 'shell' : 'tao',
        model: 'glm-5.3-flash[1m]', effort: 'max'
      }).then(function (r) {
        if (stype !== 'shell') toast('正在拉起真引擎…');
        modal.hidden = true; modal.innerHTML = '';
        toast('已创建席位 ' + r.label + '（' + r.pane_id + '）');
        api('/api/snapshot').then(setSnapshot);
      }).catch(function (e) { toast('创建失败: ' + e.message); });
    };
  }

  /* ---------------- 历史会话 ---------------- */

  function loadHistory() {
    if (!S.paneId) return;
    /* 四十.26.2（19.7 订正）：弹层只列这一席自己的——数据从按工作目录的 sessions 换成 seat 接口；
       点一条照旧走原来的历史回看（S.historyMode、返回实时、跟随底部），两把专业模式量尺靠这条路 */
    api('/api/conversations?archived=1&seat=' + encodeURIComponent(S.paneId)).then(function (d) {
      S.historyList = null;
      var modal = $('modal');
      var rows = (d.items || []).map(function (s) {
        var mark = s.state === 'current' ? ' <span class="wo-status wo-running">当前</span>'
          : (s.legacy ? ' <span class="muted">更早的对话</span>' : '');
        return '<div class="hist-row" data-sid="' + esc(s.session_id) + '">' +
          '<b>' + esc(s.title || s.session_short_id) + '</b> ' + mark +
          '<span class="muted"> ' + esc(s.mtime_text || '') + '</span>' +
          '<div class="muted small">' + esc(s.first_user || '（无用户消息）') + '</div></div>';
      }).join('');
      modal.hidden = false;
      modal.innerHTML = '<div class="modal-card"><h3>📜 历史会话（只读回看）</h3>' +
        (rows || '<div class="muted">这一席还没有历史会话</div>') +
        '<div class="modal-actions"><button id="hs-close" class="ghost">关闭</button></div></div>';
      $('hs-close').onclick = function () { modal.hidden = true; modal.innerHTML = ''; };
      Array.prototype.forEach.call(modal.querySelectorAll('[data-sid]'), function (el) {
        el.onclick = function () {
          api('/api/panes/' + encodeURIComponent(S.paneId) + '/sessions/' + el.getAttribute('data-sid'))
            .then(function (d2) {
              S.historyMode = true; S.historyList = d2;
              modal.hidden = true; modal.innerHTML = '';
              setView('chat');
              renderChat(true); // v0.24.1：进历史回看＝人要看这一份，强制重画并贴底
            }).catch(function (e) { toast('读取失败: ' + e.message); });
        };
      });
    }).catch(function (e) { toast('历史加载失败: ' + e.message); });
  }

  /* ---------------- Ctrl+K 命令面板 ---------------- */

  function openPalette() {
    S.paletteOpen = true;
    var pal = $('palette');
    pal.hidden = false;
    $('palette-input').value = '';
    renderPalette('');
    $('palette-input').focus();
  }
  function closePalette() {
    S.paletteOpen = false;
    $('palette').hidden = true;
  }

  function paletteItems(q) {
    var items = [];
    var simpleHere = uiSimple();   // 第 47 班甲后半（A5）：「跳转」在简洁模式不列帮手席；专业模式一字不动
    (S.snapshot ? S.snapshot.panes : []).forEach(function (p) {
      if (simpleHere && p.role_type === 'footman') return;
      items.push({ t: '跳转', label: (p.ws_label || '') + '/' + (p.label || p.pane_id), act: function () { selectPane(p.pane_id); } });
    });
    (S.snapshot ? S.snapshot.workspaces : []).forEach(function (w) {
      var t = wsTypeOf(w);
      if (t === 'team') {
        items.push({ t: '同屏', label: '👥 ' + w.label + ' 组队同屏', act: function () { openSquad(w.workspace_id); } });
        items.push({ t: '班组', label: '🛠 ' + w.label + ' footman 班组（2 列网格）', act: function () { openGrid(w.label, 'footman'); } });
        items.push({ t: '扩编', label: '＋ ' + w.label + ' 加一个 footman', act: function () { addFootman(w.workspace_id); } });
      } else if (t === 'solo') {
        items.push({ t: '一览', label: '⊞ ' + w.label + ' 全部一览（2 列网格）', act: function () { openGrid(w.label, 'all'); } });
      } else {
        items.push({ t: '一览', label: '⊞ ' + w.label + ' 全部一览（2 列网格）', act: function () { openGrid(w.label, 'all'); } });
        items.push({ t: '加席', label: '＋ ' + w.label + ' 加席位', act: function () { addSeatDialog(w, t); } });
      }
    });
    WS_MODES.forEach(function (m) {
      items.push({ t: '新建', label: m[1] + '（新建空间）', act: function () { openNewWorkspace(m[0]); } });
    });
    items.push({ t: '视图', label: '对话视图', act: function () { setView('chat'); } });
    items.push({ t: '视图', label: '对照分屏', act: function () { setView('split'); } });
    items.push({ t: '视图', label: '终端实况', act: function () { setView('term'); } });
    items.push({ t: '配额', label: '刷新 Token 配额', act: function () { loadQuota(true); } });
    items.push({ t: '工单', label: '打开工单板', act: function () { $('wo-drawer').hidden = false; loadWorkorders(); } });
    items.push({ t: '席位', label: '📜 历史会话（当前席位）', act: loadHistory });
    if (S.skills) {
      S.skills.skills.filter(function (s) { return s.enabled; }).slice(0, 20).forEach(function (s) {
        items.push({ t: '技能', label: '/' + s.id, act: function () {
          var inp = $('prompt-input');
          inp.value = '/' + s.id + ' ';
          inp.focus();
        } });
      });
    }
    if (!q) return items.slice(0, 14);
    var ql = q.toLowerCase();
    return items.filter(function (it) { return it.label.toLowerCase().indexOf(ql) >= 0; }).slice(0, 14);
  }

  function renderPalette(q) {
    var list = $('palette-list');
    var items = paletteItems(q);
    list.innerHTML = items.map(function (it, i) {
      return '<div class="pal-item" data-i="' + i + '"><span class="pal-type">' + esc(it.t) + '</span>' + esc(it.label) + '</div>';
    }).join('') || '<div class="muted" style="padding:10px">无匹配</div>';
    Array.prototype.forEach.call(list.querySelectorAll('.pal-item'), function (el) {
      el.onclick = function () { items[+el.getAttribute('data-i')].act(); closePalette(); };
    });
  }

  /* ---------------- 技能货架 ---------------- */

  var PORT_BADGE = { ready: '🟢 可直接用', partial: '🟡 轻适配', host_only: '🔴 依赖宿主' };

  function loadSkills() {
    return api('/api/skills').then(function (d) {
      S.skills = d;
      if (!d.total) hideSkillEntries();   // 没有可管理的技能（共享技能库不在、清单为空）就不显示入口
      $('skills-btn').textContent = '🧩 技能货架 (' + d.total + ')';
      $('skills-count').textContent = '共 ' + d.total + ' 项 · 开启 ' + d.enabled;
      fillCatSelect(); renderSkills(); buildSlashItems();
    }).catch(function (e) { toast('技能加载失败: ' + e.message); });
  }

  /* 没有可管理的技能时（/api/skills 回空清单，如不带共享技能库的纯净版）：技能货架的入口一律不显示——
     页头按钮、「工具」菜单里的「技能」、设置「功能」页的「技能」开关；抽屉收起。有技能时一切照旧。 */
  function hideSkillEntries() {
    $('skills-btn').hidden = true;
    document.querySelector('[data-shortcut="skills-btn"]').hidden = true;
    $('skills-drawer').hidden = true;
    UI_FEATURES = UI_FEATURES.filter(function (f) { return f.id !== 'skills'; });
    UI_TOOL_ITEMS = UI_TOOL_ITEMS.filter(function (it) { return it[0] !== 'skills'; });
    document.body.removeAttribute('data-feat-skills');
    $('ui-tools-btn').hidden = !(uiSimple() && UI_TOOL_ITEMS.some(function (it) { return uiFeatOn(it[0]); }));
    closeUiMenus();
    if (S.uiTab === 'features') renderUiFeatures();
  }

  function fillCatSelect() {
    var sel = $('skills-cat');
    if (sel.options.length > 1 || !S.skills) return;
    var cats = {};
    S.skills.skills.forEach(function (s) { cats[s.category] = 1; });
    Object.keys(cats).sort().forEach(function (c) {
      var o = document.createElement('option');
      o.value = c; o.textContent = c;
      sel.appendChild(o);
    });
  }

  function renderSkills() {
    if (!S.skills) return;
    var list = $('skills-list');
    var q = S.skillFilter.q.toLowerCase();
    var cat = S.skillFilter.cat;
    var items = S.skills.skills.filter(function (s) {
      if (cat && s.category !== cat) return false;
      if (!q) return true;
      return (s.id + ' ' + s.name + ' ' + s.description).toLowerCase().indexOf(q) >= 0;
    });
    var html = '';
    items.forEach(function (s) {
      html += '<div class="skill-card' + (s.enabled ? ' on' : '') + '" data-id="' + esc(s.id) + '">' +
        '<div class="skill-top"><span class="skill-name">' + esc(s.id) + '</span>' +
        '<span class="badge2 b-' + s.portability + '">' + (PORT_BADGE[s.portability] || s.portability) + '</span></div>' +
        '<div class="skill-desc">' + esc(s.description || '') + '</div>' +
        '<div class="skill-foot"><span class="skill-cat">' + esc(s.category) + '</span>' +
        '<span class="skill-actions">' +
        '<button class="skill-call" data-call="' + esc(s.id) + '">调用</button>' +
        '<label class="switch" title="开启/关闭该技能（对新开或重启的席位生效）">' +
        '<input type="checkbox" data-toggle="' + esc(s.id) + '"' + (s.enabled ? ' checked' : '') + '>' +
        '<span class="slider"></span></label>' +
        '</span></div></div>';
    });
    if (!items.length) html = '<div class="muted" style="padding:14px">没有匹配的技能</div>';
    list.innerHTML = html;
    Array.prototype.forEach.call(list.querySelectorAll('[data-call]'), function (btn) {
      btn.onclick = function () {
        var inp = $('prompt-input');
        inp.value = '/' + btn.getAttribute('data-call') + ' ';
        $('skills-drawer').hidden = true;
        inp.focus();
      };
    });
    Array.prototype.forEach.call(list.querySelectorAll('[data-toggle]'), function (chk) {
      chk.onchange = function () {
        var id = chk.getAttribute('data-toggle');
        post('/api/skills/' + encodeURIComponent(id) + '/toggle', { enabled: chk.checked })
          .then(function () {
            var item = S.skills.skills.find(function (x) { return x.id === id; });
            if (item) item.enabled = chk.checked;
            S.skills.enabled += chk.checked ? 1 : -1;
            $('skills-count').textContent = '共 ' + S.skills.total + ' 项 · 开启 ' + S.skills.enabled;
            buildSlashItems();
            toast('技能 ' + id + (chk.checked ? ' 已开启' : ' 已关闭') + '（新开/重启席位后生效）');
          })
          .catch(function (e) {
            chk.checked = !chk.checked;
            toast('切换失败: ' + e.message);
          });
      };
    });
  }

  function bindSkillsDrawer() {
    $('skills-btn').onclick = function () {
      var d = $('skills-drawer');
      d.hidden = !d.hidden;
      if (!d.hidden && !S.skills) loadSkills();
    };
    $('skills-close').onclick = function () { $('skills-drawer').hidden = true; };
    var tm;
    $('skills-search').oninput = function () {
      clearTimeout(tm);
      tm = setTimeout(function () {
        S.skillFilter.q = $('skills-search').value.trim();
        renderSkills();
      }, 180);
    };
    $('skills-cat').onchange = function () {
      S.skillFilter.cat = $('skills-cat').value;
      renderSkills();
    };
    Array.prototype.forEach.call(document.querySelectorAll('[data-bulk]'), function (btn) {
      btn.onclick = function () {
        var mode = btn.getAttribute('data-bulk');
        post('/api/skills/bulk', { mode: mode })
          .then(function (r) {
            toast('批量操作完成：' + mode + '（变更 ' + r.changed + ' 项）');
            return loadSkills();
          })
          .catch(function (e) { toast('批量操作失败: ' + e.message); });
      };
    });
  }

  /* ---------------- 启动与绑定 ---------------- */

  /* 第 48c 班（README 四十.31.2 第 1 条）：开独立终端窗口——48a「⌨ 查看终端」的内联四行原样搬进来，
     「⌨ 查看终端」与两张卡（提问卡兜底、等您处理）三处入口共用；被拦给提示，主页一切不动 */
  function openTermWindow() {
    var url = '/terminal';
    if (S.paneId) url += '?pane=' + encodeURIComponent(S.paneId);
    var win = window.open(url, '_blank', 'width=980,height=680');
    if (!win) toast('浏览器拦住了新窗口，请允许弹窗后重试');
  }

  function bindStatic() {
    bindDesktops();
    $('work-tools').onclick = function () {
      this.setAttribute('aria-expanded', String(document.body.toggleAttribute('data-tools')));
    };
    Array.prototype.forEach.call(document.querySelectorAll('#view-switch button'), function (b) {
      b.onclick = function () {
        var v = b.getAttribute('data-view');
        if (v === 'squad') {
          var p = currentPaneMeta();
          var ws = p ? (S.snapshot.workspaces.find(function (w) { return w.label === p.ws_label; })) : null;
          if (ws) openSquad(ws.workspace_id);
          else toast('先选一个席位再进同屏');
        } else setView(v);
      };
    });
    $('send-btn').onclick = sendInput;
    // DEV-TAO-4 一：停下＝后端发 Ctrl+C（幂等；空闲席多按无害）
    var sbtn = $('stop-btn');
    if (sbtn) sbtn.onclick = function () {
      var p = currentPaneMeta();
      if (!p) return;
      post('/api/panes/' + encodeURIComponent(p.pane_id) + '/stop', {})
        .then(function (r) {
          toast(r.turn_active ? '已发停下：本轮会中断，已产出内容保留' : '这位伙伴当前没有在生成（信号无害）');
        })
        .catch(function (e) { toast('停下失败: ' + e.message); });
    };
    var inp = $('prompt-input');
    inp.addEventListener('keydown', function (ev) {
      if (ev.isComposing) return; // 中文输入法选字回车不误发
      if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); sendInput(); }
    });
    inp.addEventListener('input', function () {
      autoGrow(inp);
      renderSlash(inp.value);
    });
    document.addEventListener('keydown', function (ev) {
      if ((ev.ctrlKey || ev.metaKey) && (ev.key === 'k' || ev.key === 'K')) {
        ev.preventDefault();
        if (S.paletteOpen) closePalette();
        else openPalette();
      } else if (ev.key === 'Escape') {
        if (S.paletteOpen) closePalette();
        hideSlash();
      }
    });
    $('palette-btn').onclick = openPalette;
    $('palette-input').addEventListener('input', function () {
      renderPalette($('palette-input').value.trim());
    });
    $('palette-input').addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        var first = $('palette-list').querySelector('.pal-item');
        if (first) first.click();
      }
    });
    $('palette-close').onclick = closePalette;
    $('quota-capsule').onclick = function () {
      S.quotaOpen = !S.quotaOpen;
      if (S.quotaOpen) { S.llmOpen = false; $('llm-panel').hidden = true; $('quota-panel').hidden = false; loadQuota(); }
      else $('quota-panel').hidden = true;
    };
    bindLlmPanel(); // v0.21 首页启动器（胶囊＋面板＋通栏提示）
    $('wo-btn').onclick = function () {
      var d = $('wo-drawer');
      d.hidden = !d.hidden;
      if (!d.hidden) loadWorkorders();
    };
    $('wo-close').onclick = function () { $('wo-drawer').hidden = true; };
    $('wo-reload').onclick = loadWorkorders;
    $('wo-new').onclick = function () { editWorkorder(null, 'create', ''); };
    $('wo-list').onclick = function (ev) {
      var btn = ev.target.closest('[data-wo-op]');
      if (!btn) return;
      var w = S.workorders[Number(btn.closest('[data-wo-index]').dataset.woIndex)];
      if (btn.dataset.woOp === 'goto') {
        selectPane(w.to_pane_id); $('wo-drawer').hidden = true;
      } else editWorkorder(w, btn.dataset.woOp);
    };
    $('hist-btn').onclick = loadHistory;
    $('clear-btn').onclick = function () {
      if (!S.paneId) return;
      post('/api/panes/' + encodeURIComponent(S.paneId) + '/clear', {})
        .then(function () { backToLatest(); toast('已发 /clear，终端与对话将同步切入新会话'); })
        .catch(function (e) { toast('清屏失败: ' + e.message); });
    };
    $('launch-btn').onclick = function () {
      if (!S.paneId) return;
      toast('正在拉起真实引擎…');
      post('/api/panes/' + encodeURIComponent(S.paneId) + '/launch-tao', {})
        .then(function (r) {   // DEV-TAO-7：读返回体——launched:false 被拒时说实话、不弹成功、不切回最新
          if (r && r.launched === false) { toast('未拉起：' + (r.reason || '旧引擎没退或没法确认席位状态，席位没动')); return; }
          backToLatest(); toast('真实引擎已拉起');
        })
        .catch(function (e) { toast('拉起失败: ' + e.message); });
    };
    $('restart-btn').onclick = function () {
      if (!S.paneId) return;
      toast('正在重启席位…');
      post('/api/panes/' + encodeURIComponent(S.paneId) + '/restart', {})
        .then(function (r) {   // DEV-TAO-7：读返回体——launched:false 被拒时说实话、不弹成功、不切回最新
          if (r && r.launched === false) { toast('未重启：' + (r.reason || '旧引擎没退或没法确认席位状态，席位没动')); return; }
          backToLatest(); toast('席位已重启');
        })
        .catch(function (e) { toast('重启失败: ' + e.message); });
    };
    $('close-btn').onclick = function () {
      if (!S.paneId) return;
      if (!confirm('确认关闭该席位（非核心席位）？')) return;
      api('/api/panes/' + encodeURIComponent(S.paneId), { method: 'DELETE' })
        .then(function () { toast('席位已关闭'); S.paneId = null; S.current = null; renderTerm(true); api('/api/snapshot').then(setSnapshot); })   // 第 48b 班：置空 paneId 同时清 current 并重画，不留旧内容
        .catch(function (e) { toast('关闭失败: ' + e.message); });
    };
    $('model-select').onchange = function () {
      if (!S.paneId || !$('model-select').value) return;
      post('/api/panes/' + encodeURIComponent(S.paneId) + '/config', { model: $('model-select').value })
        .then(function (r) { toast('模型切换已下发：' + JSON.stringify(r.changed)); })
        .catch(function (e) { toast('切模型失败: ' + e.message); });
    };
    $('effort-select').onchange = function () {
      if (!S.paneId || !$('effort-select').value) return;
      post('/api/panes/' + encodeURIComponent(S.paneId) + '/config', { effort: $('effort-select').value })
        .then(function (r) { toast('思考程度已切换：' + JSON.stringify(r.changed)); })
        .catch(function (e) { toast('切 effort 失败: ' + e.message); });
    };
    /* v0.24.1：两个「↓ 回到底部」按钮点＝贴底＋重画；对话栏的 scroll 事件走同一条贴底规则（终端栏的在 bindTermInput 里） */
    $('chat-scroll-bottom').onclick = function () {
      var cs = $('chat-stream');
      cs.scrollTop = cs.scrollHeight;
      $('chat-scroll-bottom').hidden = true;
      renderChat(true);
    };
    $('chat-stream').addEventListener('scroll', function () {
      var stream = $('chat-stream');
      if (!stream.clientHeight) return;
      S.followChat = isPinned(stream);
      onScrollFollow(stream, $('chat-scroll-bottom'), function () { renderChat(true); });
    });
    bindTermInput();
    bindVkeys();
    bindSkillsDrawer();
    bindMountDrawer(); // v0.8 挂载到桌面抽屉
    // 第 48c 班（README 四十.31.2 第 1 条、31.6 第 1 条）：独立终端窗由两卡入口调 openTermWindow()（提问卡兜底、等您处理）。
    // 第 53b 班（README 四十.35.1③）：简洁模式顶栏按钮改「查看屏幕」——与专业模式 #screen-btn 同链路
    // 新开独立屏幕窗（window.open('/screen','_blank','width=1280,height=760')），被拦给中文提示，主页一切不动。
    $('term-window-btn').onclick = function () {
      var w = null;
      try { w = window.open('/screen', '_blank', 'width=1280,height=760'); } catch (e) { w = null; }
      if (!w) toast('浏览器拦下了新窗口，请允许弹窗后再试');
    };
    bindFeedComposer(); // v0.5.1 群聊发话栏（Enter 发送 / Shift+Enter 换行 / isComposing 守卫）
    setInterval(function () { if (!document.hidden) { loadQuota(); loadLlm(); } }, 60000);
  }

  /* ---------------- v0.8 挂载到桌面抽屉（第 53d 班：只留 WSL2 本地直连——
     WinFsp/rclone 下载、安装包、脚本生成与当前挂载 UI 整块删；后端 WebDAV 接口保留不动，
     免得破坏旧单测与 Windows 包里仍在用的挂载脚本）
     UX20-4c：顶层按钮在真实点击的同步调用栈内直接请求本机打开（固定 tao-share://open，
     仅限本机 Windows 包入口）；浏览器能否唤起资源管理器网页无法确认，抽屉只作中性反馈与后备路径。 ---------------- */

  function isWindowsClient(nav) {
    if (nav.userAgentData && nav.userAgentData.platform === 'Windows') return true;
    return /Windows NT/.test(nav.userAgent || '');
  }

  function isLocalWindowsEntry(loc) {
    return loc.protocol === 'http:' &&
      ['127.0.0.1', 'localhost', '[::1]', '::1'].indexOf(loc.hostname) !== -1 &&
      loc.port === '8410';
  }

  function requestOpenShare() {           // UX20-4c：外部导航唯一出口（4b2 登记固定 URI，不拼路径不带参数），便于边界桩
    window.location.assign('tao-share://open');
  }

  function bindMountDrawer() {
    var d = $('mount-drawer');
    var status = $('mount-status');
    var local = $('mount-local-block');
    var MSG_REQUESTED = '已向本机 Windows 请求打开 Tao 工作文件夹。浏览器可能询问是否允许；网页无法确认文件夹是否打开。若没有反应，请运行本机 Tao 启动器后重试，或使用下方路径。';
    var MSG_FAILED = '浏览器未能发起打开请求。可运行本机 Tao 启动器后重试，或使用下方路径。';
    var MSG_UNSUPPORTED = '当前页面不在本机 Windows 的 Tao 入口，不能从这里打开这台服务器的文件夹。请在运行 Tao 的 Windows 电脑上，通过启动器打开本机工作台后再试。';
    $('mount-btn').onclick = function () {
      var isLocal = isWindowsClient(navigator) && isLocalWindowsEntry(window.location);
      if (isLocal) {
        try {
          requestOpenShare();             // 先发起，后展示反馈；同步栈内，不延后不轮询
          status.textContent = MSG_REQUESTED;
          local.hidden = false;
        } catch (e) {
          status.textContent = MSG_FAILED;
          local.hidden = false;           // 失败也保留可操作路径，不吞错冒成功
        }
      } else {
        status.textContent = MSG_UNSUPPORTED;
        local.hidden = true;              // 远程/非 Windows 入口：藏本地路径，防止误开另一实例目录
      }
      d.hidden = false;
    };
    $('mount-close').onclick = function () {
      d.hidden = true;
      $('mount-btn').focus();             // UX20-4c：焦点收回顶层按钮
    };
    /* 第 52 班：WSL2 直连路径一键复制；第 53d 班起抽屉里只剩这一条本地直连 */
    $('mount-wsl-copy').onclick = function () {
      copyText($('mount-wsl-path').textContent || '', '已复制工作文件夹路径');
    };
  }

  function copyText(text, okMsg) {
    if (!text) { toast('没有可复制内容'); return; }
    function fallback() { window.prompt('手动复制：', text); }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast(okMsg); }, fallback);
    } else fallback();
  }

  /* ---------------- v0.12 飞书面板 ---------------- */

  var feishuTimer = null;        // 5 秒状态轮询（抽屉打开期间）
  var feishuTtlTimer = null;     // 绑定码倒计时（1 秒步进）
  var feishuAskTimer = null;     // 试一试提问卡片结果轮询
  var feishuCodeDeadline = 0;    // 绑定码到期时刻（秒）
  var feishuPrevBound = null;    // 上一拍绑定态（用于「已绑定」toast 只弹一次）
  var feishuDutyFilled = false;  // 值班席位下拉只在打开时填一次（防打断红线）

  function feishuTyping() {
    var el = document.activeElement;
    return !!(el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') &&
      $('feishu-drawer').contains(el));
  }

  function bindFeishuDrawer() {
    $('feishu-btn').onclick = function () {
      var d = $('feishu-drawer');
      d.hidden = !d.hidden;
      if (!d.hidden) { fillFeishuDuty(); refreshFeishu(); startFeishuPoll(); refreshVaultPanel(); }
      else stopFeishuPoll();
    };
    $('feishu-close').onclick = function () {
      $('feishu-drawer').hidden = true;
      stopFeishuPoll();
    };
    // v0.13 凭据保险箱：解锁（口令只进本次请求，发完即清空输入框）/ 立即上锁
    $('vault-unlock-btn').onclick = function () {
      var inp = $('vault-pass');
      var pw = inp.value;
      if (!pw) { toast('先输入口令'); return; }
      inp.value = '';
      post('/api/secrets/unlock', { passphrase: pw }).then(function () {
        toast('保险箱已解锁，飞书通道加载中');
        refreshFeishu();
        refreshVaultPanel();
      }).catch(function (e) {
        toast('解锁失败：' + feishuErrMsg(e));
        refreshFeishu();
        refreshVaultPanel();
      });
    };
    $('vault-pass').addEventListener('keydown', function (ev) {
      if (ev.isComposing || ev.key !== 'Enter') return;
      ev.preventDefault();
      $('vault-unlock-btn').click();
    });
    $('vault-lock-btn').onclick = function () {
      if (!confirm('上锁后飞书长连接立即断开、内存凭据清空；再解锁需要主人口令。确定上锁？')) return;
      post('/api/secrets/lock', {}).then(function () {
        toast('已上锁');
        refreshFeishu();
        refreshVaultPanel();
      }).catch(function (e) { toast('上锁失败：' + feishuErrMsg(e)); });
    };
    $('feishu-code-btn').onclick = function () {
      post('/api/feishu/bind-code', {}).then(function (r) {
        feishuCodeDeadline = Date.now() / 1000 + (r.expires_in_s || 600);
        $('feishu-code').textContent = r.code;
        $('feishu-code-wrap').hidden = false;
        renderFeishuCodeTtl();
        if (!feishuTtlTimer) feishuTtlTimer = setInterval(renderFeishuCodeTtl, 1000);
      }).catch(function (e) { toast('绑定码生成失败：' + feishuErrMsg(e)); });
    };
    $('feishu-unbind').onclick = function () {
      if (!confirm('解绑后飞书收不到提醒也派不了任务；确定解绑？')) return;
      api('/api/feishu/bind', { method: 'DELETE' }).then(function () {
        toast('已解绑');
        refreshFeishu();
      }).catch(function (e) { toast('解绑失败：' + feishuErrMsg(e)); });
    };
    $('feishu-save').onclick = function () {
      var duty = ($('feishu-duty').value || '').split('|');
      post('/api/feishu/config', {
        duty_ws: duty[0] || '',
        duty_label: duty[1] || '',
        public_base_url: ($('feishu-url').value || '').trim(),
        notify_blocked: $('feishu-notify').checked
      }).then(function () {
        toast('设置已保存');
        refreshFeishu();
      }).catch(function (e) { toast('保存失败：' + feishuErrMsg(e)); });
    };
    $('feishu-test-send').onclick = function () {
      if (!feishuPrevBound) {
        toast('还没绑定主人：先在上面生成绑定码，主人发码完成绑定后再试');
        return;
      }
      post('/api/feishu/send', { text: '这是一条来自 AI 工作台的测试消息' })
        .then(function () { toast('已发出，去飞书看看'); })
        .catch(function (e) { toast('发送失败：' + feishuErrMsg(e)); });
    };
    $('feishu-test-ask').onclick = function () {
      if (!feishuPrevBound) {
        toast('还没绑定主人：先在上面生成绑定码，主人发码完成绑定后再试');
        return;
      }
      post('/api/feishu/ask', { question: '按钮能用吗？', options: ['能用', '不能'], timeout_s: 300 })
        .then(function (r) {
          var st = $('feishu-ask-state');
          st.hidden = false;
          st.textContent = '已发出，等你在飞书里点一下…';
          stopFeishuAskTimer();
          feishuAskTimer = setInterval(function () {
            api('/api/feishu/ask/' + encodeURIComponent(r.ask_id)).then(function (a) {
              if (a.status === 'answered') {
                st.textContent = '主人选了：' + a.answer;
                stopFeishuAskTimer();
              } else if (a.status === 'expired') {
                st.textContent = '这张卡片过期了（300 秒没人点）';
                stopFeishuAskTimer();
              }
            }).catch(function () { stopFeishuAskTimer(); });
          }, 3000);
        })
        .catch(function (e) { toast('卡片发送失败：' + feishuErrMsg(e)); });
    };
  }

  function feishuErrMsg(e) {
    var m = (e && e.message) || '';
    try {
      var d = JSON.parse(m);
      if (d && d.detail) m = d.detail;
    } catch (x) { /* 非 JSON 原样返回 */ }
    return m;
  }

  function startFeishuPoll() {
    stopFeishuPoll();
    feishuTimer = setInterval(function () {
      if (!$('feishu-drawer').hidden) refreshFeishu();
    }, 5000);
  }

  function stopFeishuPoll() {
    if (feishuTimer) { clearInterval(feishuTimer); feishuTimer = null; }
    if (feishuTtlTimer) { clearInterval(feishuTtlTimer); feishuTtlTimer = null; }
    stopFeishuAskTimer();
  }

  function stopFeishuAskTimer() {
    if (feishuAskTimer) { clearInterval(feishuAskTimer); feishuAskTimer = null; }
  }

  function fillFeishuDuty() {
    // 只在抽屉打开时填一次（含当前值回填）；轮询不重建设置区 DOM
    api('/api/snapshot').then(function (snap) {
      var sel = $('feishu-duty');
      var caps = (snap.panes || []).filter(function (p) { return p.role_type === 'captain'; });
      sel.innerHTML = caps.map(function (p) {
        var v = (p.ws_label || '') + '|' + (p.label || '');
        return '<option value="' + esc(v) + '">' + esc((p.ws_label || '') + '／' + (p.label || '')) + '</option>';
      }).join('') || '<option value="">（没有队长席位）</option>';
      return api('/api/feishu/status');
    }).then(function (st) {
      var v = ((st.duty && st.duty.ws) || '') + '|' + ((st.duty && st.duty.label) || '');
      var sel = $('feishu-duty');
      if (st.duty && Array.prototype.some.call(sel.options, function (o) { return o.value === v; })) {
        sel.value = v;
      }
      $('feishu-url').value = st.public_base_url || '';
      $('feishu-notify').checked = !!st.notify_blocked;
      feishuDutyFilled = true;
    }).catch(function () { feishuDutyFilled = false; });
  }

  function renderFeishuCodeTtl() {
    var left = Math.round(feishuCodeDeadline - Date.now() / 1000);
    var el = $('feishu-code-ttl');
    if (!el) return;
    if (left <= 0) {
      el.textContent = '已过期，请重新生成';
      if (feishuTtlTimer) { clearInterval(feishuTtlTimer); feishuTtlTimer = null; }
    } else {
      el.textContent = '有效期剩 ' + left + ' 秒';
    }
  }

  function renderVault(sec) {
    // 保险箱状态：只更新文本与 hidden，不重建含口令输入框的 DOM（防打断）
    var label = sec.state === 'unlocked' ? '已解锁'
      : (sec.state === 'locked' ? '待解锁' : '未配置');
    var line = '凭据保险箱：' + label;
    if (sec.state === 'locked') line += '（输入口令解锁飞书通道）';
    if (sec.state === 'unlocked') line += '（飞书已加载）';
    if (sec.state === 'unconfigured') line += '（等待管理员把凭据入库）';
    if (sec.passphrase_wrong_attempts > 0 && sec.state !== 'unlocked') {
      line += ' · 已错 ' + sec.passphrase_wrong_attempts + '/5 次';
    }
    $('vault-status').textContent = line;
    $('vault-unlock-row').hidden = sec.state !== 'locked';
    $('vault-lock-row').hidden = sec.state !== 'unlocked';
    var err = $('vault-error');
    if (err) {
      if (sec.lock_remaining_s > 0) {
        err.textContent = '口令连续错 5 次，锁定剩 ' + sec.lock_remaining_s + ' 秒';
        err.hidden = false;
      } else err.hidden = true;
    }
  }

  function refreshFeishu() {
    if ($('feishu-drawer').hidden) return;
    if (feishuTyping()) return; // 焦点在抽屉输入控件上：跳过本轮，防打断
    Promise.all([api('/api/feishu/status'), api('/api/secrets/status')]).then(function (rs) {
      var st = rs[0], sec = rs[1];
      // 状态文本节点（只更新 text，不重建含输入框/下拉的设置区）
      var conn = st.ws_state === 'up' ? '已连接'
        : (st.ws_state === 'connecting' ? '连接中' : (st.ws_state === 'error' ? '出错' : '未连接'));
      var vaultLabel = sec.state === 'unlocked' ? '已解锁'
        : (sec.state === 'locked' ? '待解锁' : '未配置');
      var line1 = '通道：' + (st.enabled ? '已启用' : (sec.state === 'locked' ? '待解锁' : '未配置凭据')) +
        ' · 连接：' + conn + (st.ws_state === 'error' && st.last_error ? '（' + st.last_error + '）' : '');
      var line2 = '主人：' + (st.bound ? ('已绑定：' + (st.bound_name || '主人')) : '未绑定');
      var line3 = '值班席位：' + ((st.duty && (st.duty.ws + '/' + st.duty.label)) || '—');
      var line4 = '在跑任务：' + (st.in_flight ? ('已 ' + Math.round(st.in_flight_seconds) + ' 秒') : '无');
      var line5 = '凭据保险箱：' + vaultLabel;
      $('feishu-status').textContent = line1 + '\n' + line2 + '\n' + line3 + '\n' + line4 + '\n' + line5;
      renderVault(sec);
      // 绑定视图切换（未绑 ↔ 已绑）；从未绑定变已绑 → toast 一次
      var bound = !!st.bound;
      if (feishuPrevBound === null) feishuPrevBound = bound;
      else if (bound && !feishuPrevBound) {
        toast('飞书已绑定');
        var w = $('feishu-code-wrap');
        if (w) w.hidden = true;
        if (feishuTtlTimer) { clearInterval(feishuTtlTimer); feishuTtlTimer = null; }
      }
      feishuPrevBound = bound;
      $('feishu-bind-unbound').hidden = bound;
      $('feishu-bind-bound').hidden = !bound;
      if (bound) {
        $('feishu-master').textContent = st.bound_name || '主人';
        $('feishu-bound-at').textContent = st.bound_at || '—';
      }
      // 保存失败等错误给人话（只更新文本节点）
      var err = $('feishu-error');
      if (err) {
        if (!st.enabled && sec.state === 'locked') {
          err.textContent = '通道待解锁：在上方「凭据保险箱」输入口令即可恢复';
          err.hidden = false;
        } else if (!st.enabled) {
          err.textContent = '通道未启用：凭据尚未入库（保险箱未配置）';
          err.hidden = false;
        } else err.hidden = true;
      }
    }).catch(function (e) {
      var el = $('feishu-status');
      el.textContent = '状态获取失败：' + feishuErrMsg(e);
    });
  }

  /* ---------------- v0.14 首次设置向导（密钥库：飞书凭据入库＋保险箱口令） ---------------- */

  var vaultWizSkipped = false; // 本页会话内「跳过」后不再自动弹（顶栏按钮随时再进）
  var vaultWizStep = 1;

  function vaultWizShow(step) {
    vaultWizStep = step;
    for (var i = 1; i <= 3; i++) {
      var st = $('vault-setup-step' + i);
      if (st) st.hidden = (i !== step);
      var dot = $('vault-setup-dot' + i);
      if (dot) dot.className = 'vdots' + (i === step ? ' on' : '');
    }
    var err = $('vault-setup-error');
    if (err) { err.hidden = true; }
  }

  function vaultWizClear() {
    // 口令与 Secret 只在请求体里走一次：提交／关闭后立即清空输入框，不写 localStorage
    ['vault-setup-app-id', 'vault-setup-app-secret',
     'vault-setup-pass1', 'vault-setup-pass2'].forEach(function (id) {
      var el = $(id);
      if (el) el.value = '';
    });
    ['vault-setup-test-out', 'vault-setup-pass-err', 'vault-setup-error',
     'vault-setup-busy'].forEach(function (id) {
      var el = $(id);
      if (el) { el.hidden = true; el.textContent = ''; }
    });
    var t = $('vault-setup-test-out');
    if (t) t.textContent = '测完再继续，也可以直接下一步。';
  }

  function vaultWizClose() {
    $('vault-setup-modal').hidden = true;
    vaultWizClear();
  }

  function openVaultSetup() {
    api('/api/vault/status').then(function (v) {
      if (v.state === 'locked') {
        toast('保险箱已配置但待解锁：请在「🔑 密钥库」面板输口令解锁');
        $('feishu-drawer').hidden = false;
        fillFeishuDuty(); refreshFeishu(); startFeishuPoll();
        return;
      }
      if (v.state === 'unlocked') { toast('保险箱已配置并解锁，无需再设'); return; }
      vaultWizClear();
      vaultWizShow(1);
      $('vault-setup-modal').hidden = false;
    }).catch(function (e) { toast('向导打开失败：' + e.message); });
  }

  function vaultSetupDoneText(r) {
    // v0.23：飞书可选；接入 API 时存进临时文件的密钥，建保险箱时自动搬进去
    var imported = !!(r && r.launcher_imported);
    var feishu = !!(r && r.feishu_enabled);
    if (imported && feishu) return '设置完成：API 密钥已搬进保险箱，飞书通道启动中';
    if (imported) return '设置完成：API 密钥已搬进保险箱';
    if (feishu) return '设置完成：密钥库已建好，飞书通道启动中';
    return '设置完成：密钥库已建好';
  }

  function bindVaultSetup() {
    $('vault-setup-btn').onclick = openVaultSetup;
    $('vault-setup-skip').onclick = function () {
      vaultWizSkipped = true;
      vaultWizClose();
    };
    $('vault-setup-next1').onclick = function () { vaultWizShow(2); };
    $('vault-setup-back2').onclick = function () { vaultWizShow(1); };
    $('vault-setup-back3').onclick = function () { vaultWizShow(2); };
    $('vault-setup-next2').onclick = function () {
      var id = $('vault-setup-app-id').value.trim();
      var sec_ = $('vault-setup-app-secret').value;
      // v0.23：飞书可选——不用飞书就都留空直接下一步
      if ((id === '') !== (sec_ === '')) { toast('App ID 和 App Secret 要填就都填；不用飞书就都留空'); return; }
      vaultWizShow(3);
      setTimeout(function () { var el = $('vault-setup-pass1'); if (el) el.focus(); }, 60);
    };
    $('vault-setup-test-btn').onclick = function () {
      var id = $('vault-setup-app-id').value.trim();
      var sec_ = $('vault-setup-app-secret').value;
      if (!id || !sec_) { toast('先填 App ID 和 App Secret 再测'); return; }
      var out = $('vault-setup-test-out');
      out.textContent = '正在测…';
      out.hidden = false;
      post('/api/vault/test-creds', { app_id: id, app_secret: sec_ })
        .then(function (r) {
          out.textContent = r.ok ? '✓ 测通了（code=' + r.code + '）'
            : '✗ 没测通（code=' + r.code + (r.msg ? '：' + r.msg : '') + '）';
        })
        .catch(function (e) {
          out.textContent = '✗ 测试失败：' + feishuErrMsg(e);
        });
    };
    $('vault-setup-pass2').addEventListener('keydown', function (ev) {
      if (ev.isComposing || ev.key !== 'Enter') return;
      ev.preventDefault();
      $('vault-setup-go').click();
    });
    $('vault-setup-go').onclick = function () {
      var p1 = $('vault-setup-pass1').value;
      var p2 = $('vault-setup-pass2').value;
      var perr = $('vault-setup-pass-err');
      perr.hidden = true;
      // v0.15.2：提交前先在前端过值校验（不含换行、长度 ≤ 4096），不过就不发请求
      var wid = $('vault-setup-app-id').value.trim();
      var wsec = $('vault-setup-app-secret').value;
      var werr = $('vault-setup-error');
      if (/[\r\n]/.test(wid) || wid.length > 4096 || /[\r\n]/.test(wsec) || wsec.length > 4096) {
        werr.textContent = '凭据值校验不过：不能含换行、长度 ≤ 4096';
        werr.hidden = false;
        return;
      }
      if (p1.length < 6) {
        perr.textContent = '口令至少 6 位'; perr.hidden = false; return;
      }
      if (p1 !== p2) {
        perr.textContent = '两遍口令不一致'; perr.hidden = false; return;
      }
      var busy = $('vault-setup-busy');
      busy.hidden = false;
      post('/api/vault/setup', {
        app_id: $('vault-setup-app-id').value.trim(),
        app_secret: $('vault-setup-app-secret').value,
        passphrase: p1
      }).then(function (r) {
        busy.hidden = true;
        vaultWizClose();
        toast(vaultSetupDoneText(r));
        if (!$('feishu-drawer').hidden) refreshFeishu();
      }).catch(function (e) {
        busy.hidden = true;
        // 失败立即清口令输入，防长时间停留
        $('vault-setup-pass1').value = '';
        $('vault-setup-pass2').value = '';
        var err = $('vault-setup-error');
        err.textContent = '设置失败：' + feishuErrMsg(e);
        err.hidden = false;
      });
    };
  }

  /* ---------------- v0.15.2 密钥库面板（代码表／扫描 wiki／待登记） ----------------
     红线：接口本就不回真值，前端也绝不另发 resolve 来「预览」；真值只在新登记的
     请求体里走一次。未解锁时列表区显示「请先解锁」（接口 423／409）。 */

  function refreshVaultPanel() {
    if ($('feishu-drawer').hidden) return;
    refreshVaultRefs();
    refreshVaultPending();
    refreshArchiveCount();
  }

  /* v0.22 档案库：密钥库面板「扫描 wiki」处显示档案件数（登记表数据行数，health 提供） */
  function refreshArchiveCount() {
    api('/api/health').then(function (r) {
      var el = $('vault-archive-count');
      if (el && typeof r.archive_count === 'number') {
        el.textContent = '档案库：' + r.archive_count + ' 件';
        el.hidden = false;
      }
    }).catch(function () { /* health 不可达时不动这一行 */ });
  }

  function vaultRefKindText(k) {
    return k === 'registered' ? '已登记真值'
      : (k === 'pattern' ? '高精度特征' : '键名提示');
  }

  function refreshVaultRefs() {
    api('/api/vault/refs').then(function (r) {
      var list = r.refs || [];
      $('vault-refs-locked').hidden = true;
      $('vault-refs-error').hidden = true;
      var box = $('vault-refs-list');
      if (!list.length) {
        box.innerHTML = '<div class="muted small">（代码表为空，用下方表单登记第一条）</div>';
        return;
      }
      box.innerHTML = list.map(function (ref) {
        return '<div class="vault-ref-row" data-name="' + esc(ref.name) + '">' +
          '<span class="vault-ref-name"><b>' + esc(ref.name) + '</b>' +
          (ref.builtin ? ' <span class="muted small">内置</span>' : '') +
          (ref.has_value ? '' : ' <span class="muted small">无值</span>') + '</span>' +
          '<span class="vault-ref-note muted small" data-role="note">' +
          esc(ref.note || '—') + '</span>' +
          '<span class="vault-ref-at muted small">' + esc(ref.added_at || '') + '</span>' +
          '<span class="vault-ref-ops">' +
          '<button class="ghost" data-act="note" title="只改备注，不动真值">备注</button>' +
          '<button class="ghost" data-act="del"' +
          (ref.builtin ? ' disabled title="内置条目不可删"' : '') + '>删除</button>' +
          '</span></div>';
      }).join('');
    }).catch(function () {
      // 423 locked／409 unconfigured：列表区显示「请先解锁」
      $('vault-refs-list').innerHTML = '';
      var lock = $('vault-refs-locked');
      lock.textContent = '请先解锁';
      lock.hidden = false;
    });
  }

  function refreshVaultPending() {
    api('/api/vault/pending').then(function (r) {
      var box = $('vault-refs-pending');
      var items = r.items || [];
      if (!items.length) {
        box.textContent = '没有待登记的代码';
        return;
      }
      box.innerHTML = '<div>wiki 里有 ' + items.length + ' 处代码还没登记真值：</div>' +
        items.map(function (it) {
          return '<div class="vault-pending-row">' +
            '<span class="muted small">' + esc(it.path) + ' · 第 ' + it.line + ' 行</span> ' +
            '<code>' + esc('{{vault:' + it.name + '}}') + '</code> ' +
            '<button class="ghost" data-act="register" data-name="' + esc(it.name) + '">登记真值</button>' +
            '</div>';
        }).join('');
    }).catch(function (e) {
      $('vault-refs-pending').textContent = '待登记检查失败：' + feishuErrMsg(e);
    });
  }

  function doVaultScan(apply) {
    var out = $('vault-scan-out');
    out.hidden = false;
    out.textContent = apply ? '正在扫描并替换…' : '正在扫描…';
    post('/api/vault/scan-wiki', { apply: apply }).then(function (r) {
      renderVaultScan(r, apply);
    }).catch(function (e) {
      out.textContent = '扫描失败：' + feishuErrMsg(e);
    });
  }

  function renderVaultScan(r, apply) {
    var out = $('vault-scan-out');
    var files = r.files || [];
    if (!files.length) {
      out.textContent = apply ? '扫描完成：全库没有密钥原文' : '扫描完成：未发现密钥原文';
      return;
    }
    var html = ['<div>' + (apply
      ? '已替换 ' + r.total + ' 处（落盘前已自动提交一次，可在「🕘 历史版本」回滚）'
      : '发现 ' + r.total + ' 处；确认前不落盘') + '</div>'];
    files.forEach(function (f) {
      html.push('<div class="vault-scan-file" data-path="' + esc(f.path) + '">');
      html.push('<div class="vault-scan-head">' +
        '<span class="vault-scan-path">' + esc(f.path) + '（' + (f.hits || []).length + ' 处）</span>' +
        (apply ? '' :
          ' <button class="ghost" data-act="redact-file">替换该文件</button>' +
          ' <button class="ghost" data-act="ignore">忽略</button>') +
        '</div>');
      (f.hits || []).forEach(function (h) {
        var t = vaultRefKindText(h.kind) +
          (h.rule === 'env_assignment' ? '（环境变量式赋值）' : '') +
          (h.note ? ' · ' + h.note : '');
        html.push('<div class="vault-scan-hit muted small">第 ' + h.line + ' 行 · ' + esc(t) +
          ' · <code>' + esc('{{vault:' + h.name + '}}') + '</code></div>');
      });
      html.push('</div>');
    });
    out.innerHTML = html.join('');
  }

  function startVaultRefNoteEdit(row, name) {
    var noteEl = row.querySelector('[data-role="note"]');
    if (!noteEl || row.querySelector('.vault-note-edit')) return;
    var cur = noteEl.textContent === '—' ? '' : noteEl.textContent;
    noteEl.innerHTML = '<span class="vault-note-edit">' +
      '<input class="vault-note-input" value="' + esc(cur) + '" maxlength="200">' +
      '<button class="ghost" data-act="note-save">保存</button>' +
      '<button class="ghost" data-act="note-cancel">取消</button></span>';
    var input = noteEl.querySelector('input');
    if (input) input.focus();
    noteEl.onclick = function (ev) {
      var b = ev.target.closest('button');
      if (!b) return;
      ev.stopPropagation();
      if (b.getAttribute('data-act') === 'note-cancel') { refreshVaultRefs(); return; }
      if (b.getAttribute('data-act') === 'note-save') {
        patch('/api/vault/refs/' + encodeURIComponent(name) + '/note', { note: input.value })
          .then(function () {
            toast('备注已保存：' + name);
            refreshVaultRefs();
          })
          .catch(function (e) { toast('备注保存失败：' + feishuErrMsg(e)); });
      }
    };
  }

  function bindVaultPanel() {
    $('vault-refs-add-btn').onclick = function () {
      var name = ($('vault-refs-name').value || '').trim();
      var val = $('vault-refs-value').value;
      var note = ($('vault-refs-note').value || '').trim();
      var err = $('vault-refs-error');
      err.hidden = true;
      if (!name || !val) {
        err.textContent = '名字和真值都要填';
        err.hidden = false;
        return;
      }
      post('/api/vault/refs', { name: name, value: val, note: note }).then(function () {
        $('vault-refs-name').value = '';
        $('vault-refs-value').value = '';
        $('vault-refs-note').value = '';
        toast('已登记：' + name);
        refreshVaultRefs();
        refreshVaultPending();
      }).catch(function (e) {
        err.textContent = '登记失败：' + feishuErrMsg(e);
        err.hidden = false;
      });
    };
    $('vault-refs-refresh').onclick = refreshVaultPanel;
    $('vault-refs-list').onclick = function (ev) {
      var b = ev.target.closest('button');
      if (!b || b.disabled) return;
      var row = b.closest('.vault-ref-row');
      var name = row ? (row.getAttribute('data-name') || '') : '';
      if (!name) return;
      var act = b.getAttribute('data-act');
      if (act === 'del') {
        if (!confirm('删除代码表条目「' + name + '」？wiki 里的 {{vault:' + name + '}} 代码将取不到值。')) return;
        api('/api/vault/refs/' + encodeURIComponent(name), { method: 'DELETE' }).then(function () {
          toast('已删除：' + name);
          refreshVaultRefs();
          refreshVaultPending();
        }).catch(function (e) { toast('删除失败：' + feishuErrMsg(e)); });
      } else if (act === 'note') {
        startVaultRefNoteEdit(row, name);
      }
    };
    $('vault-refs-pending').onclick = function (ev) {
      var b = ev.target.closest('button');
      if (!b || b.getAttribute('data-act') !== 'register') return;
      var name = b.getAttribute('data-name') || '';
      $('vault-refs-name').value = name;   // 名字预填代码名
      $('vault-refs-value').value = '';
      $('vault-refs-note').value = '';
      $('vault-refs-value').focus();
      toast('已预填名字 ' + name + '，填入真值后点「登记条目」');
    };
    $('vault-scan-btn').onclick = function () { doVaultScan(false); };
    $('vault-scan-apply').onclick = function () {
      if (!confirm('全部替换会把扫描到的密钥原文全部换成代码并落盘（落盘前自动提交一次，可回滚）。确定？')) return;
      doVaultScan(true);
    };
    $('vault-scan-out').onclick = function (ev) {
      var b = ev.target.closest('button');
      if (!b) return;
      var blockEl = b.closest('.vault-scan-file');
      var path = blockEl ? (blockEl.getAttribute('data-path') || '') : '';
      if (b.getAttribute('data-act') === 'ignore') {
        if (blockEl) blockEl.hidden = true;   // 仅前端隐藏
      } else if (b.getAttribute('data-act') === 'redact-file' && path) {
        b.disabled = true;
        post('/api/vault/redact-file', { path: path }).then(function (r) {
          toast('已替换 ' + ((r.hits || []).length) + ' 处：' + path);
          if (blockEl) blockEl.hidden = true;
          refreshVaultPending();
        }).catch(function (e) {
          b.disabled = false;
          toast('替换失败：' + feishuErrMsg(e));
        });
      }
    };
  }

  /* ---------------- v0.13 内置版本库（提交＋历史版本抽屉） ---------------- */

  var gitCommits = []; // 最近一次 log 结果（「查看改动文件」用）

  function bindGitUI() {
    $('git-commit-btn').onclick = openCommitModal;
    $('git-log-btn').onclick = function () {
      var d = $('git-drawer');
      d.hidden = !d.hidden;
      if (!d.hidden) refreshGitLog();
    };
    $('git-close').onclick = function () { $('git-drawer').hidden = true; };
    $('git-list').onclick = function (ev) {
      var b = ev.target.closest('button');
      if (!b) return;
      var item = b.closest('.git-item');
      if (!item) return;
      var h = item.getAttribute('data-h');
      if (b.getAttribute('data-act') === 'files') {
        var box = item.querySelector('.git-files');
        if (box.hidden) {
          var c = gitCommits.find(function (x) { return x.hash === h; });
          box.textContent = c ? (c.files.map(function (f) { return f.action + ' ' + f.path; }).join('\n') || '（无文件明细）') : '';
          box.hidden = false;
        } else box.hidden = true;
      } else if (b.getAttribute('data-act') === 'restore') {
        if (!confirm('恢复到该版本？当前状态会先自动保存成一个新版本，随时可以再恢复回来。')) return;
        post('/api/git/restore', { commit: h }).then(function (r) {
          toast('已恢复到 ' + (r.restored_to || h) +
            (r.auto_save_commit ? '（恢复前状态已存为 ' + r.auto_save_commit + '）' : ''));
          refreshGitLog();
        }).catch(function (e) { toast('恢复失败：' + feishuErrMsg(e)); });
      }
    };
  }

  function openCommitModal() {
    var m = $('modal');
    m.innerHTML = '<div class="modal-card" style="width:min(460px,92vw)">' +
      '<h3>📝 提交版本</h3>' +
      '<p class="muted small">把 /share 当前状态提交为一个版本（保险箱目录与席位说明永不入库）。说明可空，空则用时间戳。</p>' +
      '<input id="git-commit-msg" placeholder="写一句说明（可空）" autocomplete="off" style="width:100%">' +
      '<div class="modal-actions"><button id="git-commit-cancel" class="ghost">取消</button>' +
      '<button id="git-commit-go">提交</button></div></div>';
    m.hidden = false;
    setTimeout(function () { var el = $('git-commit-msg'); if (el) el.focus(); }, 60);
    $('git-commit-cancel').onclick = function () { m.hidden = true; m.innerHTML = ''; };
    $('git-commit-go').onclick = function () {
      var msg = ($('git-commit-msg').value || '').trim();
      post('/api/git/commit', { message: msg }).then(function (r) {
        m.hidden = true; m.innerHTML = '';
        toast(r.committed ? ('已提交 ' + (r.commit || '')) : (r.detail || '无变更'));
        if (!$('git-drawer').hidden) refreshGitLog();
      }).catch(function (e) { toast('提交失败：' + feishuErrMsg(e)); });
    };
    $('git-commit-msg').addEventListener('keydown', function (ev) {
      if (ev.isComposing || ev.key !== 'Enter') return;
      ev.preventDefault();
      $('git-commit-go').click();
    });
  }

  function refreshGitLog() {
    var list = $('git-list');
    api('/api/git/log?limit=30').then(function (d) {
      gitCommits = d.commits || [];
      $('git-unavailable').hidden = true;
      $('git-count').textContent = gitCommits.length ? ('最近 ' + gitCommits.length + ' 条') : '';
      if (!gitCommits.length) {
        list.innerHTML = '<div class="muted small" style="padding:12px">还没有任何提交：收录、分拣、定时快照或手动提交后会出现。</div>';
        return;
      }
      list.innerHTML = gitCommits.map(function (c) {
        var t = (c.time || '').replace('T', ' ').slice(0, 16);
        return '<div class="git-item" data-h="' + esc(c.hash) + '">' +
          '<div class="git-msg">' + esc(c.message) + '</div>' +
          '<div class="muted small git-meta">' + esc(t) + ' · ' + esc(c.short) + ' · ' + c.files_changed + ' 个文件</div>' +
          '<div class="sync-row git-actions">' +
          '<button data-act="files">查看改动文件</button>' +
          '<button data-act="restore">恢复到此刻</button></div>' +
          '<div class="git-files muted small" hidden></div></div>';
      }).join('');
    }).catch(function (e) {
      gitCommits = [];
      $('git-count').textContent = '';
      $('git-unavailable').hidden = false;
      $('git-unavailable').textContent = '历史版本不可用：' + feishuErrMsg(e);
      list.innerHTML = '';
    });
  }

  /* ---------------- v0.25.0 简洁模式与设置中心（README 四十）----------------
     模式、主题、显示哪几位伙伴、打开了哪些功能，都存服务端一份界面配置（/api/ui-config）。
     简洁模式＝<body data-mode="simple">＋按开关挂 data-feat-<id>，样式表按它们显隐现有控件；专业模式＝现有界面原样。
     AI 密钥、接口地址、口令不进这份配置（密钥走启动器、口令走保险箱）。 */

  var UI_FEATURES = [
    { id: 'terminal', name: '看终端', group: '对话', hint: '在对话和「终端画面」之间切换；想看 AI 一步步做什么时才需要' },
    { id: 'model', name: '选模型和思考深度', group: '对话', hint: '给每位伙伴单独换大脑型号、调认真程度' },
    { id: 'ctx', name: '看上下文用量', group: '对话', hint: '显示这位伙伴「记了多少」，快满时提醒新开对话' },
    { id: 'mount', name: '打开工作文件夹', group: '文件与电脑', hint: '把 AI 干活用的文件夹挂到「此电脑」里，像普通文件夹一样拖文件' },
    { id: 'screen', name: '看屏幕', group: '文件与电脑', hint: '看 AI 正在操作的电脑画面' },
    { id: 'squad', name: '全队同屏', group: '团队与进阶', hint: '看队长怎么给帮手派活、帮手怎么回话' },
    { id: 'wo', name: '工单板', group: '团队与进阶', hint: '给团队派任务、看进度' },
    { id: 'skills', name: '技能', group: '团队与进阶', hint: '给伙伴装新的本事' },
    { id: 'git', name: '版本管理', group: '团队与进阶', hint: '给工作文件夹存版本、翻旧版本' },
    { id: 'feishu', name: '飞书通道', group: '团队与进阶', hint: '在飞书里也能找到伙伴' },
    { id: 'vault', name: '密码锁', group: '团队与进阶', hint: '给密钥上锁，每次启动输一次密码' }
  ];
  // 「工具」菜单里的项：功能 id、显示名、点了由哪个现有按钮出头（fn＝现调的函数）
  var UI_TOOL_ITEMS = [
    ['mount', '打开工作文件夹', { btn: 'mount-btn' }], ['screen', '看屏幕', { btn: 'term-window-btn' }],   // UX20-7a：screen-btn 重复入口已删，统一走 term-window-btn 的 window.open('/screen')
    ['squad', '全队同屏', { fn: 'squad' }], ['wo', '工单板', { btn: 'wo-btn' }], ['skills', '技能', { btn: 'skills-btn' }],
    ['git', '存一个版本', { btn: 'git-commit-btn' }], ['git', '看历史版本', { btn: 'git-log-btn' }],
    ['vault', '密码锁与飞书', { btn: 'vault-setup-btn' }], ['feishu', '飞书通道', { btn: 'feishu-btn' }]
  ];

  function uiSimple() { return !!(S.ui && S.ui.mode === 'simple'); }
  function uiFeatOn(id) { return !!(S.ui && S.ui.features && S.ui.features.indexOf(id) >= 0); }
  function uiReady() {
    if (!S._uiReady) {
      S._uiReady = api('/api/ui-config').then(function (cfg) { S.ui = cfg; S.uiFresh = cfg.initialized === false; }, function () { S.ui = null; }); // v0.25.0 第 42 班：S.uiFresh＝还没有界面配置，该进向导
    }
    return S._uiReady;
  }
  function uiSave() {
    // 保存排队进行、只认最后一次的回执：连点几个开关时，先发后到的旧回执不会把新设置盖掉
    if (!S.ui) return Promise.resolve();
    var seq = (S._uiSeq = (S._uiSeq || 0) + 1);
    var body = { kind: S.ui.kind, schema: S.ui.schema, mode: S.ui.mode, theme: S.ui.theme || S.packId || '',
      partners: S.ui.partners || [], features: S.ui.features || [] };
    var put = function () {
      return api('/api/ui-config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    };
    S._uiChain = (S._uiChain || Promise.resolve()).then(put, put).then(function (out) {
      if (seq === S._uiSeq) { S.ui = out; S.ui.initialized = true; }
    }).catch(function (err) { S._uiErr = err; toast('界面设置没保存上：' + err.message); });
    S._uiErr = null; // v0.25.0 第 42 班：向导走完那一下要知道存没存上
    return S._uiChain;
  }
  function moveLlmPanel() {
    // 简洁模式（或设置开着「AI 接入」页）时，启动器那一块搬进设置窗口；按钮与处理函数原样不动
    if ($('llm-panel').parentNode !== $('ui-ai-slot')) {
      $('ui-ai-slot').appendChild($('llm-panel'));
      $('llm-panel').classList.add('ui-in-settings');
    }
  }
  function uiAfterLlm() {
    var pill = $('ui-ai-pill'), st = S.llm, ready = !!(st && st.ready);
    pill.className = 'ui-pill ' + (ready ? 'ok' : 'warn');
    pill.textContent = ready ? 'AI 已接入' : '还没接入 AI，去设置';
    pill.title = ready ? 'AI 已接入' : '点这里去贴 AI 的密钥';
    // 简洁模式下第一次进来还没接入 AI：直接把人带到「设置 → AI 接入」（每页一次）
    if (uiSimple() && S.uiBooted && st && !S.wz && st.state === 'unconfigured' && !S._uiAiOpened) {
      S._uiAiOpened = true;
      openSettings('ai');
    }
  }
  /* UX20-7a：顶栏「切换到专业／简洁」与设置里的模式卡共用同一个入口。
     成败不看 Promise resolve（uiSave 的 catch 会吞拒绝、只记 S._uiErr）——保存回执后查实际错误状态；
     失败还原切换前模式并 applyUi，失败 toast 仍由 uiSave 弹（不另报成功）。保存期间控件 disabled 防连点，
     配置未加载／加载失败（S.ui 空）时不可用。只改 mode，不碰 theme/partners/features。 */
  function uiModeLabel() {
    var b = $('ui-mode-toggle');
    if (!b) return;
    var target = desktop();
    b.value = target;
    b.disabled = !S.ui || !!S._uiModeSaving;
  }
  function uiModeFocus(via, mode) {
    var f = via;
    if (via && via.getAttribute && via.getAttribute('data-ui-mode')) f = document.querySelector('[data-ui-mode="' + mode + '"]') || via;   // 设置模式卡重画后是新节点，重查再落焦点
    if (f && f.focus) f.focus();
  }
  function setUiMode(mode, via) {
    if (!S.ui || S._uiModeSaving) return;                 // 无配置不切；保存中防连点（顶栏与设置卡同闸）
    if ($('taskhub') && !$('taskhub').leave()) { via.value = desktop(); return; }
    var prev = desktop(), prevView = S.view;
    if (mode === prev) { uiModeFocus(via, mode); return; }
    S._uiModeSaving = true;
    chooseDesktop(mode);
    var btn = $('ui-mode-toggle');
    if (btn) btn.disabled = true;
    applyUi(); renderUiLook();
    if (S.paneId) { setView(prevView === 'squad' ? 'squad' : preferredView()); renderWsTabs(); }
    renderStageBar();                            // applyUi 内同步 uiModeLabel（保存中保持 disabled）
    uiSave().then(function () {
      if (S._uiErr) {                                     // 这次模式保存真失败：还原切换前模式并重画，不显示成功
        chooseDesktop(prev);
        applyUi(); setView(prevView); renderStageBar();
      }
      S._uiModeSaving = false;
      uiModeLabel(); renderUiLook();                      // 补做（验收）：解锁两入口——钮与设置模式卡重画回可用
      uiModeFocus(via, desktop());                        // 焦点回触发控件（设置卡为重绘后的新节点）
    });
  }
  function applyUi() {
    var on = uiSimple();
    applyWorkbench(desktop());
    uiTone(); uiCopy(); uiModeLabel(); // v0.25.0 第 42 班：按主题明暗定墨色、按模式换人话文案；UX20-7a：顶栏切换钮文案与可用性跟模式走
    document.body.setAttribute('data-mode', on ? 'simple' : 'pro');
    UI_FEATURES.forEach(function (f) {
      if (on && uiFeatOn(f.id)) document.body.setAttribute('data-feat-' + f.id, '1');
      else document.body.removeAttribute('data-feat-' + f.id);
    });
    $('ui-ai-pill').hidden = !on;
    $('ui-tools-btn').hidden = !(on && UI_TOOL_ITEMS.some(function (it) { return uiFeatOn(it[0]); }));
    document.querySelector('.brand-text h1').textContent = 'Tao';
    if (on) {
      S.llmOpen = false;
      moveLlmPanel();
      $('llm-panel').hidden = !(!$('ui-settings').hidden && S.uiTab === 'ai');
      if (!uiFeatOn('terminal') && ['term','split'].includes(S.view) && !(currentPaneMeta() && currentPaneMeta().role_type === 'shell')) setView('chat');   // 没开「看终端」就不该停在终端画面里
    } else if ($('llm-panel').parentNode === $('ui-ai-slot')) {
      $('llm-capsule').parentNode.insertBefore($('llm-panel'), $('llm-capsule').nextSibling);
      $('llm-panel').classList.remove('ui-in-settings');
      $('llm-panel').hidden = !S.llmOpen;
    }
    closeUiMenus();
    renderTree();
    uiAfterLlm();
  }

  /* 左栏＝伙伴（复用 #pane-list）：按配置里的席位 label 挑出要显示的席位 */
  function uiPartnerSeats() {
    // 第 47 班甲后半（A3）：第一道筛就滤掉帮手席——回落的 panes.slice() 自然也不含
    var panes = ((S.snapshot && S.snapshot.panes) || []).filter(function (p) { return (p.role_type !== 'shell' || uiFeatOn('terminal')) && p.role_type !== 'footman'; });
    var roles = ((S.ui && S.ui.partners) || []).map(function (p) { return String(p.role || '').toLowerCase(); });
    var shown = panes.filter(function (p) { return roles.indexOf(String(roleKeyOf(p.label) || '').toLowerCase()) >= 0; });
    return shown.length ? shown : panes.slice();
  }

  /* 设置中心 */
  function openSettings(tab) {
    if (!S.ui) { toast('界面设置不可用：后端还没升级到 0.25.0'); return; }
    $('ui-about-version').textContent = (document.querySelector('.badge').textContent || '').replace('🛡 ', '');
    $('ui-settings').hidden = false;
    showUiTab(tab || S.uiTab || 'look');
    var h = $('ui-settings-title'); if (h) h.focus(); // v0.25.0 第 42 班：焦点落进窗口，Tab 只在窗口里走
  }
  function closeSettings() {
    $('ui-settings').hidden = true;
    S.uiPick = null; S.uiPickErr = ''; // v0.25.0 第 42 班：换头像那一行随窗口一起收起
    if (!S.wz) $('ui-settings-btn').focus(); // 焦点回到打开它的那个按钮
    if (uiSimple()) { S.llmOpen = false; $('llm-panel').hidden = true; } else { applyUi(); }   // 专业模式：把启动器搬回顶栏
  }
  function showUiTab(t) {
    S.uiTab = t;
    Array.prototype.forEach.call(document.querySelectorAll('[data-ui-tab]'), function (b) { b.setAttribute('aria-selected', String(b.getAttribute('data-ui-tab') === t)); });
    Array.prototype.forEach.call(document.querySelectorAll('[data-ui-pane]'), function (p) { p.hidden = p.getAttribute('data-ui-pane') !== t; });
    if (t === 'look') renderUiLook();
    if (t === 'partners') { S.uiPick = null; S.uiPickErr = ''; renderUiPartners(); } // v0.25.0 第 42 班
    if (t === 'features') renderUiFeatures();
    if (t === 'ai') { moveLlmPanel(); S.llmOpen = true; $('llm-panel').hidden = false; loadLlm(); }
    if (t === 'network') renderUiNetwork();   // 网络与代理（J 2026-12-24 批首班）
  }
  function workbenchChoices(wizard) {
    return '<div class="layout-choices" role="group" aria-label="工作台布局">' + Object.keys(workbenches).map(function (mode) {
      var id = workbenches[mode], pack = S.packById[id];
      var attr = wizard ? 'data-wz-theme="' + id + '"' : 'data-ui-mode="' + mode + '"';
      var selected = wizard ? S.wz.theme === id : desktop() === mode;
      return '<button type="button" class="layout-choice" ' + attr + ' aria-pressed="' + selected + '"' +
        (S._uiModeSaving ? ' disabled' : '') + '><span aria-hidden="true" class="layout-preview ' + mode + '"><i></i><i></i><i></i></span><b>' +
        esc(pack.name) + '</b><small>' + esc(pack.description) + '</small></button>';
    }).join('') + '</div>';
  }
  function renderUiLook() {
    document.querySelector('[data-ui-pane="look"]').innerHTML = '<h3>工作台布局</h3>' + workbenchChoices(false) + suiteSettings();
    if ($('suite-file')) {
      $('suite-import').onclick = function(){ $('suite-file').click(); };
      $('suite-file').onchange = function(){ if(this.files[0]) installLocalPack(this.files[0]); this.value=''; };
      if ($('suite-default')) $('suite-default').onclick = function(){installLocalPack(null);};
    }
  }
  function renderUiFeatures() {
    var groups = [];
    UI_FEATURES.forEach(function (f) { if (groups.indexOf(f.group) < 0) groups.push(f.group); });
    $('ui-feature-list').innerHTML = groups.map(function (g) {
      return '<h3>' + g + '</h3>' + UI_FEATURES.filter(function (f) { return f.group === g; }).map(function (f) {
        return '<div class="ui-row"><div class="txt"><b>' + f.name + '</b><small>' + f.hint + '</small></div>' +
          '<button type="button" class="ui-switch" role="switch" aria-checked="' + uiFeatOn(f.id) + '" data-ui-feat="' + f.id + '" aria-label="' + f.name + '"></button></div>';
      }).join('');
    }).join('');
  }

  /* ---------------- 网络与代理（J 2026-12-24 批首班，设置中心动态面板） ----------------
     状态全来自 GET /api/network；保存 PUT /api/network；检测/订阅/内核各自独立按钮。
     订阅 URL／YAML 真值只在请求体里，不回显、不落本地。 */
  function netMsg(text, bad) {
    var el = $('net-msg'); if (!el) return;
    el.textContent = text || '';
    el.style.color = bad ? 'var(--danger, #c0392b)' : '';
  }
  function netErrText(e) {
    var raw = String((e && e.message) || e);
    var m = raw.match(/"detail"\s*:\s*"([^"]*)"/);
    return m ? m[1] : raw.slice(0, 160);
  }
  function netModeLabel(m) {
    return m === 'direct' ? '直连（不设代理）' : m === 'reuse' ? '复用已有的代理' : '独立 mihomo（Tao 自己管）';
  }
  function renderUiNetwork() {
    if (!$('net-body')) return;
    api('/api/network').then(function (st) { netRender(st); })
      .catch(function (e) { $('net-body').innerHTML = '<p class="ui-note">网络设置加载不了：' + esc(netErrText(e)) + '</p>'; });
  }
  function netRender(st) {
    var modes = ['direct', 'reuse', 'mihomo'];
    var mh = st.mihomo_status || {};
    var sub = st.sub || {};
    var ov = st.overrides || {};
    var ovText = Object.keys(ov).map(function (k) { return k + '=' + ov[k]; }).join('\n');
    $('net-body').innerHTML =
      '<h3>用哪种方式连 AI</h3>' + modes.map(function (m) {
        return '<div class="q-row"><label><input type="radio" name="net-mode" value="' + m + '"' + (st.mode === m ? ' checked' : '') + '> ' + netModeLabel(m) + '</label></div>';
      }).join('') +
      '<div id="net-reuse-box" hidden><p class="ui-note">填你电脑上已有的代理（Clash/Verge 的混合端口）。Tao 跑在容器里：Windows/Mac 桌面版填 <b>host.docker.internal</b>，Linux 宿主机填宿主的内网 IP；只在同一台机器上有效。常用端口：' + (st.reuse.common_ports || []).join(' / ') + '。先点「检测」，确认能用再保存。</p>' +
      '<div class="q-row net-inline"><label class="tel-label" for="net-host">地址</label><input id="net-host" placeholder="host.docker.internal 或 192.168.x.x">' +
      '<label class="tel-label" for="net-port">端口</label><input id="net-port" type="number" min="1024" max="65535" style="max-width:110px">' +
      '<button type="button" class="ui-btn sec" id="net-test-btn">检测</button></div>' +
      '<div class="q-row"><label><input type="checkbox" id="net-confirmed"> 我检测过，这个代理可用</label></div>' +
      '<div id="net-test-out" class="muted small"></div></div>' +
      '<div id="net-mihomo-box" hidden><p class="ui-note">Tao 自己启动一个 mihomo 内核（只当 Tao 的出口，回环端口，不改系统代理/DNS/TUN）。内核不自动下载：把内核放到 PATH（mihomo）或 /app/bin/mihomo 即可，Tao 只用可信位置的内核，不收手填的任意路径。固定节点写错名字会启动失败并列出可用节点（不会偷偷回退直连）。</p>' +
      '<div class="q-row net-inline"><label class="tel-label" for="net-select-node">固定节点（可空）</label><input id="net-select-node" placeholder="留空＝组里当前选的；填节点名固定它" value="' + esc((st.mihomo || {}).select_node || '') + '"></div>' +
      '<div class="q-row"><span id="net-mihomo-status" class="muted small">' + esc(mh.running ? ('内核运行中 · 本机端口 ' + mh.mixed_port) : (mh.kernel ? ('内核就绪未运行：' + mh.kernel) : '内核未就绪' + (mh.kernel_hint ? ('：' + mh.kernel_hint) : ''))) + '</span>' +
      '<button type="button" class="ui-btn sec" id="net-mh-start">启动</button>' +
      '<button type="button" class="ui-btn sec" id="net-mh-stop">停止</button></div></div>' +
      '<h3>订阅（给独立 mihomo 用）</h3>' +
      '<p class="ui-note">支持 https 订阅链接、clash:// 与 clash-verge:// 分享链接、YAML 文件。订阅地址和内容强制加密保存（进保险箱／sops 密文，不出现在日志和报错里）——保险箱没配置或上锁时导入会被拒，不会落明文。更新失败沿用上一次能用的订阅。</p>' +
      '<div class="q-row"><input id="net-sub-input" placeholder="https://… 或 clash://install-config?url=…" autocomplete="off">' +
      '<button type="button" class="ui-btn sec" id="net-sub-btn">导入</button>' +
      '<input type="file" id="net-sub-file" accept=".yaml,.yml,.txt" hidden><button type="button" class="ui-btn sec" id="net-sub-file-btn">选 YAML 文件</button></div>' +
      '<div class="q-row net-inline"><label class="tel-label" for="net-sub-interval">定时更新</label><select id="net-sub-interval">' +
      [0, 6, 12, 24].map(function (h) { return '<option value="' + h + '"' + ((sub.update_interval_hours || 0) === h ? ' selected' : '') + '>' + (h ? '每 ' + h + ' 小时' : '关') + '</option>'; }).join('') +
      '</select><button type="button" class="ui-btn sec" id="net-sub-refresh">立即更新</button></div>' +
      '<div id="net-sub-out" class="muted small">' + esc(sub.has_sub ? ('已有订阅：' + (sub.node_count || 0) + ' 节点 · 更新于 ' + (sub.updated_at || '-') + ' · 存于保险箱（加密）') : '还没有导入订阅') + (sub.last_error ? ('<br>上次更新失败：' + esc(sub.last_error) + '（已沿用旧版）') : '') + '</div>' +
      '<h3>哪些流量走代理</h3>' +
      '<div class="q-row net-inline"><label class="tel-label">国外 AI（如 Claude 官方）</label><select id="net-rt-foreign"><option value="proxy"' + (st.routing.foreign === 'proxy' ? ' selected' : '') + '>走代理</option><option value="direct"' + (st.routing.foreign === 'direct' ? ' selected' : '') + '>直连</option></select></div>' +
      '<div class="q-row net-inline"><label class="tel-label">国内 AI（智谱/Kimi 等）</label><select id="net-rt-cn"><option value="direct"' + (st.routing.cn === 'direct' ? ' selected' : '') + '>直连</option><option value="proxy"' + (st.routing.cn === 'proxy' ? ' selected' : '') + '>走代理</option></select></div>' +
      '<div class="q-row net-inline"><label class="tel-label">自定义接口</label><select id="net-rt-unknown"><option value="direct"' + (st.routing.unknown === 'direct' ? ' selected' : '') + '>直连</option><option value="proxy"' + (st.routing.unknown === 'proxy' ? ' selected' : '') + '>走代理</option></select></div>' +
      '<p class="ui-note">按接口地址判国内外，不按模型名字猜。某个模型要特别对待就在下面写一行「模型名=proxy」或「模型名=direct」（带不带 [1m] 都认）。代理坏了一条都不偷偷改直连，宁可报错。</p>' +
      '<textarea id="net-overrides" rows="3" placeholder="glm-5.4=direct&#10;claude-sonnet-4-5=proxy"></textarea>' +
      '<div class="q-actions"><button type="button" class="ui-btn" id="net-save-btn">保存</button></div>' +
      '<div id="net-msg" class="muted small"></div>';
    // 回填复用代理现值
    if (st.reuse && st.reuse.host) {
      $('net-host').value = st.reuse.host;
      $('net-port').value = st.reuse.port || '';
      $('net-confirmed').checked = !!st.reuse.confirmed;
    }
    $('net-overrides').value = ovText;
    var syncBoxes = function () {
      var mode = (document.querySelector('input[name="net-mode"]:checked') || {}).value || st.mode;
      $('net-reuse-box').hidden = mode !== 'reuse';
      $('net-mihomo-box').hidden = mode !== 'mihomo';
    };
    Array.prototype.forEach.call(document.querySelectorAll('input[name="net-mode"]'), function (r) { r.onchange = syncBoxes; });
    syncBoxes();
    $('net-test-btn').onclick = function () {
      netMsg('');
      $('net-test-out').textContent = '正在检测…';
      api('/api/network/proxy-test', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ host: $('net-host').value.trim(), port: parseInt($('net-port').value, 10) || 0 }) })
        .then(function (r) {
          $('net-test-out').textContent = (r.ok ? '✓ ' : '✗ ') + (r.detail || '');
          if (r.ok) { $('net-confirmed').checked = true; netMsg('检测通过：记得点「保存」才生效'); }
          else { $('net-confirmed').checked = false; }
        }).catch(function (e) { $('net-test-out').textContent = '检测失败：' + esc(netErrText(e)); });
    };
    $('net-sub-btn').onclick = function () {
      var v = $('net-sub-input').value.trim();
      if (!v) { netMsg('先贴订阅链接', true); return; }
      $('net-sub-btn').disabled = true; netMsg('正在拉取订阅…');
      api('/api/network/sub', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ input: v }) })
        .then(function (r) { netMsg('订阅导入成功：' + r.node_count + ' 个节点（已加密存保险箱）'); renderUiNetwork(); })
        .catch(function (e) { netMsg('订阅导入失败：' + esc(netErrText(e)), true); $('net-sub-btn').disabled = false; });
    };
    $('net-sub-file-btn').onclick = function () { $('net-sub-file').click(); };
    $('net-sub-file').onchange = function () {
      var f = this.files[0]; this.value = '';
      if (!f) return;
      if (f.size > 5 * 1024 * 1024) { netMsg('文件超过 5 MiB 上限', true); return; }
      var fr = new FileReader();
      fr.onload = function () {
        netMsg('正在解析 YAML…');
        api('/api/network/sub', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ yaml_text: String(fr.result) }) })
          .then(function (r) { netMsg('YAML 导入成功：' + r.node_count + ' 个节点'); renderUiNetwork(); })
          .catch(function (e) { netMsg('YAML 导入失败：' + esc(netErrText(e)), true); });
      };
      fr.readAsText(f);
    };
    $('net-sub-refresh').onclick = function () {
      netMsg('正在更新订阅…');
      api('/api/network/sub/refresh', { method: 'POST' })
        .then(function (r) { netMsg('订阅已更新：' + r.node_count + ' 个节点'); renderUiNetwork(); })
        .catch(function (e) { netMsg('更新失败（已沿用旧版）：' + esc(netErrText(e)), true); renderUiNetwork(); });
    };
    $('net-mh-start').onclick = function () {
      netMsg('正在启动内核…');
      api('/api/network/mihomo/start', { method: 'POST' })
        .then(function (r) { netMsg('内核已启动：本机端口 ' + r.mixed_port + '（记得点「保存」套用模式）'); renderUiNetwork(); })
        .catch(function (e) { netMsg('启动失败：' + esc(netErrText(e)), true); });
    };
    $('net-mh-stop').onclick = function () {
      api('/api/network/mihomo/stop', { method: 'POST' })
        .then(function () { netMsg('内核已停止'); renderUiNetwork(); })
        .catch(function (e) { netMsg('停止失败：' + esc(netErrText(e)), true); });
    };
    $('net-save-btn').onclick = function () {
      var mode = (document.querySelector('input[name="net-mode"]:checked') || {}).value || 'direct';
      var overrides = {};
      $('net-overrides').value.split('\n').forEach(function (line) {
        var m = line.split('=');
        if (m.length === 2 && m[0].trim() && m[1].trim()) overrides[m[0].trim()] = m[1].trim();
      });
      netMsg('正在保存…');
      api('/api/network', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode: mode,
          reuse_host: $('net-host').value.trim(), reuse_port: parseInt($('net-port').value, 10) || 0,
          reuse_confirmed: $('net-confirmed').checked,
          mihomo_bin: '', select_node: $('net-select-node').value.trim(),
          routing_foreign: $('net-rt-foreign').value, routing_cn: $('net-rt-cn').value,
          routing_unknown: $('net-rt-unknown').value,
          overrides: overrides,
          update_interval_hours: parseInt($('net-sub-interval').value, 10) || 0
        }) })
        .then(function () { netMsg('已保存' + (mode === 'mihomo' ? '（内核若刚改了路径/节点，点「启动」重起）' : mode === 'reuse' ? '：席位按新代理重拉后生效' : '')); })
        .catch(function (e) { netMsg('保存失败：' + esc(netErrText(e)), true); });
    };
  }

  /* 「工具」与「更多」两个菜单：项都是替现有按钮出头，不另写一套动作 */
  function closeUiMenus() { $('ui-tools-menu').hidden = true; $('ui-more-menu').hidden = true; $('pro-more-menu').hidden = true; }   /* 第 49 班（四十.32.1②）：专业模式席位条「⋯」一并收 */
  function toggleUiMenu(menu, fill) {
    var was = !menu.hidden;
    closeUiMenus();
    if (was) return;
    fill();
    menu.hidden = false;
  }
  function openSquadDefault() {
    var wss = (S.snapshot && S.snapshot.workspaces) || [];
    var ws = wss.find(function (w) { return w.label === S.activeWs; }) || wss[0];
    if (ws) openSquad(ws.workspace_id); else toast('现在没有可看的团队');
  }
  function uiBind() {
    $('ui-settings-btn').onclick = function () { openSettings(); };
    $('ui-mode-toggle').onchange = function () { setUiMode(this.value, this); };   // UX20-7a：顶栏一键切到另一模式
    $('ui-settings-close').onclick = closeSettings;
    $('ui-settings').onclick = function (ev) { if (ev.target === $('ui-settings')) closeSettings(); };
    $('ui-ai-pill').onclick = function () { openSettings('ai'); };
    Array.prototype.forEach.call(document.querySelectorAll('[data-ui-tab]'), function (b) {
      b.onclick = function () { showUiTab(b.getAttribute('data-ui-tab')); };
    });
    $('ui-tools-btn').onclick = function (ev) { ev.stopPropagation(); toggleUiMenu($('ui-tools-menu'), function () {
      $('ui-tools-menu').innerHTML = UI_TOOL_ITEMS.filter(function (it) { return uiFeatOn(it[0]); }).map(function (it) {
        return '<button type="button" role="menuitem" ' + (it[2].btn ? 'data-ui-btn="' + it[2].btn + '"' : 'data-ui-fn="' + it[2].fn + '"') + '>' + it[1] + '</button>';
      }).join('');
    }); };
    $('ui-more-btn').onclick = function (ev) { ev.stopPropagation(); toggleUiMenu($('ui-more-menu'), function () {
      var p = currentPaneMeta(), items = [];
      if (!$('clear-btn').hidden) items.push(['clear-btn', '新对话']);
      if (!$('hist-btn').hidden) items.push(['hist-btn', '历史会话']);
      if (p && p.role_type !== 'shell') items.push(['restart-btn', '重启伙伴']);
      if (!$('launch-btn').hidden) items.push(['launch-btn', p && p.engine === 'stopped' ? '唤醒伙伴' : '启动伙伴']);
      $('ui-more-menu').innerHTML = items.map(function (it) { return '<button type="button" role="menuitem" data-ui-btn="' + it[0] + '">' + it[1] + '</button>'; }).join('');
    }); };
    $('pro-more-btn').onclick = function (ev) { ev.stopPropagation(); toggleUiMenu($('pro-more-menu'), function () {}); };   // 第 49 班（四十.32.1②）：专业模式席位条「⋯」开合；项是移进来的原三钮（id 与 onclick 不变），点项/点空白走上方共用的收起逻辑
    document.querySelector('.ui-spane').onclick = function (ev) {
      var m = ev.target.closest('[data-ui-mode]'), f = ev.target.closest('[data-ui-feat]');
      if (m) { setUiMode(m.getAttribute('data-ui-mode'), m); }   // UX20-7a：设置模式卡与顶栏 toggle 共用入口（失败还原／防连点／焦点统一在内）
      if (f) {
        var id = f.getAttribute('data-ui-feat'), i = S.ui.features.indexOf(id);
        if (i < 0) S.ui.features.push(id); else S.ui.features.splice(i, 1);
        uiSave(); applyUi(); renderUiFeatures();
        var sw = document.querySelector('[data-ui-feat="' + id + '"]'); if (sw) sw.focus(); // v0.25.0 第 42 班：重画后焦点放回原控件
      }
    };
    document.addEventListener('click', function (ev) {
      if (!ev.target.closest('.ui-menu')) { closeUiMenus(); return; }
      var b = ev.target.closest('[data-ui-btn]'), fn = ev.target.closest('[data-ui-fn]');
      closeUiMenus();
      if (b && $(b.getAttribute('data-ui-btn'))) $(b.getAttribute('data-ui-btn')).click();
      if (fn && fn.getAttribute('data-ui-fn') === 'squad') openSquadDefault();
    });
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape' && !$('ui-settings').hidden) closeSettings(); });
    // 简洁模式里，顶栏原来的启动器胶囊与通栏「去设置」都改通向「设置 → AI 接入」
    var cap = $('llm-capsule').onclick, go = $('llm-notify-go').onclick;
    $('llm-capsule').onclick = function () { if (uiSimple()) { openSettings('ai'); } else if (cap) { cap(); } };
    $('llm-notify-go').onclick = function () { if (uiSimple()) { openSettings('ai'); } else if (go) { go(); } };
  }

  /* 挂钩：换主题存进配置；启动器先等配置读完、不以下拉形式自己弹 */
  var _uiRenderLlm = renderLlm, _uiLoadLlm = loadLlm;
  renderLlm = function () { var r = _uiRenderLlm(); uiAfterLlm(); return r; };
  loadLlm = function () {
    return uiReady().then(function () {
      if (uiSimple()) S.llmAutoOpened = true;
      return _uiLoadLlm();
    }, function () { return _uiLoadLlm(); });
  };

  /* ---------------- v0.25.0 第 42 班：初始化向导、伙伴页与头像、人话文案、可用性底线（README 四十.4.4～4.8、四十.10 第 6 条）----------------
     伙伴按席位 label（role）对号：没改过的名字与头像取自当前皮肤包；改过的（name／face／avatar）存界面配置，所有画面都以改过的为准。
     向导的草稿只在走完或「先随便逛逛」时才写进配置；中途关掉页面＝没设置过，下次打开重新进向导。 */
  S.packById = {};   // 各皮肤包的明细（向导与「设置 → 外观」的主题卡要预览各套皮肤包的头像）

  // 每位伙伴是干什么的（说人话；这里没有的席位只显示皮肤包里的角色名）
  var UI_ROLE_LINES = {
    cap1: '队长：接活、拆活、派给帮手、验收', solo1: '单人席：一个人独立接活', wiki: '管资料：查在册的做法、整理笔记',
    mechanics: '维护：电脑或软件出了毛病找他',
    vnc: '替你操作电脑：桌面上要点要点的事', footman: '跑腿干活：队长派下来的活由他做'
  };
  var WZ_TITLES = ['选择工作台', '想让谁来帮你', '接入 AI', '都设好了'];
  var WZ_LEADS = ['三种布局共用席位和会话，随时可以切换。',
    '勾上的会出现在首页左边。名字直接点着就能改，头像以后在「设置 → 伙伴」里换。至少留一位。',
    '贴上 AI 的密钥，伙伴才能回话。现在没有可以先跳过，以后在「设置 → AI 接入」里补上。',
    '这是你的工作台。之后想改什么，都在右上角的「设置」里。'];
  // 每步一张示意小图（代码画的，装饰用，读屏软件不读）
  var WZ_ART = {
    1: '<rect x="8" y="10" width="42" height="52" rx="8" class="a"/><rect x="59" y="10" width="42" height="52" rx="8" class="a on"/><rect x="110" y="10" width="42" height="52" rx="8" class="a"/>' +
       '<circle cx="29" cy="28" r="8" class="b"/><circle cx="80" cy="28" r="8" class="b"/><circle cx="131" cy="28" r="8" class="b"/><path d="M20 48h18M71 48h18M122 48h18" class="l"/>',
    2: '<circle cx="32" cy="28" r="17" class="b"/><circle cx="80" cy="28" r="17" class="b"/><circle cx="128" cy="28" r="17" class="b off"/>' +
       '<path d="M26 28h.1M38 28h.1M29 34q3 3 6 0M74 28h.1M86 28h.1M77 34q3 3 6 0" class="k"/><circle cx="46" cy="42" r="8" class="okc"/><path d="m42.5 42 2.5 2.5 4-5" class="k"/>' +
       '<circle cx="94" cy="42" r="8" class="okc"/><path d="m90.5 42 2.5 2.5 4-5" class="k"/><path d="M18 58h28M66 58h28M114 58h28" class="l"/>',
    3: '<circle cx="30" cy="36" r="11" class="l"/><path d="M41 36h44M74 36v9M83 36v7" class="l"/><path d="M118 10 104 40h12l-5 22 18-30h-12l7-22Z" class="b"/>',
    4: '<rect x="12" y="8" width="136" height="56" rx="10" class="l"/><circle cx="34" cy="27" r="7" class="b"/><path d="M48 24h52M48 32h36" class="l"/>' +
       '<rect x="24" y="44" width="84" height="14" rx="7" class="f"/><path d="M33 47.5v7" class="c"/><rect x="114" y="44" width="26" height="14" rx="7" class="b"/>'
  };

  function uiRk(s) { return String(s == null ? '' : s).trim().toLowerCase(); }
  function uiPackHas(id) { return !!S.packs.find(function (p) { return p.id === id; }); }
  function uiPackName(id) { var k = S.packs.find(function (p) { return p.id === id; }); return k ? k.name : String(id || ''); }
  function uiRoles() {   // 这台电脑上能当伙伴的席位：角色键去重，按快照里的顺序；帮手席不当伙伴（第 47 班甲后半 A1）
    var out = [];
    ((S.snapshot && S.snapshot.panes) || []).forEach(function (p) {
      if (p.role_type === 'shell' || p.role_type === 'footman') return;
      var k = uiRk(roleKeyOf(p.label));
      if (k && out.indexOf(k) < 0) out.push(k);
    });
    return out;
  }
  function uiRoleIsHelper(k) { return uiRk(k).indexOf('footman') === 0; }   // 配置里的角色键是不是帮手：去空格小写后以 footman 开头（A0，照 roleKeyOf 前缀判法）
  function uiSeatsOf(k) { return ((S.snapshot && S.snapshot.panes) || []).filter(function (p) { return p.role_type !== 'shell' && p.role_type !== 'footman' && uiRk(roleKeyOf(p.label)) === k; }); }
  function uiSeatOf(k) { return uiSeatsOf(k)[0] || null; }
  function uiRoleSpelling(k) { return Object.keys((S.pack && S.pack.roles) || {}).find(function (x) { return x.toLowerCase() === k; }) || k; }
  function uiPartnerCfg(label) {
    var k = uiRk(roleKeyOf(label)), list = (S.ui && S.ui.partners) || [];
    for (var i = 0; i < list.length; i++) if (uiRk(list[i].role) === k) return list[i];
    return null;
  }
  function uiShown(k) { return ((S.ui && S.ui.partners) || []).some(function (c) { return uiRk(c.role) === k; }); }
  function uiDefaultName(k, packId) {   // 没改过称呼时，这位伙伴在这套皮肤包里叫什么
    var pk = S.packById[packId], key = pk && pk.roles ? Object.keys(pk.roles).find(function (x) { return x.toLowerCase() === k; }) : null;
    if (key) return pk.roles[key].display_name || k;
    var seat = uiSeatOf(k);
    return seat ? _ui42RoleOf(seat.label).display_name : k;
  }
  function uiFaceKeys() { return Object.keys((S.pack && S.pack.roles) || {}).sort(); }
  function uiFaceUrl(i) {   // face＝皮肤包角色键按字母排序后的序号；序号超了回空串
    var roles = (S.pack && S.pack.roles) || {}, key = uiFaceKeys()[i];
    return (key && roles[key] && roles[key].avatars && roles[key].avatars.idle) || '';
  }
  function uiAvatarUrl(label) {   // 用户改过的头像（上传图优先，其次皮肤包里的第几个）；没改过回空串＝照主题走
    var c = uiPartnerCfg(label);
    if (!c) return '';
    if (c.avatar) return c.avatar;
    if (c.face !== undefined && c.face !== null) return uiFaceUrl(c.face);
    return '';
  }

  /* tao-5917-media-faces-1224：稳定角色头像表（Veda/HaroG/Wiki/tdx/Down/footman*）。
     第2轮（veda 验收打回修正）：上传头像与明确自选序号（非 2/3）一律优先、本表让路；
     仅吃「缺图」与在册旧占位（Lacus 根因页：veda/wiki/down/tdx=2、harog=3）；仅多元台生效；
     J/stark/lacus/audrey/nina/relena 及其他皮肤字节不动。状态字段＝agent_status。回退＝还原本段与下方 avatarUrl、messagePortrait 两处调用。 */
  function stableRoles() {
    return { veda: { ch: 'veda', stale: 2 }, harog: { ch: 'haro', stale: 3 }, wiki: { ch: 'wiki', stale: 2 },
             tdx: { ch: 'tdx', stale: 2 }, down: { ch: 'down', stale: 2 }, footman: { ch: 'footman-mecha', stale: 0 } };
  }
  function stableFaceUrl(label, expr) {
    var k = String(label || '').toLowerCase(), r = null;
    if (/^footman/.test(k)) r = stableRoles().footman;
    else if (stableRoles()[k]) r = stableRoles()[k];
    if (!r) return '';
    var c = uiPartnerCfg(label);
    if (c && c.avatar) return '';                          // 上传头像优先：本表让路
    if (c && c.face != null && c.face !== r.stale) return ''; // 按席指定：仅该席旧占位接管（veda/wiki/down/tdx=2、harog=3）；交叉序号与 footman 任何自选（stale=0）一律让路
    var cs = (S.pack && S.pack.suite && S.pack.suite.characters) || {};
    var base = (cs.audrey && cs.audrey.faces && cs.audrey.faces.normal) || '';
    if (String(base).indexOf('/packs/tao-multi/suites/') !== 0) return ''; // 仅多元台；其他皮肤不碰
    base = base.slice(0, base.lastIndexOf('/') + 1);
    return base ? base + r.ch + '-' + (expr || 'normal') + '.png' : '';
  }
  function stableExpr(status) {
    return ({ idle: 'normal', working: 'determined', thinking: 'thinking', blocked: 'worried', done: 'smile', error: 'sad', unknown: 'normal' })[status] || 'normal';
  }
  /* 挂钩：改过的称呼与头像在所有画面都生效（左栏、对话栏、气泡、专业模式也是）；换主题后定墨色、换文案 */
  var _ui42RoleOf = roleOf, _ui42AvatarUrl = avatarUrl, _ui42RenderLlm = renderLlm,
      _ui42StageBar = renderStageBar, _ui42SendInput = sendInput;
  roleOf = function (label) { var r = _ui42RoleOf(label), c = uiPartnerCfg(label); return (c && c.name) ? { display_name: c.name, title: r.title, avatars: r.avatars } : r; };
  avatarUrl = function (p) { var u = p ? (stableFaceUrl(p.label, stableExpr(p.agent_status)) || uiAvatarUrl(p.label)) : ''; return u || _ui42AvatarUrl(p); };
  renderLlm = function () {
    var r = _ui42RenderLlm();
    if (uiSimple() && S.llm && !S.llm.ready && !$('llm-notify').hidden && { unconfigured: 1, locked: 1, error: 1 }[S.llm.state]) {
      $('llm-notify-text').textContent = { unconfigured: '还没接入 AI：去「设置 → AI 接入」贴上密钥，伙伴才能回话',
        locked: 'AI 的密钥还锁着：输一次密码解锁后，伙伴才能回话', error: 'AI 接口连不上：去「设置 → AI 接入」看看' }[S.llm.state];
    }
    return r;
  };
  renderStageBar = function () {   // 对话栏带头像（简洁）；提示语两个模式同一句（B3）：有当前席位写明「给谁发」，没有时用页面那句静态的
    var r = _ui42StageBar();
    var inp = $('prompt-input'), p = S.paneId ? currentPaneMeta() : null;
    if (S._uiPh0 === undefined) S._uiPh0 = inp.placeholder;
    inp.placeholder = p ? '给' + roleOf(p.label).display_name + '发消息，Enter 发送 / Shift+Enter 换行；输入 / 可选指令和技能' : S._uiPh0;
    if (p && speaker(p)) inp.placeholder = S.pack.suite.dialogue.placeholder.replace('{角色}',roleOf(p.label).display_name);
    if (uiSimple() && p) $('seat-title').insertAdjacentHTML('afterbegin', avatarHtml(p, 'ui-hav'));
    return r;
  };
  S.uiAiNotReady = function () {   // 简洁模式下还没接入 AI：拦下并说明去哪贴密钥。发话的几条路共用（第 45 班合班乙：带附件的发送也要过这道闸）
    if (!(uiSimple() && S.llm && S.llm.state === 'unconfigured')) return false;
    toast('还没接入 AI，伙伴现在回不了话。先去右上角「设置 → AI 接入」贴上密钥；这句话先给你留着。');
    return true;
  };
  sendInput = function () {   // 简洁模式下还没接入 AI：这一句拦下、草稿留着（引擎没有密钥，发进去也没有回话）
    if ($('prompt-input').value.trim() && S.uiAiNotReady()) return;
    return _ui42SendInput();
  };

  function uiTone() {   // 浅色主题下强调色不能当文字色（对比度不到 4.5:1）：按页面底色明暗给 body 挂记号，样式表据此换墨色
    var bg = (S.pack && S.pack.theme && S.pack.theme['--bg']) || '', m = /^#([0-9a-f]{6})$/i.exec(bg), light = false;
    if (m) {
      var c = [0, 2, 4].map(function (i) { var v = parseInt(m[1].substr(i, 2), 16) / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
      light = (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]) > 0.5;
    }
    if (light) document.body.setAttribute('data-ui-light', '1'); else document.body.removeAttribute('data-ui-light');
  }
  function uiCopy() {   // 同一个控件在简洁模式里说人话（README 四十.4.7 术语对照）；专业模式沿用原来的叫法
    var on = uiSimple();
    Array.prototype.forEach.call(document.querySelectorAll('[data-ui-pro]'), function (el) { el.textContent = el.getAttribute(on ? 'data-ui-simple' : 'data-ui-pro'); });
  }
  /* 键盘：Tab 只在最上层的窗口里走（走不到底下的页面）；换主题、开关之后重画了，焦点放回原控件 */
  function uiVisible(el) {
    if (!el || el.closest('[hidden]')) return false;
    if (el.checkVisibility) return el.checkVisibility();   /* Chromium 156 里折叠的 <details> 里的件量得出宽高（378×44）却不可见：checkVisibility 会算上 content-visibility（Chromium 105+ 起有）；老浏览器走下面的宽高判断 */
    var r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    for (var a = el; a && a.nodeType === 1; a = a.parentElement) { var c = getComputedStyle(a); if (c.visibility === 'hidden' || c.display === 'none') return false; }
    return true;
  }
  function uiFocusables(layer) {
    return Array.prototype.filter.call(layer.querySelectorAll('button,input,select,textarea,a[href],[tabindex]'), function (e) {
      return !e.disabled && e.tabIndex >= 0 && uiVisible(e);
    });
  }
  function uiTrapTab(ev, layer) {
    var f = uiFocusables(layer);
    if (!f.length) return;
    var a = document.activeElement, first = f[0], last = f[f.length - 1];
    if (!layer.contains(a)) { ev.preventDefault(); first.focus(); return; }
    if (ev.shiftKey && a === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && a === last) { ev.preventDefault(); first.focus(); }
  }
  function uiInert(on) {   // 向导开着时，底下那一层不响应键盘与点击
    Array.prototype.forEach.call(document.body.children, function (el) {
      if (el.id === 'ui-wizard' || el.id === 'toast' || /^(SCRIPT|STYLE|LINK|META)$/i.test(el.tagName)) return;
      if (on) el.setAttribute('inert', ''); else el.removeAttribute('inert');
    });
  }

  /* ---------------- 初始化向导（四步：选工作台 → 选伙伴 → 接入 AI → 完成） ---------------- */
  function openWizard(fromSettings) {
    if (S.wz) return;
    if (!S.ui) { toast('界面设置不可用：后端还没升级到 0.25.0'); return; }
    if (fromSettings) $('ui-settings').hidden = true;
    S.wz = { step: 1, from: fromSettings ? 'settings' : 'start', theme: uiPackHas(S.ui.theme) ? S.ui.theme : (S.packId || ''), picks: uiRoles().filter(uiShown), names: {}, ai: null };
    if (!S.wz.picks.length) S.wz.picks = uiRoles().slice(0, 1);
    S.uiPick = null; S.uiPickErr = '';
    if (!fromSettings) S._uiAiOpened = true;   // 第一次进来由向导自己问「接不接 AI」，不再自动弹「设置 → AI 接入」
    $('ui-wizard').hidden = false;
    uiInert(true);
    wzShow(1);
  }
  function wzArt(n) { return '<svg class="ui-wz-art" data-wz-art="' + n + '" viewBox="0 0 160 72" aria-hidden="true" focusable="false">' + WZ_ART[n] + '</svg>'; }
  function wzAvatar(seat) {
    var u = avatarUrl(seat);
    return u ? '<img src="' + esc(u) + '" alt="" onerror="this.style.visibility=\'hidden\'">' : '<span></span>';
  }
  function wzShow(step, focusSel, quiet) {
    var w = S.wz;
    if (!w) return;
    w.step = step;
    $('ui-wz-title').textContent = WZ_TITLES[step - 1];
    $('ui-wz-lead').textContent = WZ_LEADS[step - 1];
    Array.prototype.forEach.call(document.querySelectorAll('#ui-wizard [data-wz-dst]'), function (li) {
      var n = +li.getAttribute('data-wz-dst');
      if (n === step) li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
      li.className = n < step ? 'done' : '';
      li.querySelector('.ui-wz-n').textContent = n < step ? '✓' : String(n);
    });
    $('ui-wz-body').innerHTML = [wzTheme, wzPartners, wzAi, wzDone][step - 1]();
    wzNav();
    if (!quiet) { var f = focusSel ? document.querySelector(focusSel) : null; (f || $('ui-wz-title')).focus(); }
    if (step === 3 && !S.llm) loadLlm().then(function () { if (S.wz && S.wz.step === 3) wzShow(3, null, true); });
  }
  function wzNav() {
    var w = S.wz, html = '', key = $('ui-wz-key');
    if (w.step > 1) html += '<button type="button" class="ui-btn ghost" data-wz="prev">上一步</button>';
    if (w.step < 3) html += '<button type="button" class="ui-btn pri" data-wz="next"' + (w.step === 2 && !w.picks.length ? ' disabled' : '') + '>下一步</button>';
    if (w.step === 3) html += '<button type="button" class="ui-btn sec" data-wz="skip-ai">稍后再说</button>' +
      '<button type="button" class="ui-btn pri" data-wz="test-ai"' + (w.busy ? ' disabled' : '') + '>' +
      (w.busy ? '正在连接…' : (S.llm && S.llm.ready && !(key && key.value) ? '下一步' : '测一下并继续')) + '</button>';
    if (w.step === 4) html += '<button type="button" class="ui-btn pri" data-wz="finish">开始和第一位伙伴说第一句</button>';
    $('ui-wz-nav').innerHTML = html;
    $('ui-wz-skip').innerHTML = w.step < 4 ? '<button type="button" class="ui-btn ghost" data-wz="skip">' + (w.from === 'settings' ? '先这样，不改了' : '先随便逛逛') + '</button>' : '';
  }
  function wzTheme() { return workbenchChoices(true); }
  function wzThemePick(id) {
    if (!uiPackHas(id) || !S.wz) return;
    S.wz.theme = id;
    document.querySelectorAll('[data-wz-theme]').forEach(function (b) {
      b.setAttribute('aria-pressed', String(b.getAttribute('data-wz-theme') === id));
    });
  }
  function wzPartners() {
    var roles = uiRoles();
    if (!roles.length) return '<p class="ui-err">这台电脑上还没有能当伙伴的席位。点「先随便逛逛」进去看看。</p>';
    return '<div class="ui-wz-list">' + roles.map(function (k) {
      var r = roleOf(uiSeatOf(k).label), on = S.wz.picks.indexOf(k) >= 0, v = S.wz.names[k], what = r.title || r.display_name;
      if (v === undefined) v = r.display_name;
      return '<div class="ui-wrow"' + (on ? '' : ' data-off') + '><input type="checkbox" id="ui-wz-c-' + esc(k) + '" data-wz-pick="' + esc(k) + '"' + (on ? ' checked' : '') + '>' +
        '<label for="ui-wz-c-' + esc(k) + '" aria-label="选择' + esc(what) + '">' + wzAvatar(uiSeatOf(k)) + '</label>' +
        '<div class="ui-wmid"><input class="ui-pin" data-wz-name="' + esc(k) + '" aria-label="' + esc(what) + '的名字" value="' + esc(v) + '" maxlength="40" autocomplete="off"' + (on ? '' : ' disabled') + '>' +
        '<div class="ui-wrole">' + esc((r.title || '') + (UI_ROLE_LINES[k] ? ' · ' + UI_ROLE_LINES[k] : '')) + '</div></div></div>';
    }).join('') + '</div><p class="ui-err" id="ui-wz-err" role="alert"' + (S.wz.picks.length ? ' hidden' : '') + '>至少留一位伙伴。</p>';
  }
  function wzToggle(c) {
    var k = c.getAttribute('data-wz-pick'), i = S.wz.picks.indexOf(k), err = $('ui-wz-err');
    if (c.checked && i < 0) S.wz.picks.push(k);
    if (!c.checked && i >= 0) S.wz.picks.splice(i, 1);
    var row = c.closest('.ui-wrow');
    if (c.checked) row.removeAttribute('data-off'); else row.setAttribute('data-off', '1');
    row.querySelector('[data-wz-name]').disabled = !c.checked;
    if (err) err.hidden = S.wz.picks.length > 0;
    wzNav();
  }
  function wzAi() {
    var st = S.llm, p0 = llmPresets()[0] || null;
    // 第 50 班（四十.33.1）：预设卡与 #llm-panel 同一套（llmCardsHtml）；点卡联动 base＋模型下拉
    var sel0 = (llmPresets().find(function (x) { return !x.disabled; }) || {}).id || 'custom';
    return '<h3>选哪家 AI</h3><div class="ui-cards llm-presets ui-wz-cards" role="radiogroup" aria-label="选哪家 AI">' +
      llmCardsHtml('data-wz-preset', sel0) + '</div>' +
      '<div class="ui-field"><label for="ui-wz-key">密钥</label><input id="ui-wz-key" class="ui-in" type="password" autocomplete="off" placeholder="粘贴一串密钥">' +
      '<small class="ui-help">在 AI 平台的账号里复制密钥，粘贴到这里。密钥只交给这台电脑保存，不会显示出来。</small></div>' +
      (st && st.ready ? '<p class="ui-okline">AI 已接入，不用再设。要换密钥就贴上新的，再点下面的按钮。</p>' : '') +
      '<details class="ui-adv"><summary>高级：接口地址与模型</summary>' +
      '<div class="ui-field"><label for="ui-wz-base">接口地址</label><input id="ui-wz-base" class="ui-in" autocomplete="off" value="' + esc(p0 ? p0.base_url : '') + '"></div>' +
      '<div class="ui-field"><label for="ui-wz-model">模型</label><select id="ui-wz-model" class="ui-in"><option value="auto">按角色分工（推荐）</option>' +
      (p0 ? (p0.models || []).map(function (m) { return '<option value="' + esc(m) + '">' + esc(m) + '</option>'; }).join('') : '') + '</select>' +
      '<input id="ui-wz-model-custom" class="ui-in" placeholder="或手填模型名" autocomplete="off" hidden></div></details>' +
      '<p class="ui-err" id="ui-wz-err" role="alert" hidden></p>';
  }
  function wzTestAi() {
    var w = S.wz, err = $('ui-wz-err');
    if (!w || w.busy) return;
    var keyEl = $('ui-wz-key'), key = keyEl.value.trim();
    var fail = function (msg) { err.textContent = msg; err.hidden = false; keyEl.focus(); };
    if (!key) {
      if (S.llm && S.llm.ready) { w.ai = 'ok'; return wzShow(4); }
      return fail('先粘贴密钥；现在没有就点「稍后再说」。');
    }
    if (key.length < 8) return fail('密钥太短了（现在 ' + key.length + ' 位）：一般的密钥有 20 位以上，看看是不是没粘贴完整。');
    keyEl.value = '';   // 保存即清：密钥只在这一次请求里走，页面上不留、不回显
    err.hidden = true;
    w.busy = true; wzNav();
    var mc = $('ui-wz-model-custom'), model = $('ui-wz-model').value;
    if (mc && !mc.hidden && mc.value.trim()) model = mc.value.trim();   // 第 50 班：自定义卡亮出的手填模型优先
    api('/api/llm', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_key: key, base_url: $('ui-wz-base').value.trim(), model: model }) }).then(function (st) {
      S.llm = st; renderLlm(); w.busy = false;
      if (st.ready) { w.ai = 'ok'; return wzShow(4); }
      fail('没连上：' + (st.detail || '密钥或接口地址不对') + '。检查一下再试，或者点「稍后再说」。');
      wzNav();
    }).catch(function (e) {
      w.busy = false;
      fail('没连上：' + llmErrText(e));
      wzNav();
    });
  }
  function wzDone() {
    var names = S.wz.picks.map(function (k) { var v = S.wz.names[k]; return (v !== undefined && v.trim()) ? v.trim() : uiDefaultName(k, S.wz.theme); });
    var ai = (S.wz.ai === 'ok' || (S.llm && S.llm.ready)) ? '已接入' : '还没接入，进去后在「设置 → AI 接入」里贴密钥';
    return '<dl class="ui-sum"><div><dt>工作台</dt><dd>' + esc(uiPackName(S.wz.theme)) + '</dd></div><div><dt>伙伴</dt><dd>' + esc(names.join('、')) + '</dd></div>' +
      '<div><dt>AI</dt><dd>' + ai + '</dd></div></dl><h3>怎么说</h3><ul class="ui-tips">' +
      '<li>像交代同事一样，用大白话说就行：要办什么事、有什么要求、什么时候要。</li>' +
      '<li>有文件要给它看，直接把文件拖进对话框，或者点输入框旁的回形针。</li>' +
      '<li>一件事开一个对话来说。想换个话题，点对话栏右上角的「⋯」，选「新对话」。</li>' +
      '<li>伙伴做出来的文件在 AI 的工作文件夹里；要用的时候去「设置 → 功能」打开「打开工作文件夹」。</li></ul>';
  }
  function wzFinish() {
    var w = S.wz;
    if (!w || w.finishing) return;
    w.finishing = true;
    var roles = uiRoles(), old = (S.ui && S.ui.partners) || [];
    S.ui.theme = w.theme;
    S.ui.mode = w.theme === workbenches.pro ? 'pro' : 'simple';
    // 配置里有、这台电脑上暂时没有的伙伴原样留着；这次勾上的按草稿写（没碰过的名字、头像沿用原来的）。
    // 第 47 班甲后半（A4）：角色键是帮手的旧条目不留。
    S.ui.partners = old.filter(function (c) { return roles.indexOf(uiRk(c.role)) < 0 && !uiRoleIsHelper(c.role); }).concat(w.picks.map(function (k) {
      var c = { role: uiRoleSpelling(k) }, o = old.find(function (x) { return uiRk(x.role) === k; }) || {}, v = w.names[k] === undefined ? o.name : w.names[k].trim();
      if (o.role) c.role = o.role;
      if (o.face !== undefined && o.face !== null) c.face = o.face;
      if (o.avatar) c.avatar = o.avatar;
      if (v && v !== uiDefaultName(k, w.theme)) c.name = v;
      return c;
    }));
    return uiSave().then(function () {
      if (!S.wz) return;
      if (S._uiErr) { chooseDesktop(S.packId === workbenches.pro ? 'pro' : S.packId === workbenches.multi ? 'multi' : 'simple'); w.finishing = false; toast('设置没保存上，再点一次试试'); return; }
      var from = w.from;
      wzClose();
      applyUi();
      var seats = uiPartnerSeats();
      if (seats.length) selectPane(seats[0].pane_id);   // 选好第一位伙伴
      setView(preferredView());
      if (from === 'start') toast('都设好了。想改什么，点右上角的「设置」。');
      var inp = $('prompt-input');   // 光标落在输入框：接着就能说第一句
      try { inp.focus({ preventScroll: true }); } catch (e) { inp.focus(); }
    });
  }
  function wzClose() { $('ui-wizard').hidden = true; S.wz = null; uiInert(false); }
  function wzCancel() {   // 从设置里重走时的「先这样，不改了」：不保存，回到设置
    wzClose();
    openSettings('about');
    $('ui-wizard-again').focus();
  }
  function wzSkip() { if (!S.wz) return; if (S.wz.from === 'settings') wzCancel(); else wzFinish(); }

  /* ---------------- 设置 → 伙伴：改名、换头像、上传缩图、显示开关（至少留一位） ---------------- */
  function uiEnsurePartner(k) {
    S.ui.partners = S.ui.partners || [];
    var c = S.ui.partners.find(function (x) { return uiRk(x.role) === k; });
    if (!c) { c = { role: uiRoleSpelling(k) }; S.ui.partners.push(c); }
    return c;
  }
  function uiPartnerSaved() { uiSave(); if (uiSimple()) renderRail(); if (S.paneId) renderStageBar(); }   /* 第 43 班：简洁模式左栏已换成「我的对话」，伙伴改动后重画对话列表（底部头像在里面） */
  function renderUiPartners(focusSel) {
    var roles = uiRoles(), on = roles.filter(uiShown), off = roles.filter(function (k) { return !uiShown(k); }), pick = S.uiPick, err = S.uiPickErr || '';
    function line(k, r) {
      var n = uiSeatsOf(k).length;
      return (r.title || '') + (UI_ROLE_LINES[k] ? ' · ' + UI_ROLE_LINES[k] : '') + (n > 1 ? '（' + n + ' 席共用这一份称呼与头像）' : '');
    }
    function rows(k) {
      var seat = uiSeatOf(k), r = roleOf(seat.label), nm = r.display_name, u = avatarUrl(seat);
      function img() { return u ? '<img class="ui-pav" src="' + esc(u) + '" alt="" onerror="this.style.visibility=\'hidden\'">' : '<span class="ui-pav"></span>'; }
      if (!uiShown(k)) return '<div class="ui-prow ui-poff"><span class="ui-pdim">' + img() + '</span><div class="txt"><b>' + esc(nm) + '</b><small>' + esc(line(k, r)) + '</small></div>' +
        '<button type="button" class="ui-btn sec" data-ui-padd="' + esc(k) + '">添加</button></div>';
      var c = uiPartnerCfg(seat.label) || {}, cur = c.avatar ? 'upload' : (c.face === undefined || c.face === null ? '' : String(c.face));
      return '<div class="ui-prow"><button type="button" class="ui-pav-btn" data-ui-pav="' + esc(k) + '" aria-label="给' + esc(nm) + '换头像" aria-expanded="' + (pick === k) + '">' + img() + '</button>' +
        '<input class="ui-pin" data-ui-pname="' + esc(k) + '" aria-label="' + esc(r.title || nm) + '的名字" value="' + esc(nm) + '" maxlength="40" autocomplete="off">' +
        '<div class="txt"><small>' + esc(line(k, r)) + '</small></div>' +
        '<button type="button" class="ui-switch" role="switch" aria-checked="true" data-ui-pshow="' + esc(k) + '" aria-label="显示' + esc(nm) + '"></button>' +
        (pick === k ? '<div class="ui-pstrip" role="group" aria-label="换头像">' + uiFaceKeys().map(function (x, i) {
          if (!uiFaceUrl(i)) return '';
          return '<button type="button" class="ui-face" data-ui-pface="' + i + '" aria-label="头像 ' + (i + 1) + '" aria-pressed="' + (cur === String(i)) + '">' +
            (uiFaceUrl(i) ? '<img src="' + esc(uiFaceUrl(i)) + '" alt="" onerror="this.style.visibility=\'hidden\'">' : '') + '</button>';
        }).join('') + '<button type="button" class="ui-btn sec" data-ui-pupload="' + esc(k) + '">上传一张图片</button>' +
          '<button type="button" class="ui-btn ghost" data-ui-pclose="' + esc(k) + '">收起</button></div>' : '') + '</div>';
    }
    $('ui-partner-list').innerHTML = '<p class="ui-err" id="ui-partner-err" role="alert"' + (err ? '' : ' hidden') + '>' + esc(err) + '</p>' +
      '<h3>已显示的伙伴</h3>' + on.map(rows).join('') + '<h3>还没添加的</h3>' +
      (off.length ? off.map(rows).join('') : '<p class="ui-note">这台电脑上的伙伴都添加了。</p>');
    if (focusSel) { var f = document.querySelector(focusSel); if (f) f.focus(); }
  }
  function uiAvatarFail(k, msg) {
    S.uiPickErr = msg;
    if ($('ui-settings').hidden || S.uiTab !== 'partners') toast(msg);
    else renderUiPartners('[data-ui-pav="' + k + '"]');
  }

  function ui42Bind() {
    var pane = document.querySelector('.ui-spane'), wz = $('ui-wizard');
    $('ui-wizard-again').onclick = function () { openWizard(true); };
    // T-RUST-6（2026-12-13）：设置 → 关于 → 导出诊断日志（后端强脱敏后的纯文本附件）
    $('ui-debug-bundle').onclick = function () {
      var a = document.createElement('a');
      a.href = '/api/debug/bundle';
      a.download = '';
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast('诊断日志已开始下载（密钥与口令已脱敏）');
    };
    /* 向导 */
    wz.addEventListener('click', function (ev) {
      if (!S.wz) return;
      var b = ev.target.closest('[data-wz]');
      if (b) {
        if (b.disabled) return;
        var act = b.getAttribute('data-wz');
        if (act === 'prev') wzShow(S.wz.step - 1);
        if (act === 'next') wzShow(S.wz.step + 1);
        if (act === 'skip-ai') { S.wz.ai = 'skip'; wzShow(4); }
        if (act === 'test-ai') wzTestAi();
        if (act === 'skip') wzSkip();
        if (act === 'finish') wzFinish();
        return;
      }
      var t = ev.target.closest('[data-wz-theme]');
      if (t) return wzThemePick(t.getAttribute('data-wz-theme'));
      var p = ev.target.closest('[data-wz-preset]');
      if (p) {
        if (p.getAttribute('aria-disabled') === 'true') return;   // 第 50 班：灰卡不可选、不改当前地址
        var id = p.getAttribute('data-wz-preset');
        llmMarkCards('data-wz-preset', id);
        var mc = $('ui-wz-model-custom');
        if (id === 'custom') {   // 自定义：展开高级、亮出手填模型框
          var adv = wz.querySelector('.ui-adv');
          if (adv) adv.open = true;
          if (mc) mc.hidden = false;
          var b = $('ui-wz-base');
          if (b) b.focus();
          return;
        }
        if (mc) { mc.hidden = true; mc.value = ''; }
        var cur = llmPresetById(id);
        if (cur && cur.base_url && $('ui-wz-base')) $('ui-wz-base').value = cur.base_url;
        llmFillModelSelect($('ui-wz-model'), cur, true);
      }
    });
    wz.addEventListener('change', function (ev) { var c = ev.target.closest('[data-wz-pick]'); if (c && S.wz) wzToggle(c); });
    wz.addEventListener('input', function (ev) {
      var n = ev.target.closest('[data-wz-name]');
      if (n && S.wz) S.wz.names[n.getAttribute('data-wz-name')] = n.value;
    });
    /* 伙伴页 */
    pane.addEventListener('click', function (ev) {
      if ($('ui-settings').hidden || S.uiTab !== 'partners' || !S.ui) return;
      var el = ev.target.closest('[data-ui-pshow],[data-ui-padd],[data-ui-pav],[data-ui-pface],[data-ui-pupload],[data-ui-pclose]');
      if (!el) return;
      var k = el.getAttribute('data-ui-pshow') || el.getAttribute('data-ui-padd') || el.getAttribute('data-ui-pav') || el.getAttribute('data-ui-pupload') || el.getAttribute('data-ui-pclose');
      if (el.hasAttribute('data-ui-pshow')) {   // 关掉显示；关到最后一位时拦下
        if (uiRoles().filter(uiShown).length <= 1) { S.uiPickErr = '至少留一位伙伴。'; return renderUiPartners('[data-ui-pshow="' + k + '"]'); }
        S.ui.partners = S.ui.partners.filter(function (c) { return uiRk(c.role) !== k; });
        S.uiPickErr = ''; if (S.uiPick === k) S.uiPick = null;
        uiPartnerSaved();
        return renderUiPartners('[data-ui-padd="' + k + '"]');
      }
      if (el.hasAttribute('data-ui-padd')) { uiEnsurePartner(k); S.uiPickErr = ''; uiPartnerSaved(); return renderUiPartners('[data-ui-pav="' + k + '"]'); }
      if (el.hasAttribute('data-ui-pav')) {   // 头像点开／收起换头像那一行（就在这一行下面展开，焦点留在头像上）
        S.uiPick = S.uiPick === k ? null : k; S.uiPickErr = '';
        return renderUiPartners('[data-ui-pav="' + k + '"]');
      }
      if (el.hasAttribute('data-ui-pface')) {   // 选皮肤包里的一个头像
        var who = S.uiPick, c = uiEnsurePartner(who);
        c.face = +el.getAttribute('data-ui-pface'); delete c.avatar; S.uiPick = null; S.uiPickErr = '';
        uiPartnerSaved();
        return renderUiPartners('[data-ui-pav="' + who + '"]');
      }
      if (el.hasAttribute('data-ui-pupload')) { S.uiPickRole = k; return $('ui-avatar-file').click(); }
      if (el.hasAttribute('data-ui-pclose')) { S.uiPick = null; return renderUiPartners('[data-ui-pav="' + k + '"]'); }
    });
    pane.addEventListener('change', function (ev) {   // 改名字：清空或改回主题里的称呼＝不存名字
      var inp = ev.target.closest('[data-ui-pname]');
      if (!inp || $('ui-settings').hidden || S.uiTab !== 'partners' || !S.ui) return;
      var k = inp.getAttribute('data-ui-pname'), v = inp.value.trim(), def = _ui42RoleOf(uiSeatOf(k).label).display_name, c = uiEnsurePartner(k);
      if (v && v !== def) c.name = v; else delete c.name;
      inp.value = v || def;
      S.uiPickErr = '';
      uiPartnerSaved();
    });
    /* 上传头像：只收图片；长边缩到 256 像素以内、转成 data:image/ 内嵌进配置（一张照片不会把配置撑到几兆） */
    $('ui-avatar-file').addEventListener('change', function () {
      var f = this.files && this.files[0], k = S.uiPickRole;
      this.value = '';
      if (!f || !k || !S.ui) return;
      if (!/^image\//i.test(f.type)) return uiAvatarFail(k, '这不是图片文件，换一张 JPG 或 PNG 试试。');
      var rd = new FileReader();
      rd.onload = function () {
        var pic = new Image();
        pic.onload = function () {
          var s, c, url;
          if (!(pic.width > 0 && pic.height > 0)) return uiAvatarFail(k, '这张图片读不出来，换一张试试。');
          s = Math.min(1, 256 / Math.max(pic.width, pic.height));
          c = document.createElement('canvas');
          c.width = Math.max(1, Math.round(pic.width * s));
          c.height = Math.max(1, Math.round(pic.height * s));
          try { c.getContext('2d').drawImage(pic, 0, 0, c.width, c.height); url = c.toDataURL('image/png'); } catch (e) { return uiAvatarFail(k, '这张图片读不出来，换一张试试。'); }
          if (!url || url.length > 390000) return uiAvatarFail(k, '这张图片太大，换一张小一点的试试。');
          var cfg = uiEnsurePartner(k);
          cfg.avatar = url; delete cfg.face;
          S.uiPick = null; S.uiPickErr = '';
          uiPartnerSaved();
          if (!$('ui-settings').hidden && S.uiTab === 'partners') renderUiPartners('[data-ui-pav="' + k + '"]');
          toast('头像换好了。');
        };
        pic.onerror = function () { uiAvatarFail(k, '这张图片读不出来，换一张试试。'); };
        pic.src = String(rd.result);
      };
      rd.readAsDataURL(f);
    });
    /* 键盘：Esc 一层一层收（先收换头像那一行，再收向导）；Tab 只在最上层的窗口里走。
       这一段先于第 41 班的 uiBind 登记，所以能抢先处理、不让底下一层跟着收 */
    document.addEventListener('keydown', function (ev) {
      var wzOn = !$('ui-wizard').hidden;
      if (ev.key === 'Escape') {
        if (wzOn) { ev.stopImmediatePropagation(); wzSkip(); return; }
        if (!$('ui-settings').hidden && S.uiPick) {
          ev.stopImmediatePropagation();
          var k = S.uiPick;
          S.uiPick = null; S.uiPickErr = '';
          renderUiPartners('[data-ui-pav="' + k + '"]');
        }
        return;
      }
      if (ev.key !== 'Tab' || ev.ctrlKey || ev.altKey || ev.metaKey) return;
      var layer = wzOn ? wz : ($('ui-settings').hidden ? null : $('ui-settings'));
      if (layer) uiTrapTab(ev, layer);
    });
  }

  /* ---------------- v0.26.0 第 43 班（对话＝项目·一）：简洁模式左栏＝「我的对话」＋只读回看（README 四十.12）----------------
     左栏（只改简洁模式；专业模式一个控件不动）：顶部「＋ 新对话」；下面是「我的对话」列表（置顶在最前，
     其余按最近更新倒序）；一条都没有时给一句引导；归档的默认不显示，底部「已归档（N）」点开才看；
     最底下一排伙伴头像（沿用 .ui-partner[data-ui-pid]，点谁切到谁）。
     列表每 5 秒重取一次（页面在后台时不取）；人正在改名、或「⋯」弹层开着时只原位更新状态字，不重画整栏。
     点开一条旧对话＝只读回看：不发任何写请求、气泡上不绑任何按键；输入区收起，换成「新开一个对话」。 */
  S.conv = { items: null, open: null, showArchived: false, renaming: null, popFor: null, sig: '', loading: false, bySeat: {}, histOpen: false };
  S.tree = { ws: {} };   // 四十.26.1：展开状态记页面内存（人点过的）；换席位不丢、刷新复位（第 53a 班：两层树只剩 ws 一层）

  var CONV_WORDS = { idle: '待命', working: '正在处理', blocked: '等您处理', done: '做完待看' };

  function convPane(seat) {
    return seat ? ((S.snapshot && S.snapshot.panes) || []).find(function (p) { return p.pane_id === seat.pane_id; }) || null : null;
  }
  function convAvatar(seat) {
    var p = convPane(seat) || (seat ? { label: seat.role || '', agent_status: 'idle' } : null);
    return p ? avatarHtml(p, 'ui-av') : '<span class="avatar ui-av"></span>';
  }
  function convIsSelected(it) {
    return (it.state === 'current' && it.seat && it.seat.pane_id === S.paneId) ||
      !!(S.conv.open && S.conv.open.session_id === it.session_id);
  }
  function convSort(a, b) {
    var ca = a.state === 'current' ? 0 : 1, cb = b.state === 'current' ? 0 : 1;
    if (ca !== cb) return ca - cb;                               // 四十.26.1：当前对话排最前
    if (a.archived !== b.archived) return a.archived ? 1 : -1;   // 归档的永远排最后
    if (a.pinned !== b.pinned) return a.pinned ? -1 : 1;         // 置顶的在前
    return (b.mtime || 0) - (a.mtime || 0);                      // 其余按最近更新倒序
  }
  function loadConversations() {
    S.conv.loading = true;
    return api('/api/conversations?archived=1').then(function (d) {
      S.conv.items = (d && d.items) || [];
      S.conv.loading = false;
      renderRail();
    }, function () { S.conv.loading = false; if (!S.conv.items) S.conv.items = []; });
  }
  function convStHtml(st) {
    return st ? '<span class="dot ' + statusClass(st) + '"></span>' + (CONV_WORDS[st] || st) : '';
  }
  function convRowHtml(it) {
    var sel = convIsSelected(it);
    var cls = 'ui-conv' + (it.pinned ? ' ui-conv-pin' : '') + (it.legacy ? ' ui-conv-legacy' : '') + (it.named ? ' ui-conv-named' : '');
    var main = '<button type="button" class="ui-conv-main">' + convAvatar(it.seat) +
      '<span class="ui-conv-mid"><span class="ui-conv-title">' + esc(it.title) + '</span>' +
      (it.state === 'current' ? '<span class="ui-conv-tag">当前</span>' : '') +
      (it.legacy ? '<span class="ui-conv-tag">更早的对话</span>' : '') + '</span>' +
      '<span class="ui-conv-side">' + (it.pinned ? '<span class="ui-conv-flag">📌</span>' : '') +
      (it.named ? '<span class="ui-conv-flag">✏️</span>' : '') +
      '<span class="ui-conv-time">' + esc(it.mtime_text || '') + '</span>' +
      '<span class="ui-st">' + convStHtml(it.status) + '</span></span></button>';
    var rename = '';
    if (S.conv.renaming === it.session_id) {
      main = '';
      rename = '<div class="ui-conv-rename">' + convAvatar(it.seat) +
        '<input id="ui-conv-name" class="ui-in" type="text" value="' + esc(it.title) + '" maxlength="80" aria-label="对话的名字">' +
        '<button type="button" data-ui-act="rename-save">保存</button>' +
        '<button type="button" data-ui-act="rename-cancel">取消</button></div>';
    }
    var pop = '';
    if (S.conv.popFor === it.session_id) {
      pop = '<div class="ui-conv-pop" role="menu">' +
        '<button type="button" role="menuitem" data-ui-act="rename">改名</button>' +
        '<button type="button" role="menuitem" data-ui-act="pin">' + (it.pinned ? '取消置顶' : '置顶') + '</button>' +
        '<button type="button" role="menuitem" data-ui-act="archive">' + (it.archived ? '取消归档' : '归档') + '</button></div>';
    }
    return '<div class="' + cls + '" data-ui-sid="' + esc(it.session_id) +
      '" data-ui-pid="' + esc((it.seat && it.seat.pane_id) || '') +
      '" data-ui-state="' + esc(it.state || '') + '" data-ui-status="' + esc(it.status || '') + '"' +
      (sel ? ' aria-current="true"' : '') + '>' + main + rename +
      '<button type="button" class="ui-conv-menu" aria-label="更多操作"' + (rename ? ' hidden' : '') + '>⋯</button>' + pop + '</div>';
  }
  /* ---- 统一左栏树（四十.26）：两个模式同一棵树——工作区/队伍卡 → 席位 → 历史对话 ---- */

  var SEAT_WORDS = { idle: '待命', working: '正在处理', blocked: '卡住了', done: '做完了' };

  function paneById(pid) {
    return (S.snapshot && S.snapshot.panes || []).find(function (p) { return p.pane_id === pid; }) || null;
  }
  function curWsLabel() {
    var p = paneById(S.paneId);
    return p ? (p.ws_label || '') : '';
  }
  function treeOpenOf(map, key, dflt) {
    return (map && map[key] !== undefined) ? !!map[key] : dflt;
  }
  function seatKeyOf(p) { return p.seat_key || p.label || ''; }
  /* 26.1：伙伴行＝显示中的伙伴（uiPartnerSeats 口径，开「看终端」时含 shell）；帮手行＝footman；其余非 shell＝其他席位行 */
  function seatKindOf(p) {
    if (p.role_type === 'footman') return 'helper';
    return uiPartnerSeats().some(function (x) { return x.pane_id === p.pane_id; }) ? 'partner' : 'other';
  }
  /* 26.1：对话行挂到哪一位名下按席位键比（it.seat.label 对快照里的 seat_key；格号对不上时以席位键为准）。
     伙伴席位用默认清单；帮手与没勾成伙伴的席位用 bySeat 缓存（第一次展开才取数）。 */
  function seatConvsOf(p) {
    var key = seatKeyOf(p);
    var src = (seatKindOf(p) === 'partner') ? (S.conv.items || []) : ((S.conv.bySeat[p.pane_id] || {}).items || []);
    return src.filter(function (x) { return x.seat && x.seat.label === key; });
  }
  function seatConvRowsHtml(p) {
    var rows = seatConvsOf(p).filter(function (x) { return S.conv.showArchived ? x.archived : !x.archived; });
    rows.sort(convSort);
    S.conv.full = S.conv.full || {};
    var shown = S.conv.full[p.pane_id] ? rows : rows.slice(0, 5);   // 第 51 班：只展近期最多 5 条，超过给「更多历史对话」入口
    var html = shown.map(convRowHtml).join('');
    if (!S.conv.full[p.pane_id] && rows.length > 5) {
      html += '<button type="button" class="ui-conv-more" data-ui-more="' + esc(p.pane_id) +
        '">更多历史对话（共 ' + rows.length + ' 条）…</button>';
    }
    return html;
  }
  /* 帮手与没勾成伙伴的席位展开时取数（26.1 取数；隔 30 秒以上重取） */
  function seatConvFresh(pid) { var c = S.conv.bySeat[pid]; return c && (Date.now() - c.at) < 30000; }
  function loadSeatConvs(pid) {
    if (seatConvFresh(pid)) return;
    S.conv._seatLoading = S.conv._seatLoading || {};
    if (S.conv._seatLoading[pid]) return;   // 第 51 班：在途防抖——renderRail 自动取数每 5 秒轮询会重复触发
    S.conv._seatLoading[pid] = true;
    api('/api/conversations?archived=1&seat=' + encodeURIComponent(pid)).then(function (d) {
      S.conv.bySeat[pid] = { at: Date.now(), items: (d && d.items) || [] };
      delete S.conv._seatLoading[pid];
      renderRail();
    }, function () {
      if (!S.conv.bySeat[pid]) S.conv.bySeat[pid] = { at: Date.now(), items: [] };
      delete S.conv._seatLoading[pid];
      renderRail();
    });
  }
  function findConv(sid) {
    var it = (S.conv.items || []).find(function (x) { return x.session_id === sid; });
    if (it) return it;
    for (var pid in S.conv.bySeat) {
      var f = ((S.conv.bySeat[pid] || {}).items || []).find(function (x) { return x.session_id === sid; });
      if (f) return f;
    }
    return null;
  }
  /* 第 53a 班：这一队（或单席）在左栏树里的「对话席位」＝队长（战队）或第一个可对话席位（单席/常驻坞）；
     footman 帮手与 shell 终端席都不进树（shell 有终端没对话）。 */
  function wsTreeLead(wl) {
    var ps = wsPanes(wl).filter(function (p) { return p.role_type !== 'footman' && p.role_type !== 'shell'; });
    return ps.find(function (p) { return p.role_type === 'captain'; }) || ps[0] || null;
  }
  /* T-UX-2 班：这块是不是常驻坞（按 workspace 对象的 type 判断；「＋」展开席位清单、不取对话） */
  function wsIsResident(wl) {
    var w = wsOfLabel(wl);
    return !!w && wsTypeOf(w) === 'resident';
  }
  /* 26.1 基础上第 53a 班彻底两层化（README 四十.35.1③ 口径改）：顶层直接是战队/单席卡，行首「＋」
     直接展开该队队长（或单席）近期最多 5 个非归档对话（超 5 给「更多历史对话」入口）；
     中间席位行整层删，左栏树绝不出现任何 footman 帮手。简洁模式没有可列席位就不列卡。
     T-UX-2 班特例（J 真机反馈第 2 件）：常驻坞卡「＋」展开的是具体常驻席位（点谁切到谁），不出历史对话。 */
  function wsTreeHtml(w) {
    var wl = w.label;
    var all = wsPanes(wl).filter(function (p) { return p.role_type !== 'shell' || uiFeatOn('terminal'); });
    var seats = all.filter(function (p) { return p.role_type !== 'footman'; });
    var simple = uiSimple();
    if (simple && !seats.length) return '';   // 只有 shell／只有组员的区：简洁模式不列（原口径）
    var lead = wsTreeLead(wl);
    var open = treeOpenOf(S.tree.ws, wl, wl === curWsLabel());
    var card = wsCardHtml(w);
    var isRes = wsTypeOf(w) === 'resident';   // T-UX-2 班：常驻坞特例——「＋」的二级菜单是常驻席位清单
    var tw = lead ?
      '<button type="button" class="ui-tree-tw' + (open ? ' on' : '') + '" data-ui-tw="ws:' + esc(wl) + '" aria-expanded="' + (open ? 'true' : 'false') + '" aria-label="展开或收起 ' + esc(wl) + (isRes ? ' 的常驻席位' : ' 的历史对话') + '">' + (open ? '−' : '＋') + '</button>' : '';
    if (isRes) {
      return '<div class="ui-tree-ws' + (wl === curWsLabel() ? ' ui-ws-cur' : '') + '" data-ui-ws="' + esc(wl) + '">' + tw + card +
        '<div class="ui-tree-kids ui-res-agents" data-ui-kids="ws:' + esc(wl) + '"' + (open ? '' : ' hidden') + '>' +
        seats.map(residentAgentHtml).join('') + '</div></div>';
    }
    var rows = lead ? seatConvRowsHtml(lead) : '';
    var convs = lead ? '<div class="ui-tree-convs" data-ui-convs="' + esc(lead.pane_id) + '"' + ((open && rows) || S.conv.showArchived ? '' : ' hidden') + '>' + rows + '</div>' : '';
    return '<div class="ui-tree-ws' + (wl === curWsLabel() ? ' ui-ws-cur' : '') + '" data-ui-ws="' + esc(wl) + '">' + tw + card +
      '<div class="ui-tree-kids" data-ui-kids="ws:' + esc(wl) + '"' + (open && convs ? '' : ' hidden') + '>' + convs + '</div></div>';
  }
  /* T-UX-2 班：常驻坞「＋」的二级菜单行——具体常驻席位（点谁切到谁；不带历史对话） */
  function residentAgentHtml(p) {
    var nm = roleOf(p.label).display_name;
    return '<button type="button" class="ui-res-agent' + (p.pane_id === S.paneId ? ' active' : '') +
      '" data-respid="' + esc(p.pane_id) + '" aria-label="切到 ' + esc(nm) + '" title="切到这位常驻席对话">' +
      avatarHtml(p, 'sm') +
      '<span class="ui-res-name">' + esc(nm) + '</span>' +
      '<span class="ui-res-st"><span class="dot ' + statusClass(p.agent_status) + '"></span> ' +
      esc(statusText(p.agent_status)) + '</span></button>';
  }
  function convPatchRows(items) {
    // 人正在改名、或「⋯」弹层开着：不重画整栏，只把每条的状态字与选中记号原位更新（改名那一条整个不动）
    var nav = $('pane-list');
    Array.prototype.forEach.call(nav.querySelectorAll('.ui-conv'), function (row) {
      if (row.querySelector('#ui-conv-name')) return;
      var sid = row.getAttribute('data-ui-sid');
      var it = items.find(function (x) { return x.session_id === sid; });
      if (!it) return;
      row.setAttribute('data-ui-status', it.status || '');
      var st = row.querySelector('.ui-st');
      if (st) st.innerHTML = convStHtml(it.status);
      if (convIsSelected(it)) row.setAttribute('aria-current', 'true'); else row.removeAttribute('aria-current');
    });
  }
  /* 统一渲染（四十.26.1）：两个模式同一棵树——renderRail 名字保留（三十多处调用点不动），
     专业模式 renderTree（上面 431 行那段与 43 班挂钩）也落到这里。 */
  function renderRail() {
    var nav = $('pane-list');
    if (!nav || !S.snapshot) return;
    syncDesktop();
    if (desktop() === 'pro') return codeNavigator(nav);
    if (desktop() === 'multi') return multiNavigator(nav);
    nav._deskMarkup = null;
    if (S.conv.items === null && !S.conv.loading) loadConversations();
    var items = (S.conv.items || []);
    var archivedN = items.filter(function (x) { return x.archived; }).length;
    var shownN = items.filter(function (x) { return S.conv.showArchived ? x.archived : !x.archived; }).length;
    /* 人正在改名、或「⋯」弹层开着：不重画整栏（改名那条整个不动），只原位更新其他条的状态字。
       但前提是对应的输入框／弹层已经画在屏上——刚点开「⋯」或「改名」时弹层还没画出来，得先走下面的整栏重画把它画上。 */
    var popOnScreen = !S.conv.popFor || nav.querySelector('.ui-conv[data-ui-sid="' + S.conv.popFor + '"] .ui-conv-pop');
    var nameOnScreen = !S.conv.renaming || nav.querySelector('#ui-conv-name');
    if ((S.conv.renaming || S.conv.popFor) && popOnScreen && nameOnScreen && nav.querySelector('.ui-conv')) return convPatchRows(items);
    /* 整栏重画前记下列表滚动位置，画完放回（第 43 班线 E：点「⋯」、改名、置顶、归档后不丢位置；
       线 N 补横向：窄屏横条是横着滚的，开关弹层前后横滚位置也不能丢） */
    var keepScroll = nav.querySelector('#ui-conv-list');
    var savedScroll = keepScroll ? keepScroll.scrollTop : 0;
    var savedScrollX = keepScroll ? keepScroll.scrollLeft : 0;
    var keepStrip = nav.querySelector('.ui-tree-convs:not([hidden])');   // 四十.26.4：当前席位的历史对话横条自己的横向滚动位置也不丢
    var savedStripX = keepStrip ? keepStrip.scrollLeft : 0;
    var wss = S.snapshot.workspaces || [];
    var html = taskNavHtml();
    /* 第 51 班：组员（footman）不进树——当前席位是组员时（只从 #ws-tabs 的 🛠️ footman 网格进来），
       这一位的历史对话条单独补在列表末尾，「历史」钮（hist-on）照常开合、自动取数。 */
    var curPane51 = paneById(S.paneId);
    if (curPane51 && curPane51.role_type === 'footman') {
      html += '<div class="ui-tree-convs ui-conv-solo" data-ui-convs="' + esc(curPane51.pane_id) + '"' +
        ((S.conv.histOpen || S.conv.showArchived) ? '' : ' hidden') + '>' + seatConvRowsHtml(curPane51) + '</div>';
      if (!seatConvFresh(curPane51.pane_id)) loadSeatConvs(curPane51.pane_id);
    }
    /* 第 53a 班：两层树的展开区直接挂队长（或单席）的对话条——非伙伴席位的对话不在主清单里，
       可见的展开条自动取数（伙伴席位用主清单，不用取；seatConvFresh 30 秒内不重取）。 */
    wss.forEach(function (w) {
      var lp = wsTreeLead(w.label);
      if (lp && seatKindOf(lp) !== 'partner' && !wsIsResident(w.label) && treeOpenOf(S.tree.ws, w.label, w.label === curWsLabel()) && !seatConvFresh(lp.pane_id)) loadSeatConvs(lp.pane_id);
    });
    html += '</div>' +
      '<div id="ui-conv-empty"' + (!shownN && !S.conv.showArchived ? '' : ' hidden') + '>还没有对话。在队伍里点一位伙伴，跟他说第一句话就行。</div>' +
      '<button type="button" id="ui-conv-archived" aria-pressed="' + (S.conv.showArchived ? 'true' : 'false') + '"' + (archivedN ? '' : ' hidden') + '>已归档（' + archivedN + '）</button>';
    nav.innerHTML = html;
    nav.classList.toggle('hist-on', !!S.conv.histOpen);   // 四十.26.4：窄屏点「历史」才出当前席位的历史对话横条
    var list = $('ui-conv-list');
    if (list) {
      /* 放回滚动位置会触发一次 scroll 事件；挂起「滚动就收弹层」的判断，到下一帧再恢复（线 N）。
         不挂的话，宽屏贴底的行一开「⋯」就被这次放回触发的 scroll 立刻收掉（开发实例 D7 实测踩到）。 */
      if (list.scrollTop !== savedScroll) {
        S.conv.skipPopClose = true;
        list.scrollTop = savedScroll;
      }
      if (list.scrollLeft !== savedScrollX) {
        S.conv.skipPopClose = true;
        list.scrollLeft = savedScrollX;
      }
      var strip2 = nav.querySelector('.ui-tree-convs:not([hidden])');
      if (strip2 && strip2.scrollLeft !== savedStripX) {
        S.conv.skipPopClose = true;
        strip2.scrollLeft = savedStripX;
      }
      if (S.conv.skipPopClose) {
        requestAnimationFrame(function () { S.conv.skipPopClose = false; });
      }
    }
    /* 靠近底部的行「⋯」弹层往上弹，整块落在列表区看得见的部分里；上下都放不下就保持往下弹（宽屏照旧，线 E）。
       窄屏（≤760px）：弹层是固定定位（CSS 那边改的），位置按这一行的「⋯」按钮现算——
       弹层右缘对齐按钮右缘、落在横条下方，下面放不下才往上，左右不出视口；不归横条的 overflow 裁（线 N）。 */
    var popRow = S.conv.popFor && list ? list.querySelector('.ui-conv[data-ui-sid="' + S.conv.popFor + '"] .ui-conv-pop') : null;
    if (popRow && window.innerWidth > 760) {
      var pb = popRow.getBoundingClientRect(), lr = list.getBoundingClientRect();
      var limB = Math.min(lr.bottom, window.innerHeight), limT = Math.max(lr.top, 0);
      if (pb.bottom > limB) {
        popRow.classList.add('up');
        if (popRow.getBoundingClientRect().top < limT) popRow.classList.remove('up');   // 上面也放不下：保持往下弹
      }
    } else if (popRow) {
      var menuBtn = popRow.parentElement.querySelector('.ui-conv-menu');
      if (menuBtn) {
        var pr = popRow.getBoundingClientRect(), br = menuBtn.getBoundingClientRect();
        var popLeft = br.right - pr.width, popTop = br.bottom + 6;
        if (popTop + pr.height > window.innerHeight - 4) {
          var popTop2 = br.top - pr.height - 6;
          if (popTop2 >= 0) popTop = popTop2;   // 下面放不下、上面放得下才往上；都放不下保持往下
        }
        if (popLeft < 8) popLeft = 8;   // 左右不出视口
        // 钳位用 documentElement.clientWidth：innerWidth 含竖滚动条槽（390 视口实际可用只有 375），
        // 按 innerWidth 钳会把弹层右缘压进滚动条下面，四角命中量不过（四十.26.4 左右不出视口）
        if (popLeft + pr.width > document.documentElement.clientWidth - 8) popLeft = document.documentElement.clientWidth - 8 - pr.width;
        popRow.style.left = Math.round(popLeft) + 'px';
        popRow.style.top = Math.round(popTop) + 'px';
      }
    }
    var inp = $('ui-conv-name');
    if (inp) { inp.focus(); try { inp.select(); } catch (e) { /* 老浏览器不管 */ } }
  }

  function convPatchItem(it) {
    /* UX20-5c：按 session_id 同步已存在的主清单条目与各 bySeat 缓存条目；未命中不往主清单插
       （bySeat-only 会话不进主清单），其余项与 bySeat 缓存元数据（at 等）保持不动。
       UX20-5f：PATCH 真实响应的 seat 可能不存在或三字段全空，整条替换会抹掉缓存里已知的
       seat.label，seatConvsOf 按 label 过滤即丢行（5e E2g/E2h 实证）——各已命中条目独立合并：
       响应 seat 不存在或 label 为空且该处缓存原 seat.label 非空时，保留该处缓存原 seat；
       其余字段采用响应；非空响应 seat 权威覆盖。不改响应对象、不造席、不插项。 */
    function mergedCopy(old) {
      var out = {}, f;
      for (f in old) out[f] = old[f];
      for (f in it) out[f] = it[f];
      if (!(it.seat && it.seat.label) && old.seat && old.seat.label) out.seat = old.seat;
      return out;
    }
    var items = S.conv.items || [];
    for (var k = 0; k < items.length; k++) if (items[k].session_id === it.session_id) { items[k] = mergedCopy(items[k]); break; }
    var bySeat = S.conv.bySeat || {};
    for (var pid in bySeat) {
      var arr = (bySeat[pid] || {}).items || [];
      for (var j = 0; j < arr.length; j++) if (arr[j].session_id === it.session_id) { arr[j] = mergedCopy(arr[j]); break; }
    }
    renderRail();
  }
  function convRenameSave() {
    var sid = S.conv.renaming, inp = $('ui-conv-name');
    if (!sid || !inp) return;
    api('/api/conversations/' + encodeURIComponent(sid), { method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: inp.value }) })
      .then(function (it) { S.conv.renaming = null; convPatchItem(it); })
      .catch(function (e) { toast('名字没存上：' + e.message); });
  }
  function convRenameCancel() { S.conv.renaming = null; renderRail(); }
  function convAct(sid, act) {
    var it = findConv(sid);   // UX20-5c：复用跨两处查找，bySeat-only 会话也能改名/置顶/归档
    if (!it) return;
    if (act === 'rename') { S.conv.popFor = null; S.conv.renaming = sid; return renderRail(); }
    var body = {};
    if (act === 'pin') body = { pinned: !it.pinned };
    if (act === 'archive') body = { archived: !it.archived };
    api('/api/conversations/' + encodeURIComponent(sid), { method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body) })
      .then(function (out) {
        S.conv.popFor = null;   // 动完收菜单：整栏按新顺序重画（置顶要跑到最前、归档要从列表消失，原位更新做不到这两件事）
        if (act === 'archive' && S.conv.showArchived && !out.archived) S.conv.showArchived = false;   // 取消归档＝回默认列表
        convPatchItem(out);
      })
      .catch(function (e) { toast('没改成功：' + e.message); });
  }
  function convNew() {
    var p = currentPaneMeta();
    if (!p) return;
    if (p.agent_status === 'working' || p.agent_status === 'blocked') {
      toast(roleOf(p.label).display_name + ' 正在处理别的事，等一下再开新对话');
      return;
    }
    // 当前的会话本来就一句没说：不用清，直接把光标放到输入框
    if (S.current && !(S.current.messages || []).length) {
      var inp = $('prompt-input');
      try { inp.focus({ preventScroll: true }); } catch (e) { inp.focus(); }
      return;
    }
    $('clear-btn').click();   // 复用现有「⋯ → 新对话」那个动作
  }
  function railClick(ev) {
    var t = ev.target, row, sid, it;
    if (t.closest('#ui-conv-new')) return convNew();
    if (t.closest('#new-ws-btn')) return openNewWorkspace('team');
    if (t.closest('#ui-conv-hist')) { S.conv.histOpen = !S.conv.histOpen; return renderRail(); }
    if (t.closest('#ui-conv-archived')) { S.conv.showArchived = !S.conv.showArchived; return renderRail(); }
    var more = t.closest('[data-ui-more]');   // 第 51 班：席位行「更多历史对话」→ 展开该席位全量（帮手/未勾伙伴先按需取数再画）
    if (more) {
      var mp = more.getAttribute('data-ui-more');
      S.conv.full = S.conv.full || {}; S.conv.full[mp] = true;
      var mpp = paneById(mp);
      if (mpp && seatKindOf(mpp) !== 'partner') loadSeatConvs(mp);
      return renderRail();
    }
    var tw = t.closest('[data-ui-tw]');
    if (tw) {
      var key = tw.getAttribute('data-ui-tw') || '';
      var ci = key.indexOf(':'), kind = ci >= 0 ? key.slice(0, ci) : key, kk = ci >= 0 ? key.slice(ci + 1) : '';
      if (kind === 'ws') {   // 第 53a 班：两层树只剩 ws 一层展开钮——「＋」直接展该队队长（或单席）近 5 对话
        var op = !treeOpenOf(S.tree.ws, kk, kk === curWsLabel());
        S.tree.ws[kk] = op;
        if (op) { var lp = wsTreeLead(kk); if (lp && seatKindOf(lp) !== 'partner' && !wsIsResident(kk)) loadSeatConvs(lp.pane_id); }   // 非伙伴席位第一次展开才取数（常驻坞展开的是席位清单，不取对话——T-UX-2）
      }
      return renderRail();
    }
    var pill = t.closest('[data-pill]');   // 四十.26.1：兵力胶囊照旧进帮手网格（旧 renderTree 里的绑定随旧函数删了，这里补回）
    if (pill) { ev.stopPropagation(); return openGrid(pill.getAttribute('data-pill'), 'footman'); }
    var res = t.closest('[data-respid]');   // T-UX-2 班：常驻坞二级菜单点具体席位＝直接切过去对话（不出历史对话）
    if (res) return selectPane(res.getAttribute('data-respid'));
    var card = t.closest('.team-card');
    if (card) {
      var wl = card.getAttribute('data-team');
      if (window.innerWidth <= 760) {   // T-UX-1 班收窄：26.4「只展开不选席」只归窄屏（两个模式不变）；
        S.tree.ws[wl] = !treeOpenOf(S.tree.ws, wl, wl === curWsLabel());   // 宽屏简洁/专业同一行为：选队长（没有队长选第一位）并展开，#ws-tabs 随席位走
        return renderRail();
      }
      S.tree.ws[wl] = true;   // 宽屏（两个模式一致）：选到这一队的队长（没有队长选第一位）并展开这张卡
      if (card.getAttribute('data-hascap') === '1') {
        var cap = wsPanes(wl).find(function (p) { return p.role_type === 'captain'; });
        if (cap) return selectPane(cap.pane_id);
      }
      var only = wsPanes(wl)[0];
      if (only) return selectPane(only.pane_id);
      return renderRail();
    }
    var act = t.closest('[data-ui-act]');
    if (act) {
      row = act.closest('.ui-conv'); sid = row && row.getAttribute('data-ui-sid');
      if (!sid) return;
      var a = act.getAttribute('data-ui-act');
      if (a === 'rename-save') { if (S.conv.renaming === sid) convRenameSave(); return; }
      if (a === 'rename-cancel') { if (S.conv.renaming === sid) convRenameCancel(); return; }
      return convAct(sid, a);
    }
    var menu = t.closest('.ui-conv-menu');
    if (menu) {
      row = menu.closest('.ui-conv'); sid = row && row.getAttribute('data-ui-sid');
      S.conv.popFor = (S.conv.popFor === sid) ? null : sid;
      return renderRail();
    }
    var main = t.closest('.ui-conv-main');
    if (main) {
      row = main.closest('.ui-conv'); sid = row && row.getAttribute('data-ui-sid');
      it = findConv(sid);
      if (!it) return;
      if (it.state === 'current' && it.seat && it.seat.pane_id) selectPane(it.seat.pane_id);
      else openConvReview(sid, row.getAttribute('data-ui-pid') || undefined);
    }
  }
  function railKeydown(ev) {
    var inp = ev.target;
    if (!inp || inp.id !== 'ui-conv-name') return;
    if (ev.key === 'Enter') { ev.preventDefault(); convRenameSave(); }
    else if (ev.key === 'Escape') { ev.preventDefault(); convRenameCancel(); }
  }

  /* ---- 只读回看：点开一条旧对话，主区换回看视图；不发任何写请求，气泡上不绑按键 ---- */
  function applyReviewUi() {
    var on = !!S.conv.open;
    syncDesktop();
    if (on) document.body.setAttribute('data-ui-review', '1');
    else document.body.removeAttribute('data-ui-review');
    $('composer').hidden = on;
    $('ui-review-actions').hidden = !on;
    if (!on) {   // G1（四十.18.3）：退出回看＝预览面板与它的状态一起清掉
      var pv = $('ui-made-preview');
      if (pv) pv.remove();
      S.madePrev = null;
    }
    updateResumeBtn();   // 44U：按回看数据里的 resume 定「接着聊」能不能点、灰着时的原因
  }
  function openConvReview(sid, pane) {
    /* 四十.26.1：多了第二个参数格号——帮手/没勾成伙伴席位的对话走 seat 接口读（26.2 A3） */
    api('/api/conversations/' + encodeURIComponent(sid) + (pane ? '?pane=' + encodeURIComponent(pane) : '')).then(function (d) {
      S.conv.open = d;
      if (S.view !== 'chat' && S.view !== 'split') setView('chat');
      applyReviewUi();
      renderChat(true);   // 进回看＝人要看这一份，强制重画
    }).catch(function (e) { toast('这条对话读不出来：' + e.message); });
  }
  function exitConvReview(quiet) {
    if (!S.conv.open) return;
    S.conv.open = null;
    applyReviewUi();
    if (!quiet) renderChat(true);   // 回到这位伙伴的当前对话
  }
  function convBubbleHtml(m, seatPane) {
    if (m.role === 'user') return '<div class="bubble-row user"><div class="bubble user">' + esc(m.text) + uiAttsHtml(m) + '</div></div>';
    if (m.role === 'assistant') {
      var html = '<div class="bubble-row">';
      if (seatPane) html += messagePortrait(seatPane, m.text);
      html += '<div class="bubble agent md">' + mdHtml(m.text) + '</div></div>';
      return html;
    }
    return '';   // thinking、tool 不进气泡；工具动作折进「做了 N 件事」卡
  }
  function renderConvReview(force) {
    var stream = $('chat-stream'), d = S.conv.open;
    if (!stream || !d) return;
    var sig = d.session_id + ':' + (d.messages || []).length + ':' + (d.title || '');
    if (!force && stream.querySelector('.ui-review-head') && S.conv.sig === sig) return;   // 内容没变就不动（卡的开合不丢）
    S.conv.sig = sig;
    var seatPane = convPane(d.seat);
    var html = '<div class="ui-review-head"><span class="ui-review-title">' + esc(d.title || '') + '</span>' +
      '<span class="ui-review-tag">只读回看</span>' +
      '<button type="button" id="ui-review-back" title="退出回看，回到这位伙伴的当前对话">回到最新</button></div>';
    if (d.truncated) html += '<div class="ui-review-cut">这个对话很长，只显示最近一段。</div>';
    var run = [];
    var flush = function () {
      if (!run.length) return;
      html += '<details class="ui-did"><summary>做了 ' + run.length + ' 件事</summary>' +
        run.map(function (t) {
          var line = t.text ? ' ' + t.text : (t.tool_input ? ' ' + t.tool_input : '');
          return '<div class="ui-did-item"><b>' + esc(t.tool_name || '工具') + '</b>' + esc(line) + '</div>';
        }).join('') + '</details>';
      run = [];
    };
    (d.messages || []).forEach(function (m) {
      if (m.role === 'tool') {
        if (m.ask) { flush(); html += qaHtml(m); return; }   // 44U：问答卡不折进「做了 N 件事」，原位画成一问一答
        run.push(m); return;
      }
      flush();
      var b = convBubbleHtml(m, seatPane);
      if (b) html += b;
    });
    flush();
    var files = d.files || [];
    var made = files.map(function (f) {
      var w = { A: '新增', M: '改动', D: '删除' }[f.change] || f.change || '';
      if (f.change === 'D') {
        return '<div class="ui-made-item ui-made-gone" data-ui-file="' + esc(f.path) + '" title="这个文件后来被删了"><span class="ui-made-chg">' + esc(w) + '</span>' + esc(f.path) + '</div>';
      }
      var name = f.path.split('/').pop();
      var dir = f.path.slice(0, f.path.length - name.length - 1);
      return '<div class="ui-made-item ui-made-link" role="button" tabindex="0" data-ui-file="' + esc(f.path) + '"><span class="ui-made-chg">' + esc(w) + '</span><b>' + esc(name) + '</b>' + (dir ? '<span class="ui-made-dir">' + esc(dir) + '</span>' : '') + '</div>';
    }).join('');
    if (made && d.files_source === 'git') {
      made += '<p class="ui-note">按工作文件夹的存档记录找出来的：这是一段时间里这个文件夹里变过的文件，同一个文件夹里别的伙伴改的也会列进来。</p>';
    }
    html += '<div class="ui-made"><h3>做出来了什么</h3>' + (made || '<p class="ui-note">这次对话没有改过工作文件夹里的文件。</p>') + '</div>';
    stream.innerHTML = html;
    var back = $('ui-review-back');
    if (back) back.onclick = function () { exitConvReview(); };
    Array.prototype.forEach.call(stream.querySelectorAll('.ui-made-link'), function (el) {
      var open = function () { openMadePreview(el.getAttribute('data-ui-file')); };
      el.onclick = open;
      el.onkeydown = function (ev) { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); open(); } };
    });
    if (S.madePrev) openMadePreview(S.madePrev);   // G1 首验补：轮询重画后预览面板跟着重开（内容重新拉取）
    stream.scrollTop = stream.scrollHeight;
  }

  /* ---- G1（四十.18.3）：回看页「做出来了什么」的预览面板。只读：只发预览 GET，不往席位发任何键。 ---- */
  function openMadePreview(path) {
    var d = S.conv.open;
    var box = document.querySelector('#chat-stream .ui-made');
    if (!d || !box) return;
    var old = $('ui-made-preview');
    if (old) old.remove();
    var pv = document.createElement('div');
    pv.id = 'ui-made-preview';
    pv.className = 'ui-made-preview';
    pv.setAttribute('data-ui-open', '1');
    pv.setAttribute('data-ui-kind', '');
    pv.setAttribute('data-ui-file', path);
    pv.setAttribute('tabindex', '-1');
    pv.innerHTML = '<div class="ui-made-pv-head"><b class="ui-made-pv-name">' + esc(path.split('/').pop()) + '</b>' +
      '<span class="ui-made-pv-meta"></span>' +
      '<button type="button" id="ui-made-pv-close" aria-label="关掉预览">关掉</button></div>' +
      '<div class="ui-made-pv-body"><p class="ui-note">正在读取…</p></div>';
    pv.onkeydown = function (ev) { if (ev.key === 'Escape') closeMadePreview(); };
    box.appendChild(pv);
    S.madePrev = path;
    api('/api/conversations/' + encodeURIComponent(d.session_id) + '/preview?path=' + encodeURIComponent(path)).then(function (d2) {
      if ($('ui-made-preview') !== pv || S.madePrev !== path) return;   // 已换项／已收起／已退出回看
      renderMadePreview(pv, d2);
    }).catch(function (e) {
      if ($('ui-made-preview') !== pv) return;
      pv.querySelector('.ui-made-pv-body').innerHTML = '<p class="ui-note">读不出来：' + esc(e.message) + '</p>';
    });
  }
  function renderMadePreview(pv, d2) {
    pv.setAttribute('data-ui-kind', d2.kind);
    pv.setAttribute('data-ui-file', d2.path);
    var w = { A: '新增', M: '改动', D: '删除' }[d2.change] || d2.change || '';
    var meta = w + (d2.size == null ? '' : ' · ' + uiFmtSize(d2.size));
    pv.innerHTML = '<div class="ui-made-pv-head"><b class="ui-made-pv-name">' + esc(d2.name) + '</b>' +
      '<span class="ui-made-pv-meta">' + esc(meta) + '</span>' +
      '<button type="button" id="ui-made-pv-close" aria-label="关掉预览">关掉</button></div>' +
      '<div class="ui-made-pv-body"></div>';
    var body = pv.querySelector('.ui-made-pv-body');
    if (d2.kind === 'image') {
      var img = document.createElement('img');
      img.className = 'ui-made-img';
      img.alt = d2.name;
      img.onerror = function () { body.innerHTML = '<p class="ui-note">图片读不出来</p>'; };
      img.src = d2.url;
      body.appendChild(img);
    } else if (d2.kind === 'pdf') {
      var fr = document.createElement('iframe');
      fr.className = 'ui-made-pdf';
      fr.title = d2.name;
      fr.src = d2.url;
      body.appendChild(fr);
    } else if (d2.kind === 'text') {
      if (d2.truncated) body.innerHTML = '<p class="ui-note">文件比较大，只显示前面一部分</p>';
      var pre = document.createElement('pre');
      pre.className = 'ui-made-text';
      pre.textContent = d2.text;   // 文本内容一律 textContent，不拼进 HTML 字符串（四十.18.3）
      body.appendChild(pre);
    } else {
      body.innerHTML = '<p class="ui-note">' + esc(d2.reason || '这里看不了') + '</p>';
    }
    var close = $('ui-made-pv-close');
    if (close) close.onclick = closeMadePreview;
  }
  function closeMadePreview() {
    var pv = $('ui-made-preview');
    if (pv) pv.remove();
    S.madePrev = null;
  }

  /* ---- 热修 H2（四十.22）：刚答过提问的闸 ----
     答完提问后，「一问一答已出、待答提问没了」的对话数据先到页面，这一席的状态要等下一轮快照才离开
     blocked——中间这不到一秒里提醒卡会闪一下、顺手把输入区收起。现在：以当前席对话数据里最后一条
     提问卡「由没答变成已答」为准记一笔「刚答过」（页面作答、终端作答、跳过不答都算；换了席或换了
     会话重新认，头一眼就是已答的不算），从那一刻起到看见这一席状态离开 blocked 为止不出提醒卡，
     最多压 PERM_HOLD_MS（防答完又真卡住）。 ---- */
  var PERM_HOLD_MS = 5000;
  var permHold = { key: '', open: false, until: 0 };
  function permJustAnswered() {
    var msgs = (S.current && S.current.messages) || [];
    var last = null;
    for (var i = msgs.length - 1; i >= 0; i--) {
      var m = msgs[i];
      if (m && m.role === 'tool' && m.ask && m.ask.kind) { last = m.ask; break; }
    }
    var key = (S.paneId || '') + '|' + ((S.current && S.current.session_id) || '');
    if (permHold.key !== key) { permHold.key = key; permHold.open = false; permHold.until = 0; }
    var now = Date.now();
    if (!last) permHold.open = false;
    else if (!last.answers && !last.declined) permHold.open = true;   // 最后一条提问还没答：记着
    else if (permHold.open) { permHold.open = false; permHold.until = now + PERM_HOLD_MS; }   // 刚答
    return now < permHold.until;
  }

  /* ---- G1（四十.18.4）：第③类「等您处理」提醒卡（blocked、页面没有别的卡可出时才出）。
     卡上只有「打开终端去处理」一个按钮，不往席位发任何键；卡在时输入区收起，卡没了恢复。
     第 48c 班（README 四十.31.2 第 2 条）：点按钮＝只开终端窗口，不再切专业模式；右下角浮钮一并撤掉。 ---- */
  function renderPermCard() {
    var note = $('ui-ask-note'), composer = $('composer');
    if (!note || !composer) return;
    var p = currentPaneMeta();
    var hold = permJustAnswered();
    if (hold && p && p.agent_status !== 'blocked') { permHold.until = 0; hold = false; }   // 看见它接着干了：闸放开
    var show = uiSimple() && !S.conv.open && (S.view === 'chat' || S.view === 'split') &&
      !!p && p.agent_status === 'blocked' && !askInfo() && !hold;
    var card = $('ui-perm-card');
    if (!show) {
      if (card) card.remove();   // 与提问卡同口径：没卡时元素从页面里摘掉
      if (!$('ui-ask-card')) composer.hidden = !!S.conv.open;   // 恢复输入区（提问卡在时由它管）
      return;
    }
    composer.hidden = true;   // 卡在时输入区收起（同提问卡）
    if (!card || card.getAttribute('data-ui-pane') !== (S.paneId || '')) {
      if (card) card.remove();   // G1 首验补：换了 blocked 的伙伴＝格号变了，整卡重建（抬头换名字）
      card = document.createElement('div');
      card.id = 'ui-perm-card';
      composer.parentNode.insertBefore(card, note);   // 与提问卡同位：#ui-ask-note 前
      var name = p.label ? roleOf(p.label).display_name : '';
      card.innerHTML =
        '<div class="ui-perm-title">' + esc(name) + '停下了，在等您处理</div>' +
        '<div class="ui-perm-body">可能是它想运行命令或改动文件、要您点头，也可能是它问的话这里没认出来。到终端窗口里能看到它写了什么，按提示处理就好。</div>' +
        '<button type="button" id="ui-perm-go">打开终端去处理</button>' +
        '<div class="ui-perm-hint">在终端窗口里按提示处理；处理完这张卡会自己消失</div>';
      card.querySelector('#ui-perm-go').onclick = function () {
        openTermWindow();
        toast('在终端窗口里按提示处理；处理完这张卡会自己消失');
      };
    }
    card.hidden = false;
    card.setAttribute('data-ui-pane', S.paneId || '');
  }

  /* ---- 挂钩：左栏统一树两个模式都走 renderRail；回看优先于普通对话；换席位先退出回看 ---- */
  var _ui43RenderTree = renderTree, _ui43RenderChat = renderChat, _ui43SelectPane = selectPane;
  renderTree = function () { return _ui43RenderTree(); };
  renderChat = function (force) { if (S.conv.open) return renderConvReview(force); return _ui43RenderChat(force); };
  selectPane = function (pid, tabOverride) { exitConvReview(true); return _ui43SelectPane(pid, tabOverride); };
  $('ui-review-new').onclick = function () { exitConvReview(); };
  $('pane-list').addEventListener('click', railClick);
  $('pane-list').addEventListener('keydown', railKeydown);
  document.addEventListener('click', function (ev) {
    if (S.conv.popFor && !ev.target.closest('.ui-conv-pop') && !ev.target.closest('.ui-conv-menu')) {
      S.conv.popFor = null;
      renderRail();
    }
  });
  /* 线 N：窄屏（≤760px）「⋯」弹层开着时，横滚对话横条、或视口大小变了，就收起。
     只在窄屏生效——宽屏的既有行为（弹层不因滚动／缩放收起）一个字不动；
     scroll 不冒泡，用捕获阶段在 document 上接；放回滚动位置的那次程序性滚动用 S.conv.skipPopClose 跳过。
     四十.26.4：横滚的判断从 #ui-conv-list 换成各席位的 .ui-tree-convs（窄屏对话横条在那） */
  document.addEventListener('scroll', function (ev) {
    var l = ev.target;
    if (window.innerWidth <= 760 && S.conv.popFor && !S.conv.skipPopClose &&
        l && l.classList && l.classList.contains('ui-tree-convs')) {
      S.conv.popFor = null;
      renderRail();
    }
  }, true);
  window.addEventListener('resize', function () {
    if (window.innerWidth <= 760 && S.conv.popFor) {
      S.conv.popFor = null;
      renderRail();
    }
  });
  setInterval(function () { if (!document.hidden) loadConversations(); }, 5000);   // 四十.26.1：两个模式都轮询

  /* ==== v0.26.0 第 44 班（线 U）：提问选项卡、一问一答、接着聊（README 四十.15.6；全只在简洁模式出，专业模式一个控件不动） ==== */

  var RESUME_WORDS = { current: '这就是这位伙伴当前的对话', busy: '这位伙伴正在处理别的事，等一下再接着聊',
    no_seat: '这位伙伴现在不在线，没法接着聊' };   // bad_session／missing 到不了回看接口（README 15.3 的 23:2x 订正），不设词
  var askState = { id: null, kind: null, busy: false, detail: '', hint: '', fallback: false, picked: {}, free: '' };
  var resumeState = null;

  /* ---- 一问一答：带 ask 的工具卡（实时对话区与只读回看都出） ---- */
  function qaHtml(m) {
    var ask = m && m.ask;
    if (!ask || !ask.kind || !uiSimple()) return '';
    var qs = ask.questions || [], answers = ask.answers || null;
    var state = ask.declined ? 'declined' : (answers ? 'answered' : 'pending');
    var inner = '';
    qs.forEach(function (q) {
      var qt = (q && q.question) || '';
      inner += '<div class="bubble-row"><div class="bubble agent">问：' + esc(qt) + '</div></div>';
      if (state === 'pending') return;   // 还没答：只有问那张
      var ans = state === 'declined' ? '没答（跳过了这题）' : String((answers && answers[qt] != null) ? answers[qt] : '');
      inner += '<div class="bubble-row user"><div class="bubble user">您答：' + esc(ans) + '</div></div>';
    });
    if (state === 'pending') inner += '<div class="ui-qa-wait">（还在等您回答）</div>';
    return '<div class="ui-qa" data-ui-qa="' + state + '">' + inner + '</div>';
  }

  /* ---- 选项卡（实时对话区，气泡之后、输入区之前） ---- */
  function askInfo() {
    if (!uiSimple() || S.conv.open || !S.current || !S.paneId) return null;
    if (S.view !== 'chat' && S.view !== 'split') return null;
    var p = currentPaneMeta();
    var pq = S.current.pending_question;
    /* 卡片只在「格数据里有 pending_question 且 agent_status 是 blocked」时出；feishu 那种看 pending_asks。
       记录里有没答的提问、席位却不是在等回答（比如恢复了一条带着没答提问的旧会话）时不出卡。 */
    if (pq && pq.tool_use_id && p && p.agent_status === 'blocked') {
      return { kind: 'question', id: pq.tool_use_id, questions: pq.questions || [] };
    }
    var asks = S.current.pending_asks;
    if (asks && asks.length && asks[0] && asks[0].ask_id) {
      return { kind: 'feishu', id: asks[0].ask_id, asks: asks };
    }
    return null;
  }

  function askOptHtml(q, qi, multi, disabled) {
    var dis = disabled ? ' disabled' : '';
    return (q.options || []).map(function (o) {
      var on = multi && askState.picked[qi] && askState.picked[qi].indexOf(o.label) >= 0;
      return '<button type="button" class="ui-ask-opt" data-ui-qi="' + qi + '" data-ui-opt="' + esc(o.label) + '"' +
        (multi ? ' aria-pressed="' + (on ? 'true' : 'false') + '"' : '') + dis + '>' +
        '<span class="ui-ask-opt-label">' + esc(o.label) + '</span>' +
        (o.description ? '<span class="ui-ask-opt-desc">' + esc(o.description) + '</span>' : '') +
        '</button>';
    }).join('');
  }

  function askCardHtml(info) {
    var p = currentPaneMeta();
    var pname = p ? roleOf(p.label).display_name : '这位伙伴';
    var html = '<div class="ui-ask-head">' + esc(pname) + '在等您回答</div>';
    if (info.kind === 'question' && askState.fallback) {
      // 409「没认出画面／不是在等回答」：退回原样——一句话＋去右边终端，不出选项按钮
      return html + '<div class="ui-ask-fallback">这位伙伴在等您回答，这里没认出画面，请在右边终端里答</div>' +
        '<div class="ui-ask-actions"><button type="button" id="ui-ask-tui">打开终端窗口自己答</button></div>';
    }
    var qs = info.kind === 'question' ? info.questions : (info.asks || []).slice(0, 1).map(function (a) {
      // feishu 提问一格同时挂着几条时只画最新一条（asks[0]，data-ui-id 就是它的 ask_id），不出「提交答案」
      return { question: a.question, multiSelect: false, options: (a.options || []).map(function (l) { return { label: l }; }) };
    });
    var dis = askState.busy ? ' disabled' : '';
    html += qs.map(function (q, qi) {
      var multi = !!q.multiSelect;
      var block = '<div class="ui-ask-q-block"><div class="ui-ask-q">' + esc(q.question || '') + '</div>' +
        '<div class="ui-ask-opts">' + askOptHtml(q, qi, multi, askState.busy) + '</div>';
      if (multi && qs.length === 1) block += '<button type="button" id="ui-ask-submit" class="ui-ask-act"' + dis + '>提交答案</button>';
      return block + '</div>';
    }).join('');
    if (qs.length > 1) html += '<button type="button" id="ui-ask-submit" class="ui-ask-act"' + dis + '>提交答案</button>';
    if (info.kind === 'question' && qs.length === 1 && !qs[0].multiSelect) {
      html += '<div class="ui-ask-free-row"><input id="ui-ask-free" type="text" placeholder="自己写一句…" aria-label="自己写一句" value="' + esc(askState.free || '') + '"' + dis + '>' +
        '<button type="button" id="ui-ask-send" class="ui-ask-act"' + dis + '>发送</button></div>';
    }
    var st = askState.busy ? '正在作答…' : (askState.detail || askState.hint || '');
    html += '<div class="ui-ask-status"' + (st ? '' : ' hidden') + '>' + esc(st) + '</div>';
    if (info.kind === 'question' && !askState.busy && askState.detail) {
      html += '<div class="ui-ask-actions"><button type="button" id="ui-ask-tui">打开终端窗口自己答</button></div>';
    }
    return html;
  }

  function askResetState(id, kind) {
    askState.id = id; askState.kind = kind; askState.busy = false;
    askState.detail = ''; askState.hint = ''; askState.fallback = false;
    askState.picked = {}; askState.free = '';
  }

  function renderAskCard() {
    var note = $('ui-ask-note'), composer = $('composer');
    if (!note || !composer) return;
    var card = $('ui-ask-card');
    var info = askInfo();
    if (!info) {
      if (card) card.remove();   // 15.6：没有待答的提问时「没有」#ui-ask-card——没卡时元素从页面里摘掉
      note.hidden = true;
      composer.hidden = !!S.conv.open;   // 没卡时输入区照旧（回看那笔由 applyReviewUi 管，口径一致）
      return;
    }
    if (askState.id !== info.id || askState.kind !== info.kind) askResetState(info.id, info.kind);
    if (!card) {
      card = document.createElement('div');
      card.id = 'ui-ask-card';
      composer.parentNode.insertBefore(card, note);   // 原来的位置：#ui-ask-note 前面
    }
    card.hidden = false;
    card.setAttribute('data-ui-kind', info.kind);
    card.setAttribute('data-ui-id', info.id);
    /* 卡片别跟着格数据整张重画：要画的内容（不含已打的字——askState.free 临时清零再算签名，
       否则一打字下一轮就「变了」）跟上次一样就一个字不动，正在「自己写一句」的焦点与光标都留着。
       状态真变了（作答中、失败、退回原样、勾选变了、换了题）才重写；真重画时把已打的字画回去
       （重画的 html 用带 askState.free 的那份），焦点还给同一个 id 的元素。 */
    var savedFree = askState.free; askState.free = '';
    var sig = askCardHtml(info);
    askState.free = savedFree;
    if (card.getAttribute('data-ui44sig') !== sig) {
      var freeEl = card.querySelector('#ui-ask-free');
      var hadFocus = !!(freeEl && document.activeElement === freeEl);
      var pos = hadFocus ? [freeEl.selectionStart, freeEl.selectionEnd] : null;
      card.innerHTML = askCardHtml(info);   // 真重画：带已打的字
      card.setAttribute('data-ui44sig', sig);
      bindAskCard(info);
      var fresh = $('ui-ask-free');
      if (fresh && hadFocus) {
        try { fresh.focus(); if (pos != null && fresh.setSelectionRange) fresh.setSelectionRange(pos[0], pos[1]); } catch (e) { /* 老浏览器不管 */ }
      }
    }
    note.hidden = false;
    composer.hidden = true;   // 卡片在的时候输入区收起（15.6）
  }

  function bindAskCard(info) {
    var card = $('ui-ask-card');
    Array.prototype.forEach.call(card.querySelectorAll('.ui-ask-opt'), function (b) {
      b.onclick = function () {
        if (askState.busy) return;
        var label = b.getAttribute('data-ui-opt');
        var qi = parseInt(b.getAttribute('data-ui-qi') || '0', 10);
        if (info.kind === 'feishu') { answerFeishu(label); return; }
        if (info.questions.length === 1 && !info.questions[0].multiSelect) {
          answerNative([{ question: info.questions[0].question, labels: [label], text: '' }]);   // 单选点选项即作答
          return;
        }
        var picked = askState.picked[qi] || [];
        var i = picked.indexOf(label);
        if (i >= 0) picked.splice(i, 1); else picked.push(label);
        askState.picked[qi] = picked;
        renderAskCard();   // 原位重画：aria-pressed 跟着变
      };
    });
    var submit = $('ui-ask-submit');
    if (submit) submit.onclick = function () {
      if (askState.busy) return;
      var answers = [], missing = 0;
      info.questions.forEach(function (q, qi) {
        var labels = (q.options || []).filter(function (o) {
          return (askState.picked[qi] || []).indexOf(o.label) >= 0;
        }).map(function (o) { return o.label; });   // 按选项顺序（记录比对按这个顺序）
        if (!labels.length) missing++;
        answers.push({ question: q.question, labels: labels, text: '' });
      });
      if (missing) { askState.hint = '还有 ' + missing + ' 道题没选'; renderAskCard(); return; }
      answerNative(answers);
    };
    var free = $('ui-ask-free');
    if (free) {
      free.oninput = function () { askState.free = free.value; };   // 格数据刷新重画时把已打的字带回来
      var sendFree = function () {
        if (askState.busy) return;
        var t = (free.value || '').trim();
        if (!t) return;
        answerNative([{ question: info.questions[0].question, labels: [], text: t.slice(0, 500) }]);
      };
      var sb = $('ui-ask-send');
      if (sb) sb.onclick = sendFree;
      free.onkeydown = function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); sendFree(); } };
    }
    var tui = $('ui-ask-tui');
    if (tui) tui.onclick = function () { openTermWindow(); };   // 第 48c 班（四十.31.2 第 1 条）：开终端窗口，主页一切不动
  }

  /* 作答走新接口（后端替人按键闭环），不用现成 data-key 那套（那是不看画面直接发键的） */
  function askPost(path, body) {
    return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(function (r) {
        return r.text().then(function (t) {
          var d = null;
          try { d = JSON.parse(t); } catch (e) { /* 非 JSON 回包 */ }
          return { ok: r.ok, status: r.status, data: d };
        });
      });
  }

  function answerNative(answers) {
    if (!S.paneId || !askState.id) return;
    askState.busy = true; askState.detail = ''; askState.hint = ''; askState.fallback = false;
    renderAskCard();   // 整张卡进「正在作答…」，按钮与输入框全禁用
    askPost('/api/panes/' + encodeURIComponent(S.paneId) + '/ask-answer', { tool_use_id: askState.id, answers: answers })
      .then(function (res) {
        askState.busy = false;
        if (res.ok) {
          fetchPane();   // 成了：卡随下一条格数据消失，原处出一问一答；主动拉一次免等轮询
        } else if (res.status === 409 && res.data && res.data.detail &&
          (res.data.detail.indexOf('没认出') >= 0 || res.data.detail.indexOf('不是在等回答') >= 0)) {
          askState.fallback = true; askState.detail = res.data.detail;
        } else {
          askState.detail = (res.data && res.data.detail) || ('作答没成（HTTP ' + res.status + '）');
        }
        renderAskCard();
      })
      .catch(function (e) { askState.busy = false; askState.detail = '作答没成：' + e.message; renderAskCard(); });
  }

  function answerFeishu(opt) {
    if (!askState.id) return;
    askState.busy = true; askState.detail = ''; askState.hint = '';
    renderAskCard();
    askPost('/api/feishu/ask/' + encodeURIComponent(askState.id) + '/answer', { opt: opt })
      .then(function (res) {
        askState.busy = false;
        if (res.ok) fetchPane();
        else askState.detail = (res.data && res.data.detail) || ('没答上（HTTP ' + res.status + '）');
        renderAskCard();
      })
      .catch(function (e) { askState.busy = false; askState.detail = '没答上：' + e.message; renderAskCard(); });
  }

  /* ---- 接着聊（15.3／15.6） ---- */
  function mdyOf(d) {
    var m = ((d && d.mtime_text) || '').match(/^(\d{1,2})-(\d{1,2})/);
    if (m) return parseInt(m[1], 10) + '月' + parseInt(m[2], 10) + '日';
    try {
      var dt = new Date(((d && (d.started || d.mtime)) || 0) * 1000);
      if (!isNaN(dt.getTime()) && dt.getTime() > 0) return (dt.getMonth() + 1) + '月' + dt.getDate() + '日';
    } catch (e) { /* ignore */ }
    return '';
  }

  function saveResumeStorage() {
    try {
      if (resumeState && resumeState.on) sessionStorage.setItem('studio.resume44',
        JSON.stringify({ sid: resumeState.sid, paneId: resumeState.paneId, dateText: resumeState.dateText }));
      else sessionStorage.removeItem('studio.resume44');
    } catch (e) { /* 无痕模式等存不了就算了 */ }
  }

  function loadResumeStorage() {
    try {
      var raw = sessionStorage.getItem('studio.resume44');
      if (!raw) return null;
      var d = JSON.parse(raw);
      if (d && d.sid && d.paneId) return { on: true, sid: d.sid, paneId: d.paneId, dateText: d.dateText || '', prevSid: null, prevTitle: '' };
    } catch (e) { /* ignore */ }
    return null;
  }

  function updateResumeBtn() {
    var actions = $('ui-review-actions'), btn = $('ui-review-resume');
    if (!actions || !btn) return;
    var d = S.conv.open;
    var reason = actions.querySelector('.ui-review-resume-reason');
    if (!d || !uiSimple()) {
      btn.hidden = true;
      if (reason) reason.remove();
      return;
    }
    btn.hidden = false;
    var r = d.resume || { ok: true, reason: '' };
    btn.disabled = !r.ok;
    btn.textContent = '接着聊';
    var want = r.ok ? '' : (RESUME_WORDS[r.reason] || '现在接不上这条对话');
    if (want) {
      if (!reason) {
        reason = document.createElement('div');
        reason.className = 'ui-review-resume-reason';
        actions.appendChild(reason);
      }
      reason.textContent = want;
    } else if (reason) reason.remove();
  }

  /* 四十.26.1（回看）：这一位不是显示中的伙伴时「接着聊」不出，下面写一句人话；原函数不动，包在最外面 */
  var _uiTreeResumeBtn = updateResumeBtn;
  updateResumeBtn = function () {
    var d = S.conv.open;
    var pid = d && d.seat && d.seat.pane_id;
    if (pid && !uiPartnerSeats().some(function (p) { return p.pane_id === pid; })) {
      var actions = $('ui-review-actions'), btn = $('ui-review-resume');
      if (!actions || !btn) return;
      btn.hidden = true;
      var reason = actions.querySelector('.ui-review-resume-reason');
      if (!reason) {
        reason = document.createElement('div');
        reason.className = 'ui-review-resume-reason';
        actions.appendChild(reason);
      }
      reason.textContent = '这位不是你的伙伴，这里只能回看';
      return;
    }
    return _uiTreeResumeBtn();
  };

  function resumeFail(btn, msg) {
    /* 15.6：点「接着聊」没成——按钮回到「接着聊」且可点、原因行＝接口的 detail、留在回看、没有提示条 */
    if (btn) { btn.disabled = false; btn.textContent = '接着聊'; }
    var actions = $('ui-review-actions'), reason = actions && actions.querySelector('.ui-review-resume-reason');
    if (actions) {
      if (!reason) { reason = document.createElement('div'); reason.className = 'ui-review-resume-reason'; actions.appendChild(reason); }
      reason.textContent = msg;
    }
    toast(msg);
  }

  function resumeConversation(sid) {
    var d = S.conv.open;
    if (!d || d.session_id !== sid) return;
    var btn = $('ui-review-resume');
    var paneId = (d.seat && d.seat.pane_id) || '';
    /* 页面记着点「接着聊」之前这位伙伴的当前对话，「回到最新」要用；刷新后忘了就不出那个按钮 */
    var prev = (S.conv.items || []).find(function (x) {
      return x.state === 'current' && x.seat && x.seat.pane_id === paneId;
    });
    if (btn) { btn.disabled = true; btn.textContent = '正在恢复…'; }
    askPost('/api/conversations/' + encodeURIComponent(sid) + '/resume', {}).then(function (res) {
      if (res.ok && res.data && res.data.ok) {
        resumeState = { on: true, sid: sid, paneId: paneId, dateText: mdyOf(d),
          prevSid: prev ? prev.session_id : null, prevTitle: prev ? prev.title : '' };
        saveResumeStorage();
        exitConvReview(true);   // 退出回看
        loadConversations();    // 左栏刷新：这条已是当前对话
        selectPane(paneId);     // 左栏选到这位伙伴
        renderResumeBanner();
        renderRail();
        toast('接上了，接着聊吧');
      } else {
        resumeFail(btn, (res.data && res.data.detail) || ('没接上（HTTP ' + res.status + '）'));
      }
    }).catch(function () {   // 请求本身失败（fetch 抛错）：回到同一个样子，按钮别卡在「正在恢复…」
      resumeFail(btn, '没接上（网络错误，稍后再试）');
    });
  }

  function resumeBack() {
    if (!resumeState || !resumeState.prevSid) return;
    var sid = resumeState.prevSid;
    askPost('/api/conversations/' + encodeURIComponent(sid) + '/resume', {}).then(function (res) {
      if (res.ok && res.data && res.data.ok) {
        resumeState = null;
        saveResumeStorage();
        loadConversations();
        renderResumeBanner();   // 提示条收掉
        renderRail();
        renderChat(true);
        toast('回到最新的对话了');
      } else {
        toast((res.data && res.data.detail) || '没切回去（HTTP ' + res.status + '）');
      }
    }).catch(function () {   // 请求本身失败也一样，别把「回到最新」按钮卡死
      toast('没切回去（网络错误，稍后再试）');
    });
  }

  function renderResumeBanner() {
    var b = $('ui-resume-banner');
    if (!b) return;
    var on = uiSimple() && !S.conv.open && resumeState && resumeState.on && S.paneId &&
      S.paneId === resumeState.paneId;
    if (!on) { b.hidden = true; b.innerHTML = ''; return; }
    b.innerHTML = '<span class="ui-resume-txt">正在接着 ' + esc(resumeState.dateText || '') + ' 的那次对话</span>' +
      (resumeState.prevSid ? '<button type="button" id="ui-resume-back">回到最新</button>' : '');
    b.hidden = false;
    var back = $('ui-resume-back');
    if (back) back.onclick = resumeBack;
  }

  /* ---- 挂钩：对话区每轮重画后顺手更新选项卡与提示条；「接着聊」绑定 ---- */
  var _ui44RenderChat = renderChat;
  renderChat = function (force) { var r = _ui44RenderChat(force); renderAskCard(); renderResumeBanner(); return r; };
  $('ui-review-resume').onclick = function () { if (S.conv.open) resumeConversation(S.conv.open.session_id); };
  resumeState = loadResumeStorage();   // 刷新后提示条还在；「回到最新」按钮要本页记着上一条才出

  /* ---- G1 挂钩：对话区每轮重画后顺手出第③类提醒卡（第 48c 班起右下角不再有浮钮） ---- */
  var _g1RenderChat = renderChat;
  renderChat = function (force) { var r = _g1RenderChat(force); renderPermCard(); return r; };

  function boot() {
    booted = true;
    bindStatic();
    bindFeishuDrawer(); // v0.12 飞书面板（绑定在 bindStatic 之后）
    bindVaultSetup(); // v0.14 首次设置向导
    bindVaultPanel(); // v0.15.2 密钥库面板（代码表／扫描／待登记）
    ui42Bind(); // v0.25.0 第 42 班 初始化向导、伙伴页与头像（要先于 uiBind 登记：Esc 才能一层一层收）
    uiBind(); // v0.25.0 简洁模式与设置中心
    bindGitUI(); // v0.13 提交版本＋历史版本抽屉
    loadSkills();
    loadQuota();
    loadLlm();
    loadWorkorders();
    Promise.all([uiReady(), loadWorkbenches()]).then(function () {
      applyWorkbench(desktop());
      return api('/api/snapshot');
    }).then(function (snap) {
      setSnapshot(snap);
      var prefer = ['cap1', 'solo1', 'wiki', 'vnc', 'mechanics'];
      var pane = null;
      // v0.12 深链：地址栏 ?pane=<pane_id> 且该席位在 snapshot 里 → 优先选中它
      var deep = '';
      try { deep = new URLSearchParams(location.search).get('pane') || ''; } catch (e) { deep = ''; }
      if (deep) {
        pane = snap.panes.find(function (p) { return p.pane_id === deep; }) || null;
      }
      if (!pane) {
        prefer.some(function (l) {
          pane = snap.panes.find(function (p) { return p.label === l && p.role_type === 'captain'; }) ||
                 snap.panes.find(function (p) { return p.label === l; });
          return !!pane;
        });
        if (!pane && snap.panes.length) pane = snap.panes[0];
      }
      if (pane) selectPane(pane.pane_id);
      // v0.5.1：首屏默认纯对话（shell 席自动进 term）
      setView(preferredView());
      applyUi(); // v0.25.0：按界面配置定简洁／专业、按开关显隐功能
      S.uiBooted = true;
      document.body.removeAttribute('data-starting');
      if (S.uiFresh) openWizard(); else uiAfterLlm(); // v0.25.0 第 42 班：还没有界面配置（第一次打开）→ 进初始化向导；向导自己管「AI 没接入」的提醒
      connectWS();
      setInterval(pollFallback, 2500);
    }).catch(function (e) {
      if (document.body.hasAttribute('data-starting')) {
        $('tao-start').querySelector('span').textContent = '工作台加载失败';
        $('tao-start').querySelector('a').hidden = false;
        return;
      }
      $('chat-stream').innerHTML = '<div class="stream-hint" role="alert">工作空间未能加载。<button id="retry-workspace">重新连接</button></div>';
      $('retry-workspace').onclick = function () { location.reload(); };
      toast('启动失败: ' + e.message);
    });
  }

  /* ==== 第 45 班线 U：对话里传文件（原 README 四十.16.6；第 47 班甲后半 B2 改口径）====
     回形针、待发清单、拖拽、粘贴两个模式都出（J 22:4x 定稿：对话交互面板两个模式同一套，差别只在功能分区）；
     气泡里的附件条两种模式的对话栏都出。上传＝请求体直接放文件字节、文件名放查询参数（16.3）。 */
  S.attach = S.attach || {};   // 待发清单按格各记各的：pane_id → [片]
  var uiUpChain = Promise.resolve();   // 一次只传一个，按点选／拖入的顺序排队

  function uiAttsHtml(m) {   // 气泡里的附件条：人的话下面、同一个 .bubble.user 里
    var a = m && m.attachments;
    if (!a || !a.length) return '';
    return '<div class="ui-attach-list" data-ui-count="' + a.length + '">' +
      a.map(function (x) {
        return '<div class="ui-attach-item" data-ui-name="' + esc(x.name) + '" title="' + esc(x.path || '') + '">📎 ' + esc(x.name) + '</div>';
      }).join('') + '</div>';
  }

  function uiFmtSize(b) {   // 字节数写人话：12 KB、1.2 MB，不照抄字节数
    b = +b || 0;
    if (b < 1024) return b + ' B';
    if (b < 1048576) return (Math.round(b / 1024 * 10) / 10) + ' KB';
    return (Math.round(b / 1048576 * 10) / 10) + ' MB';
  }

  function uiUploadErrText(e) {   // 出错那句从 Error.message 里解析 detail（照 llmErrText 的写法）
    try {
      var d = JSON.parse(e && e.message || '{}').detail;
      if (d && typeof d === 'object') return d.hint || d.reason || JSON.stringify(d);
      if (d) return String(d);
    } catch (err) { /* 原样出 */ }
    return String(e && e.message || e);
  }

  function renderAttachRow() {
    var row = $('ui-attach-row');
    if (!row) return;
    var list = S.attach[S.paneId] || [];
    if (!list.length) {
      row.hidden = true;
      row.innerHTML = '';
      return;
    }
    row.hidden = false;
    row.innerHTML = list.map(function (c) {
      return '<div class="ui-attach-chip" data-ui-id="' + esc(c.id) + '" data-ui-state="' + c.state + '" data-ui-name="' + esc(c.name) + '">' +
        '<span class="ui-attach-clip">📎</span>' +
        '<span class="ui-attach-name">' + esc(c.name) + '</span>' +
        '<span class="ui-attach-size">' + esc(uiFmtSize(c.size)) + '</span>' +
        '<button type="button" class="ui-attach-x" aria-label="去掉 ' + esc(c.name) + '" title="去掉">×</button>' +
        ((c.state === 'error' && c.err) ? '<div class="ui-attach-err">' + esc(c.err) + '</div>' : '') +
        '</div>';
    }).join('');
    Array.prototype.forEach.call(row.querySelectorAll('.ui-attach-x'), function (b) {
      b.onclick = function () {
        var chip = b.closest('.ui-attach-chip');
        if (chip) uiAttachRemove(chip.getAttribute('data-ui-id'));
      };
    });
  }

  function uiAttachRemove(id) {   // 点 ×：调删除接口、片摘掉（接口回 404 也算摘掉了）
    var pid = S.paneId, list = S.attach[pid] || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === id) {
        list.splice(i, 1);
        break;
      }
    }
    renderAttachRow();
    api('/api/panes/' + encodeURIComponent(pid) + '/uploads/' + encodeURIComponent(id), { method: 'DELETE' })
      .catch(function () { /* 404 也摘掉，不再补回去 */ });
  }

  function uiAttachDropAll() {   // 切到专业模式：没发出的附件逐个删掉（调删除接口），清单清空
    Object.keys(S.attach).forEach(function (pid) {
      (S.attach[pid] || []).forEach(function (c) {
        if (!c.id) return;
        api('/api/panes/' + encodeURIComponent(pid) + '/uploads/' + encodeURIComponent(c.id), { method: 'DELETE' })
          .catch(function () { /* 删不动就算了 */ });
      });
    });
    S.attach = {};
    renderAttachRow();
  }

  function uiUploadOne(pid, it) {
    var list = S.attach[pid] || (S.attach[pid] = []);
    var entry = { id: '', name: it.name, size: it.file.size, kind: '', state: 'uploading', err: '' };
    list.push(entry);
    if (pid === S.paneId) renderAttachRow();
    return api('/api/panes/' + encodeURIComponent(pid) + '/uploads?name=' + encodeURIComponent(it.name),
      { method: 'POST', body: it.file })   // 请求体直接放文件字节，不用 FormData
      .then(function (r) {
        var up = (r && r.upload) || {};
        entry.id = up.id || '';
        if (up.name) entry.name = up.name;
        if (typeof up.size === 'number') entry.size = up.size;
        entry.kind = up.kind || '';
        entry.state = 'ready';
      })
      .catch(function (e) {
        entry.state = 'error';
        entry.err = uiUploadErrText(e);
      })
      .then(function () {
        if (pid === S.paneId) renderAttachRow();
      });
  }

  function uiUploadFiles(items) {   // 一个传完再传下一个；传完光标留在输入框
    var pid = S.paneId;
    if (!pid || !items || !items.length) return;
    items.forEach(function (it) {
      uiUpChain = uiUpChain.then(function () { return uiUploadOne(pid, it); });
    });
    uiUpChain.then(function () {
      if (pid === S.paneId) {
        var i = $('prompt-input');
        if (i) i.focus();
      }
    });
  }

  function uiDropEligible() {   // 输入区没收起时才收拖进来的文件（B2：两个模式都收）
    var co = $('composer');
    return !!(co && !co.hidden);
  }

  function uiBind45() {
    var ab = $('ui-attach-btn'), af = $('ui-attach-file'), inp = $('prompt-input');
    if (ab && af) {
      ab.onclick = function () { af.click(); };   // 点回形针选文件（可多选）
      af.onchange = function () {
        var files = Array.prototype.slice.call(af.files || []);
        af.value = '';
        uiUploadFiles(files.map(function (f) { return { file: f, name: f.name }; }));
      };
    }
    if (inp) {
      inp.addEventListener('paste', function (ev) {   // 剪贴板里有文件就收文件（这时有文字也不贴文字）
        var files = Array.prototype.slice.call((ev.clipboardData && ev.clipboardData.files) || []);
        if (!files.length) return;   // 没有文件照旧
        ev.preventDefault();
        var co = $('composer');
        if (!co || co.hidden) return;
        uiUploadFiles(files.map(function (f) {
          var name = f.name;
          if (!name || /^image\.(png|jpe?g)$/i.test(name)) {   // 没名字的图记成「截图 N.png」
            var list = S.attach[S.paneId] || [];
            var n = list.filter(function (c) { return /^截图 \d+\.png$/.test(c.name); }).length + 1;
            name = '截图 ' + n + '.png';
          }
          return { file: f, name: name };
        }));
      });
    }
    // 页面任何模式下都不许让浏览器把拖进来的文件打开：dragover、drop 都 preventDefault
    window.addEventListener('dragover', function (ev) {
      ev.preventDefault();
      var hasFiles = !!(ev.dataTransfer && Array.prototype.indexOf.call(ev.dataTransfer.types || [], 'Files') >= 0);
      var hint = $('ui-drop-hint');
      if (hint) hint.hidden = !(hasFiles && uiDropEligible());
    });
    window.addEventListener('dragleave', function (ev) {
      if (!ev.relatedTarget) {
        var hint = $('ui-drop-hint');
        if (hint) hint.hidden = true;
      }
    });
    window.addEventListener('drop', function (ev) {
      ev.preventDefault();
      var hint = $('ui-drop-hint');
      if (hint) hint.hidden = true;
      var dt = ev.dataTransfer;
      if (!dt) return;
      var dir = false;   // 拖着的是文件夹 → 不传
      Array.prototype.forEach.call(dt.items || [], function (it) {
        if (dir || it.kind !== 'file') return;
        var e = it.webkitGetAsEntry && it.webkitGetAsEntry();
        if (e && e.isDirectory) dir = true;
      });
      if (dir) {
        toast('文件夹先别往这里拖：把整个文件夹放进工作文件夹，再跟伙伴说文件夹名。');
        return;
      }
      var files = Array.prototype.slice.call(dt.files || []);
      if (!files.length) return;
      if (!uiDropEligible()) {
        toast('先回到对话、答完问题，再传文件。');   // B2：被拦只剩这一种原因（回看页／提问卡在），提示就一句
        return;
      }
      uiUploadFiles(files.map(function (f) { return { file: f, name: f.name }; }));
    });
  }
  uiBind45();

  /* ---- 钩子：发送带附件、换席位换清单（B2：切专业模式清清单那层撤掉——清单两个模式都在） ---- */
  var _ui45SendPrompt = sendPrompt, _ui45SendInput = sendInput, _ui45SelectPane = selectPane;
  sendPrompt = function (text, clearFirst, attachments) {   // 发送仍走 sendPrompt；没有附件时与现在一字不差
    var hand = S.attachSending;   // 打了字又带附件：附件号由 sendInput 经这里带过去（它照旧走原来的发送，那道「还没接入 AI」的闸才拦得到）
    S.attachSending = null;
    if ((!attachments || !attachments.length) && hand && hand.length) attachments = hand;
    return _ui45SendPrompt(text, clearFirst, attachments && attachments.length ? attachments : null);
  };
  sendInput = function () {
    if (!S.paneId) return _ui45SendInput();   // B2：模式条件去掉——专业模式同样走「还在传的不发、没传上去的不发、只有附件也照发」
    var list = S.attach[S.paneId] || [];
    var up = list.filter(function (c) { return c.state === 'uploading'; }).length;
    if (up) {   // 有还在传的：不发
      toast('文件还在传，等传完再发。');
      return;
    }
    var bad = list.filter(function (c) { return c.state === 'error'; }).length;
    if (bad) {   // 有没传上去的：不发
      toast('有 ' + bad + ' 个文件没传上去：点 × 去掉它，或者重新传一次，再发。');
      return;
    }
    var inp = $('prompt-input');
    var text = inp.value.replace(/\s+$/, '');
    var ids = list.map(function (c) { return c.id; });
    if (!text && !ids.length) return _ui45SendInput();
    if (text) {   // 打了字：照旧走原来的发送（简洁模式下「还没接入 AI」那道闸在里面）；附件号经 S.attachSending 带给 sendPrompt
      S.attachSending = ids;
      var sent = _ui45SendInput();
      S.attachSending = null;
      return sent;
    }
    if (S.uiAiNotReady && S.uiAiNotReady()) return;   // 只有附件没打字：同一道闸（清单留着）
    inp.value = '';
    autoGrow(inp);
    hideSlash();
    sendPrompt(text, $('clear-first').checked, ids);   // 人没打字、只有附件也照发
  };
  selectPane = function (pid, tabOverride) {   // 清单按格各记各的：换伙伴＝换成那位的清单
    var r = _ui45SelectPane(pid, tabOverride);
    renderAttachRow();
    return r;
  };
  /* 第 47 班甲后半（A6）：最外再包一层——简洁模式下要选帮手席时改选第一位伙伴（深链、boot 兜底、
     同屏与树里点帮手、跨席提醒条都走这里）；一位伙伴都没有才照旧选帮手席。启动那一回不提示。
     第 53a 班豁免（README 四十.35.1③ 口径改）：footman 一律从对话框上方 #ws-tabs 的 🛠️ footman
     进入网格，网格卡上的「单席放大」带 viaFootmanGrid＝true——这就是简洁模式的组员入口
     「点击进入查看/对话」，不兜底、直接切过去（第 51 班的组员条整件删）。 */
  var _ui47SelectPane = selectPane;
  selectPane = function (pid, tabOverride, viaFootmanGrid) {
    if (desktop() === 'simple' && pid && !viaFootmanGrid) {
      var hit = ((S.snapshot && S.snapshot.panes) || []).find(function (p) { return p.pane_id === pid; });
      if (hit && hit.role_type === 'footman') {
        var parts = uiPartnerSeats();
        if (parts.length) {
          if (S.uiBooted) toast('请切到编程台查看执行席');
          return _ui47SelectPane(parts[0].pane_id, tabOverride);
        }
      }
    }
    return _ui47SelectPane(pid, tabOverride);
  };

  /* ==== 第 48a 班（README 四十.29.1 第 3 条）：独立终端窗口 /terminal?pane=<格号> ====
     只发三类请求（读快照、读终端、按键输入）；不保存界面配置、不切席位、不标已读。
     取数与渲染直接走现行实现（fetchPane／renderPaneContent／renderTerm／renderTermBar／bindTermInput／KEYMAP），不另抄一份。 */
  function termWinFillBar(p) {
    $('term-win-name').textContent = p.label || '';
    $('term-win-status').textContent = SEAT_WORDS[p.agent_status] || p.agent_status || '—';
    document.title = '终端 · ' + (p.label || '');
  }
  function termWinFillSwitch(snap) {
    var sel = $('term-win-switch');
    if (!sel) return;
    sel.innerHTML = ((snap && snap.panes) || []).filter(function (p) { return p.role_type !== 'footman'; }).map(function (p) {
      return '<option value="' + esc(p.pane_id) + '"' + (p.pane_id === S.paneId ? ' selected' : '') + '>' +
        esc(p.label || p.pane_id) + '</option>';
    }).join('');
  }
  function termWinMissing() {
    var pre = $('term-screen');
    if (pre) pre.textContent = '没找到这位伙伴的终端，换一位伙伴试试';
    renderTermBar();
  }
  function termWinStatusFromSnap(snap) {
    var p = ((snap && snap.panes) || []).find(function (x) { return x.pane_id === S.paneId; });
    if (p) $('term-win-status').textContent = SEAT_WORDS[p.agent_status] || p.agent_status || '—';
  }
  /* 独立模式自己的推送连接（不占主页的 S.ws／S.wsOk，不调 setConn／showLogin）：
     连上发 watch；只处理 pane（本格）与 snapshot（只刷窄栏状态）两种消息，不走 setSnapshot；断线 2.5 秒重连，4401 不重连。 */
  var twWs = null, twWsOk = false;
  function termWinConnect() {
    var proto = location.protocol === 'https:' ? 'wss' : 'ws';
    var ws;
    try {
      ws = new WebSocket(proto + '://' + location.host + '/ws/live');
    } catch (e) { twWsOk = false; return; }
    twWs = ws;
    ws.onopen = function () {
      twWsOk = true;
      ws.send(JSON.stringify({ type: 'watch', pane_id: S.paneId }));
    };
    ws.onclose = function (ev) {
      twWsOk = false;
      if (ev && ev.code === 4401) {   // 会话失效：不再重连
        var pre = $('term-screen');
        if (pre) pre.textContent = '登录失效了，请回到主页重新登录';
        return;
      }
      setTimeout(termWinConnect, 2500);
    };
    ws.onerror = function () { twWsOk = false; };
    ws.onmessage = function (ev) {
      var msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'pane' && msg.pane_id === S.paneId) renderPaneContent(msg);
      else if (msg.type === 'snapshot') termWinStatusFromSnap(msg.snapshot);
    };
  }
  function bootTermWindow() {
    booted = true;
    document.body.setAttribute('data-term-win', '1');
    bindTermInput();
    bindVkeys();
    var bar = $('term-win-bar');
    if (bar) bar.hidden = false;
    var sw = $('term-win-switch');
    if (sw && !sw._twBound) {   // 换一位伙伴：选了就跳 /terminal?pane=<新格号>
      sw._twBound = true;
      sw.addEventListener('change', function () {
        if (sw.value) location.href = '/terminal?pane=' + encodeURIComponent(sw.value);
      });
    }
    S.view = 'term';
    $('stage').setAttribute('data-view', 'term');
    var deep = '';
    try { deep = new URLSearchParams(location.search).get('pane') || ''; } catch (e) { deep = ''; }
    api('/api/snapshot').then(function (snap) {
      S.snapshot = snap;
      var p = deep ? (snap.panes || []).find(function (x) { return x.pane_id === deep; }) : null;
      termWinFillSwitch(snap);   // 快照在，下拉照常列各格（这一格选没选上都列）
      if (p) {
        S.paneId = p.pane_id;
        S.termSelectAt = Date.now(); S.termErr = false; S.termAutoRetried = false;   // 第 48b 班：独立窗口同口径
        termWinFillBar(p);
        termWinFillSwitch(snap);   // S.paneId 定了，把当前格标为选中
        fetchPane(true);
        termWinConnect();   // 连 /ws/live 推送；没连上才靠下面的定时轮询
        setInterval(function () {   // 没连上推送才取（与主页 pollFallback 同一判法）；连上后不发任何定时请求
          if (twWsOk) return;
          api('/api/snapshot').then(function (s2) {
            S.snapshot = s2;
            termWinStatusFromSnap(s2);
          }).catch(function () { });
          fetchPane();
        }, 2500);
      } else {
        termWinMissing();   // 格号找不到或没带格号：终端区写一句，窄栏照常
      }
    }).catch(function () {
      termWinMissing();   // 快照拉不到：同上
    });
  }

  if (location.pathname === '/terminal') bootTermWindow();   // 第 48a 班：独立终端窗口，只走终端那一套（不发门禁请求）
  else initAuth(); // v0.6：先问门禁，登录通过再 boot
})();
