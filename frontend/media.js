/* tao-media-1224 影音中心前端（第1班）。独立模块：不依赖也不改动 app.js/styles.css。
   抽屉、常驻音乐条、视频浮窗都直接挂在 document.body 下——切席位（app.js 只重绘
   自己的骨架 DOM）不影响播放；进度存 localStorage 实现续播。
   后端 /api/media/* 由登录门禁统一拦；本文件不含任何密钥。 */
(function () {
  'use strict';
  if (window.__taoMediaLoaded) return;
  window.__taoMediaLoaded = true;

  var LS = {
    audioPos: function (id) { return 'taoMediaAudioPos:' + id; },
    videoPos: function (id) { return 'taoMediaVideoPos:' + id; },
    videoWin: 'taoMediaVideoWinPos',
  };
  var state = { tab: 'audio', ov: null, built: false, poll: null,
                cur: null /* {id,kind,list} */, posSave: 0 };

  function $(sel, root) { return (root || document).querySelector(sel); }
  function el(tag, attrs, text) {
    var n = document.createElement(tag);
    if (attrs) for (var k in attrs) if (attrs[k] != null) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }
  function fmtSize(n) {
    if (!n || n <= 0) return '—';
    var u = ['B', 'KB', 'MB', 'GB'], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(1) : n) + ' ' + u[i];
  }
  function fmtTime(s) {
    if (!isFinite(s) || s < 0) s = 0;
    var m = Math.floor(s / 60), r = Math.floor(s % 60);
    return m + ':' + (r < 10 ? '0' : '') + r;
  }
  function api(path, opts) {
    opts = opts || {};
    opts.credentials = 'same-origin';
    if (opts.json != null) {
      opts.method = opts.method || 'POST';
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    return fetch(path, opts).then(function (r) {
      if (!r.ok) return r.json().catch(function () { return {}; }).then(function (b) {
        throw new Error((b && b.detail) || ('HTTP ' + r.status));
      });
      return r.json();
    });
  }
  function toast(msg, err) {
    var t = $('#media-toast');
    if (!t) return;
    t.textContent = msg;
    t.style.background = err ? '#8a3a30' : '#2c5e39';
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { t.hidden = true; }, 2600);
  }

  /* ------------------------------------------------ 抽屉骨架（首次点开才建） */
  function build() {
    if (state.built) return;
    state.built = true;
    var drawer = el('aside', { id: 'media-drawer', class: 'drawer', hidden: '', 'aria-label': '影音中心' });
    var head = el('div', { class: 'drawer-head' });
    head.appendChild(el('h2', null, '🎬 影音'));
    var x = el('button', { id: 'media-close', title: '收起' }, '✕');
    x.addEventListener('click', close);
    head.appendChild(x);
    var tabs = el('div', { class: 'media-tabs', role: 'tablist' });
    [['audio', '音乐'], ['video', '视频'], ['dl', '下载'], ['cfg', '设置']].forEach(function (p) {
      var b = el('button', { type: 'button', role: 'tab', 'data-tab': p[0] }, p[1]);
      b.addEventListener('click', function () { switchTab(p[0]); });
      tabs.appendChild(b);
    });
    var pane = el('div', { class: 'media-pane', id: 'media-pane' });
    drawer.appendChild(head); drawer.appendChild(tabs); drawer.appendChild(pane);
    var t = el('div', { id: 'media-toast', hidden: '', role: 'status',
      style: 'position:fixed;bottom:56px;right:16px;z-index:95;color:#fff;padding:8px 12px;border-radius:8px;font:500 12px system-ui' });
    document.body.appendChild(drawer);
    document.body.appendChild(t);
    buildAudioBar();
    buildVideoWin();
  }

  function open() {
    build();
    $('#media-drawer').hidden = false;
    switchTab(state.tab);
    load();
  }
  function close() {
    var d = $('#media-drawer');
    if (d) d.hidden = true;
    stopPoll();
  }
  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll('#media-drawer [data-tab]').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-tab') === tab);
    });
    stopPoll();
    render();
    if (tab === 'dl') startPoll();
  }

  function load() {
    return api('/api/media/overview').then(function (ov) {
      state.ov = ov;
      syncMusic(ov.library.audio);
      render();
    }).catch(function (e) { toast('加载失败：' + e.message, true); });
  }

  /* ------------------------------------------------ 渲染 */
  function render() {
    var pane = $('#media-pane');
    if (!pane || $('#media-drawer').hidden) return;
    pane.textContent = '';
    if (state.tab === 'audio' || state.tab === 'video') renderLibrary(pane, state.tab);
    else if (state.tab === 'dl') renderDownloads(pane);
    else renderSettings(pane);
  }

  function entryRow(e, list) {
    var row = el('div', { class: 'media-row' });
    var play = el('button', { type: 'button', class: 'm-play', title: '播放' }, e.kind === 'audio' ? '▶' : '🎬');
    play.addEventListener('click', function () {
      if (e.kind === 'audio') playAudio(e, list); else openVideo(e, list);
    });
    var main = el('div', { class: 'm-main' });
    main.appendChild(el('div', { class: 'm-title' }, e.title || '（未命名）'));
    main.appendChild(el('div', { class: 'm-sub' },
      fmtSize(e.size) + ' · ' + (e.source === 'download' ? '下载入库' : '本地文件') + ' · ' + (e.added_at || '')));
    var del = el('button', { type: 'button', class: 'm-del', title: '从库里移除（不删文件）' }, '✕');
    del.addEventListener('click', function () {
      api('/api/media/library/' + encodeURIComponent(e.id), { method: 'DELETE' })
        .then(function (r) { state.ov.library = r.library; render(); toast('已从库移除'); })
        .catch(function (err) { toast(err.message, true); });
    });
    row.appendChild(play); row.appendChild(main); row.appendChild(del);
    return row;
  }

  function renderLibrary(pane, kind) {
    var lib = (state.ov && state.ov.library) || { audio: [], video: [] };
    var list = lib[kind] || [];
    if (!list.length) {
      pane.appendChild(el('div', { class: 'media-empty' },
        kind === 'audio' ? '库里还没有音乐。下载完成后会自动入库；也可以在下面把已有文件登记进来。'
                         : '库里还没有视频。下载完成后会自动入库；也可以把已有文件登记进来。'));
    }
    list.forEach(function (e) { pane.appendChild(entryRow(e, list)); });
    var tip = el('div', { class: 'media-settings', style: 'margin-top:14px' });
    tip.appendChild(el('div', { class: 'muted' }, '登记已有文件（须在媒体根目录白名单内）：'));
    var row = el('div', { id: 'media-dl-form' });
    var input = el('input', { placeholder: '/share/download/…/文件.mp3 或 .mp4', autocomplete: 'off' });
    var btn = el('button', { type: 'button' }, '登记');
    btn.addEventListener('click', function () {
      if (!input.value.trim()) return;
      api('/api/media/library/add-file', { json: { path: input.value.trim() } })
        .then(function (r) { state.ov.library = r.library; input.value = ''; render(); toast('已登记'); })
        .catch(function (err) { toast(err.message, true); });
    });
    row.appendChild(input); row.appendChild(btn); tip.appendChild(row);
    pane.appendChild(tip);
  }

  function chip(txt, cls) { return el('span', { class: 'media-chip' + (cls ? ' ' + cls : '') }, txt); }

  function renderDownloads(pane) {
    var d = (state.ov && state.ov.downloads) || { tasks: [], aria2: {} };
    var a = d.aria2 || {};
    if (a.state === 'not_configured') {
      var b1 = el('div', { class: 'media-banner' }, '还没有配置下载器（aria2）。到「设置」里填 aria2 的 RPC 地址后就能下磁力/直链；本地文件登记不受影响。');
      pane.appendChild(b1);
    } else if (a.state === 'unreachable') {
      pane.appendChild(el('div', { class: 'media-banner err' }, '下载器无连接：aria2 RPC 连不上，任务列表停在上次状态。检查 aria2 是否在跑、地址和密钥是否对。'));
    } else if (a.state === 'bad_response') {
      pane.appendChild(el('div', { class: 'media-banner err' }, '下载器应答异常：地址能通但回包不对（核对 RPC 路径与密钥）。'));
    }
    var form = el('div', { id: 'media-dl-form' });
    var input = el('input', { placeholder: '磁力优先：magnet:?xt=urn:btih:… 或 http(s) 直链', autocomplete: 'off' });
    var btn = el('button', { type: 'button' }, '添加下载');
    btn.addEventListener('click', function () {
      if (!input.value.trim()) return;
      btn.disabled = true;
      api('/api/media/downloads', { json: { uri: input.value.trim() } })
        .then(function (r) { state.ov.downloads = r; input.value = ''; render(); toast('任务已交给 aria2'); })
        .catch(function (err) { toast(err.message, true); })
        .finally(function () { btn.disabled = false; });
    });
    form.appendChild(input); form.appendChild(btn); pane.appendChild(form);
    /* tao-bili-1224 第2轮：B站音频选装入口——仅 config.enabled 才渲染；probe 只探元数据。 */
    api('/api/media/bili/config').then(function (c) {
      if (!c || !c.enabled) return;
      var bform = el('div', { id: 'media-bili-form' });
      var binput = el('input', { placeholder: 'B站公开视频：BV… 或 www.bilibili.com/video/BV…', autocomplete: 'off' });
      var pbtn = el('button', { type: 'button' }, '查信息');
      var bbtn = el('button', { type: 'button' }, 'B站音频');
      var blist = el('div', { id: 'media-bili-tasks' });
      function renderBili(tasks) {
        blist.textContent = '';
        if (!tasks || !tasks.length) { blist.appendChild(el('div', { class: 'media-empty' }, '暂无 B站任务。')); return; }
        var stMap = { queued: ['排队中', ''], downloading: ['取流中', 'on'], splitting: ['切分中', 'on'], done: ['完成', 'on'], error: ['失败', 'err'] };
        tasks.forEach(function (t) {
          var row = el('div', { class: 'media-row', style: 'flex-wrap:wrap' });
          var main = el('div', { class: 'm-main' });
          main.appendChild(el('div', { class: 'm-title', title: t.url }, (t.title || t.url)));
          main.appendChild(el('div', { class: 'm-sub' }, (t.chapters != null ? t.chapters + ' 章 · ' : '') +
            (t.tracks != null ? t.tracks + ' 轨 · 已入库' : (t.error ? t.error : ''))));
          row.appendChild(main);
          var sm = stMap[t.state] || [t.state, 'warn'];
          row.appendChild(chip(sm[0], sm[1]));
          blist.appendChild(row);
        });
      }
      pbtn.addEventListener('click', function () {
        if (!binput.value.trim()) return;
        pbtn.disabled = true;
        api('/api/media/bili/probe', { json: { url: binput.value.trim() } })
          .then(function (r) { toast('「' + r.title + '」' + (r.chapters || []).length + ' 章 · ' + (r.uploader || '')); })
          .catch(function (err) { toast(err.message, true); })
          .finally(function () { pbtn.disabled = false; });
      });
      bbtn.addEventListener('click', function () {
        if (!binput.value.trim()) return;
        bbtn.disabled = true;
        api('/api/media/bili', { json: { url: binput.value.trim() } })
          .then(function (r) { binput.value = ''; renderBili(r.tasks); toast('B站任务已排队，完成才入库'); render(); })
          .catch(function (err) { toast(err.message, true); })
          .finally(function () { bbtn.disabled = false; });
      });
      api('/api/media/bili/tasks').then(function (r) { renderBili(r.tasks); }).catch(function () {});
      if (!c.download_enabled) pane.appendChild(el('div', { class: 'media-banner' }, 'B站：元数据探查模式（真实下载未启用）。'));
      bform.appendChild(binput); bform.appendChild(pbtn); bform.appendChild(bbtn);
      pane.appendChild(bform); pane.appendChild(blist);
    }).catch(function () {});
    if (!d.tasks.length) pane.appendChild(el('div', { class: 'media-empty' }, '暂无下载任务。'));
    d.tasks.forEach(function (t) {
      var row = el('div', { class: 'media-row', style: 'flex-wrap:wrap' });
      var main = el('div', { class: 'm-main' });
      main.appendChild(el('div', { class: 'm-title', title: t.uri }, t.name || t.uri));
      var pct = t.size ? Math.min(100, Math.round(t.completed * 100 / t.size)) : 0;
      var bar = el('div', { class: 'media-progress', style: 'flex-basis:100%' });
      bar.appendChild(el('i', { style: 'width:' + pct + '%' }));
      main.appendChild(bar);
      var speed = t.speed ? ' · ' + fmtSize(t.speed) + '/s' : '';
      main.appendChild(el('div', { class: 'm-sub' },
        pct + '% · ' + fmtSize(t.completed) + (t.size ? ' / ' + fmtSize(t.size) : '') + speed +
        (t.error ? ' · ' + t.error : '') + (t.media_ids && t.media_ids.length ? ' · 已入库' : '')));
      row.appendChild(main);
      var stMap = { active: ['下载中', 'on'], waiting: ['排队中', ''], paused: ['已暂停', 'warn'], done: ['完成', 'on'], error: ['失败', 'err'] };
      var sm = stMap[t.status] || [t.status, 'warn'];
      row.appendChild(chip(sm[0], sm[1]));
      var acts = el('div', { class: 'media-actions' });
      function act(label, op, needActive) {
        var b = el('button', { type: 'button' }, label);
        b.addEventListener('click', function () {
          api('/api/media/downloads/' + encodeURIComponent(t.id) + '/' + op, { method: 'POST' })
            .then(function (r) { state.ov.downloads = r; render(); })
            .catch(function (err) { toast(err.message, true); });
        });
        acts.appendChild(b);
      }
      if (t.status === 'active' || t.status === 'waiting') act('暂停', 'pause');
      if (t.status === 'paused') act('继续', 'resume');
      act('移除', 'remove');
      row.appendChild(acts);
      pane.appendChild(row);
    });
  }

  function renderSettings(pane) {
    var box = el('div', { class: 'media-settings' });
    var cfg = state.ov || {};
    var a = (cfg.downloads && cfg.downloads.aria2) || {};
    box.appendChild(el('div', { class: 'muted' }, '下载器是外置的 aria2（RPC）。密钥只落本机 0600 配置，页面不回显。'));
    var l1 = el('label', { for: 'media-cfg-url' }, 'aria2 RPC 地址');
    var i1 = el('input', { id: 'media-cfg-url', placeholder: 'http://127.0.0.1:6800/jsonrpc', autocomplete: 'off' });
    i1.value = a.url || '';
    var l2 = el('label', { for: 'media-cfg-secret' }, 'RPC secret' + (a.has_secret ? '（已保存；改密才填）' : '（没有就留空）'));
    var i2 = el('input', { id: 'media-cfg-secret', type: 'password', autocomplete: 'new-password', placeholder: a.has_secret ? '●●●●●●' : '' });
    var l3 = el('label', { for: 'media-cfg-inbox' }, '下载落盘目录（inbox；留空用默认 data/media/inbox）');
    var i3 = el('input', { id: 'media-cfg-inbox', placeholder: '/share/download/tao-media', autocomplete: 'off' });
    i3.value = cfg.inbox || '';
    var l4 = el('label', { for: 'media-cfg-roots' }, '媒体根目录白名单（每行一个绝对路径；库与播放只认这些目录下的文件）');
    var i4 = el('input', { id: 'media-cfg-roots', rows: 3 });
    i4.value = (cfg.roots || []).join('\n');
    var save = el('button', { type: 'button', style: 'margin-top:12px' }, '保存设置');
    save.addEventListener('click', function () {
      api('/api/media/config', {
        method: 'PUT',
        json: { aria2_url: i1.value.trim(), aria2_secret: i2.value, inbox: i3.value.trim(), roots: i4.value.split('\n').map(function (s) { return s.trim(); }).filter(Boolean) }
      }).then(function () { toast('已保存'); return load(); })
        .catch(function (err) { toast(err.message, true); });
    });
    [l1, i1, l2, i2, l3, i3, l4, i4, save].forEach(function (n) { box.appendChild(n); });
    pane.appendChild(box);
  }

  /* ------------------------------------------------ 常驻音乐条 */
  var barEls = {};
  function buildAudioBar() {
    var bar = el('section', { id: 'media-bar', 'aria-label': '音乐播放器' });
    function button(name, path) {
      var b = el('button', {type:'button', class:'mb-btn'});
      setIcon(b, name, path);
      bar.appendChild(b);
      return b;
    }
    function setIcon(b, name, path) {
      b.title = name;
      b.setAttribute('aria-label', name);
      b.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="'+path+'"/></svg>';
    }
    var triangle = 'M6 4v16l14-8z';
    var prev = button('上一首', 'M5 5h2v14H5zM19 5L8 12l11 7z');
    var play = button('播放', triangle);
    var next = button('下一首', 'M17 5h2v14h-2zM5 5l11 7-11 7z');
    var title = el('span', {class:'mb-title','aria-live':'polite'}, '正在加载音乐…');
    var seek = el('input', {type:'range', min:0, max:1000, value:0, 'aria-label':'播放进度'});
    var time = el('span', {class:'mb-time'}, '0:00');
    var listBtn = el('button', {type:'button', class:'mb-list'}, '选歌');
    var audio = el('audio', {preload:'metadata'});
    play.classList.add('mb-play');
    bar.append(title, seek, time, listBtn, audio);
    document.body.appendChild(bar);
    barEls = {bar:bar, title:title, seek:seek, time:time, audio:audio, play:play, prev:prev, next:next};
    prev.disabled = next.disabled = play.disabled = seek.disabled = true;
    listBtn.onclick = function () { state.tab = 'audio'; open(); };
    play.onclick = function () {
      if (!state.cur) return;
      if (audio.error) audio.load();
      if (audio.paused) startAudio(); else audio.pause();
    };
    prev.onclick = function () { step(-1); };
    next.onclick = function () { step(1); };
    seek.oninput = function () {
      if (Number.isFinite(audio.duration)) audio.currentTime = audio.duration * seek.value / 1000;
    };
    function showTime() {
      seek.disabled = !(Number.isFinite(audio.duration) && audio.duration > 0);
      seek.value = seek.disabled ? 0 : Math.round(audio.currentTime * 1000 / audio.duration);
      time.textContent = fmtTime(audio.currentTime) + ' / ' + fmtTime(audio.duration);
      seek.setAttribute('aria-valuetext', time.textContent);
    }
    audio.addEventListener('loadedmetadata', showTime);
    audio.addEventListener('play', function () { setIcon(play,'暂停','M6 4h4v16H6zM14 4h4v16h-4z'); });
    audio.addEventListener('pause', function () { setIcon(play,'播放',triangle); savePos(); });
    audio.addEventListener('error', function () { if (state.cur) toast('无法播放，请重试或换一首', true); });
    audio.addEventListener('ended', function () { savePos(true); step(1); });
    audio.addEventListener('timeupdate', function () {
      showTime();
      var now = Date.now();
      if (now - state.posSave > 4000) { state.posSave = now; savePos(); }
    });
  }
  function syncMusic(list) {
    if (!list.length) {
      if (state.cur) {
        state.cur = null;
        barEls.audio.pause(); barEls.audio.removeAttribute('src'); barEls.audio.load();
      }
      barEls.title.textContent = '暂无音乐';
      barEls.prev.disabled = barEls.next.disabled = barEls.play.disabled = barEls.seek.disabled = true;
      return;
    }
    if (state.cur && list.some(function (e) { return e.id === state.cur.id; })) {
      state.cur.list = list;
      barEls.prev.disabled = barEls.next.disabled = list.length < 2;
    } else playAudio(list[0], list, false);
  }
  function startAudio() {
    var video = vidEls.video;
    if (video && !video.paused) video.pause();
    barEls.audio.play().catch(function (err) {
      if (err.name !== 'AbortError') toast('未能播放，请点播放键重试', true);
    });
  }
  function savePos(clear) {
    if (!state.cur) return;
    try {
      if (clear) localStorage.removeItem(LS.audioPos(state.cur.id));
      else if (barEls.audio.currentTime > 3) localStorage.setItem(LS.audioPos(state.cur.id), String(Math.floor(barEls.audio.currentTime)));
    } catch (e) { /* 存不下就下次从头放 */ }
  }
  function step(delta) {
    if (!state.cur || !state.cur.list || state.cur.list.length < 2) return;
    var list = state.cur.list, i = list.findIndex(function (e) { return e.id === state.cur.id; });
    if (i < 0) return;
    var n = list[(i + delta + list.length) % list.length];
    if (n.kind === 'audio') playAudio(n, list);
  }
  function playAudio(e, list, autoplay) {
    var audio = barEls.audio;
    if (state.cur && !audio.ended) savePos();
    audio.pause();
    state.cur = { id:e.id, kind:'audio', list:list };
    barEls.play.disabled = false;
    barEls.prev.disabled = barEls.next.disabled = list.length < 2;
    barEls.title.textContent = barEls.title.title = e.title || '未命名';
    barEls.seek.disabled = true; barEls.seek.value = 0; barEls.time.textContent = '0:00';
    audio.onloadedmetadata = function () {
      try {
        var pos = Number(localStorage.getItem(LS.audioPos(e.id)) || 0);
        if (pos > 3 && pos < audio.duration - 5) audio.currentTime = pos;
      } catch (_) {}
    };
    audio.src = '/api/media/file/' + encodeURIComponent(e.id);
    if (autoplay !== false) startAudio();
  }

  /* ------------------------------------------------ 视频浮窗 */
  var vidEls = {};
  function buildVideoWin() {
    var win = el('div', { id: 'media-video-win', hidden: '' });
    var head = el('div', { class: 'mv-head' });
    var title = el('span', { class: 'mv-title' }, '—');
    var fs = el('button', { type: 'button', title: '全屏' }, '全屏');
    var x = el('button', { type: 'button', title: '关闭（进度已记住）' }, '✕');
    head.appendChild(title); head.appendChild(fs); head.appendChild(x);
    var video = el('video', { controls: '', preload: 'metadata' });
    win.appendChild(head); win.appendChild(video);
    document.body.appendChild(win);
    vidEls = { win: win, title: title, video: video };
    var saved = null;
    try { saved = JSON.parse(localStorage.getItem(LS.videoWin) || 'null'); } catch (e) {}
    if (saved && saved.left != null) { win.style.left = saved.left; win.style.top = saved.top; }
    else { win.style.right = '24px'; win.style.bottom = '56px'; }

    fs.addEventListener('click', function () {
      if (document.fullscreenElement) document.exitFullscreen();
      else if (win.requestFullscreen) win.requestFullscreen().catch(function () {});
    });
    x.addEventListener('click', function () {
      vidEls.video.pause();
      try { localStorage.removeItem(LS.videoPos(state.videoCur && state.videoCur.id)); } catch (e) {}
      vidEls.video.removeAttribute('src'); vidEls.video.load();
      win.hidden = true;
    });
    video.addEventListener('timeupdate', function () {
      var now = Date.now();
      if (state.videoCur && now - state.videoSave > 4000) {
        state.videoSave = now;
        if (video.currentTime > 3) { try { localStorage.setItem(LS.videoPos(state.videoCur.id), String(Math.floor(video.currentTime))); } catch (e) {} }
      }
    });
    dragOn(head, win);
  }
  function dragOn(handle, win) {
    var sx = 0, sy = 0, ox = 0, oy = 0, on = false;
    function move(ev) {
      if (!on) return;
      var nx = ox + ev.clientX - sx, ny = oy + ev.clientY - sy;
      var w = win.offsetWidth, h = win.offsetHeight;
      nx = Math.max(8 - w + 80, Math.min(window.innerWidth - 88, nx));
      ny = Math.max(4, Math.min(window.innerHeight - 44, ny));
      win.style.left = nx + 'px'; win.style.top = ny + 'px';
      win.style.right = 'auto'; win.style.bottom = 'auto';
    }
    function up() {
      if (!on) return;
      on = false;
      try { localStorage.setItem(LS.videoWin, JSON.stringify({ left: win.style.left, top: win.style.top })); } catch (e) {}
    }
    handle.addEventListener('mousedown', function (ev) {
      on = true; sx = ev.clientX; sy = ev.clientY;
      ox = parseInt(win.style.left || '0', 10) || (window.innerWidth - win.offsetWidth - 24);
      oy = parseInt(win.style.top || '0', 10) || (window.innerHeight - win.offsetHeight - 56);
      ev.preventDefault();
    });
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    handle.addEventListener('touchstart', function (ev) {
      var t = ev.touches[0]; on = true; sx = t.clientX; sy = t.clientY;
      ox = parseInt(win.style.left || '0', 10) || (window.innerWidth - win.offsetWidth - 24);
      oy = parseInt(win.style.top || '0', 10) || (window.innerHeight - win.offsetHeight - 56);
    }, { passive: true });
    window.addEventListener('touchmove', function (ev) {
      if (on && ev.touches[0]) move(ev.touches[0]);
    }, { passive: true });
    window.addEventListener('touchend', up);
  }
  function openVideo(e, list) {
    build();
    barEls.audio.pause();
    state.videoSave = 0;
    state.videoCur = { id: e.id, kind: 'video', list: list };
    var video = vidEls.video;
    video.src = '/api/media/file/' + encodeURIComponent(e.id);
    vidEls.title.textContent = e.title || '（未命名）';
    vidEls.win.hidden = false;
    var pos = Number(localStorage.getItem(LS.videoPos(e.id)) || 0);
    var resume = pos > 3;
    video.addEventListener('loadedmetadata', function onMeta() {
      video.removeEventListener('loadedmetadata', onMeta);
      if (resume && pos < video.duration - 5) { video.currentTime = pos; toast('从上次位置续播'); }
    });
    video.play().catch(function () { /* 让用户按原生控件播放 */ });
  }

  /* ------------------------------------------------ 轮询（只在抽屉开着且在下载页） */
  function startPoll() {
    stopPoll();
    state.poll = setInterval(function () {
      var d = $('#media-drawer');
      if (!d || d.hidden || state.tab !== 'dl') { stopPoll(); return; }
      api('/api/media/refresh').then(function (r) {
        state.ov.downloads = r;
        var pane = $('#media-pane');
        if (pane && !d.hidden && state.tab === 'dl') { pane.textContent = ''; renderDownloads(pane); }
      }).catch(function () { /* 无连接：横幅已示意，不刷屏 */ });
    }, 3000);
  }
  function stopPoll() {
    if (state.poll) { clearInterval(state.poll); state.poll = null; }
  }

  /* ------------------------------------------------ 入口接线 */
  function wire() {
    var btn = document.getElementById('media-btn');
    if (!btn || location.pathname === '/terminal') return;
    function showPlayer() {
      if (document.body.hasAttribute('data-starting') || $('#login-pw')) return;
      ready.disconnect();
      build();
      api('/api/media/overview').then(function (ov) {
        if (!state.ov) { state.ov = ov; syncMusic(ov.library.audio); }
      }).catch(function () { if (!state.ov) barEls.title.textContent = '点选歌重试'; });
    }
    var ready = new MutationObserver(showPlayer);
    ready.observe(document.body, {attributes:true, attributeFilter:['data-starting']});
    showPlayer();
    btn.addEventListener('click', function () {
      var d = $('#media-drawer');
      if (d && !d.hidden) close(); else open();
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();
