/* screen.js — 「🖥 看屏幕」浮层（v0.17，README 二十九 3 小节）
 * 默认只读（viewOnly: true 且后端强制），「接管操作」走 REST 控制权；
 * 分辨率由服务端定死：resizeSession 全程 false，观看端不改桌面尺寸。
 */
const overlay = document.getElementById('screen-overlay');
const badge = document.getElementById('screen-badge');
const viewersEl = document.getElementById('screen-viewers');
const takeBtn = document.getElementById('screen-take-btn');
const releaseBtn = document.getElementById('screen-release-btn');
const fitBtn = document.getElementById('screen-fit-btn');
const fullBtn = document.getElementById('screen-full-btn');
const closeBtn = document.getElementById('screen-close-btn');
const stage = document.getElementById('screen-stage');
const mount = document.getElementById('screen-canvas');
const hint = document.getElementById('screen-hint');

let rfb = null;            // noVNC RFB 实例（测试经 window.__screenRfb 读）
let cid = null;            // 本路观看 id（浏览器生成）
let pollTimer = null;      // 状态轮询
let retryTimer = null;
let retryCount = 0;
let connected = false;
let closedByUser = false;
const MAX_RETRY = 5;

function wsUrl() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  return proto + '://' + location.host + '/ws/screen?cid=' + encodeURIComponent(cid);
}

function setBadge(text) { badge.textContent = text; }

function setReadOnlyUI(readOnly) {
  hint.hidden = !readOnly;
  takeBtn.hidden = !readOnly;     // 只读态可点「接管操作」，接管后改显示「释放」
  releaseBtn.hidden = readOnly;
}

async function postControl(action) {
  const r = await fetch('/api/screen/control', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cid, action }),
  });
  if (r.status === 200) return { ok: true };
  if (r.status === 409) return { ok: false, conflict: true };
  return { ok: false };
}

async function pollStatus() {
  if (!cid) return;
  try {
    const r = await fetch('/api/screen/status?cid=' + encodeURIComponent(cid),
                          { credentials: 'same-origin' });
    if (!r.ok) return;
    const s = await r.json();
    viewersEl.textContent = '👀 ' + s.viewers;
    if (s.controller_self === true) {
      setBadge('正在操作');
      setReadOnlyUI(false);
      takeBtn.disabled = false;
    } else if (s.held_by_other === true) {
      // K3：别人持有操作权 → 常态显示「他人操作中」，接管按钮禁用
      setBadge('他人操作中');
      setReadOnlyUI(true);          // 只读态：显示「接管操作」（禁用）
      takeBtn.disabled = true;
    } else {
      if (badge.textContent === '他人操作中') { setBadge('只读观看'); }
      takeBtn.disabled = false;
      if (badge.textContent !== '正在操作') setReadOnlyUI(true);
    }
  } catch (e) { /* 网络抖动忽略，下轮再刷 */ }
}

function startPolling() {
  stopPolling();
  pollStatus();
  pollTimer = setInterval(pollStatus, 2000);
}

function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

/* ---- noVNC 装载：@novnc/novnc@1.5.0 npm 包的 lib/ 是 CommonJS（require/exports，
 * 工单字面的动态 import() 对真包不成立，实测 ReferenceError: exports is not defined）。
 * 这里内置一个极小 CJS 装载器（fetch＋new Function＋递归 require；lib 内全是
 * 相对引用，无外部依赖），取 exports.default 即 RFB。 */
const CJS_CACHE = {};

function cjsResolve(base, spec) {
  if (spec.startsWith('./') || spec.startsWith('../')) {
    const dir = base.substring(0, base.lastIndexOf('/') + 1);
    return new URL(spec, location.origin + dir).pathname;
  }
  return null;
}

function requireFrom(base) {
  return function (spec) {
    const p = cjsResolve(base, spec);
    if (!p) throw new Error('[screen] require 只支持相对路径: ' + spec);
    return loadCjs(p);
  };
}

function loadCjs(path) {
  if (CJS_CACHE[path]) return CJS_CACHE[path].exports;
  const mod = { exports: {} };
  CJS_CACHE[path] = mod;
  const xhr = new XMLHttpRequest();
  xhr.open('GET', path, false);   // 同步取模块源码（localhost，装载期短阻塞可接受）
  xhr.send(null);
  if (xhr.status !== 200) throw new Error('[screen] 模块加载失败: ' + path);
  const fn = new Function('exports', 'require', 'module', xhr.responseText + '\n');
  fn(mod.exports, requireFrom(path), mod);
  return mod.exports;
}

function loadRfbClass() {
  const mod = loadCjs('/vendor/novnc/lib/rfb.js');
  return mod.default || mod;
}

function connect() {
  if (rfb) { try { rfb.disconnect(); } catch (e) {} rfb = null; }
  Promise.resolve().then(function () { return loadRfbClass(); }).then(function (RFB) {
    if (closedByUser) return;
    rfb = new RFB(mount, wsUrl(), {
      viewOnly: true,          // 第一道只读（后端还有强制）
      scaleViewport: true,     // 适应窗口缩放，不变形
      resizeSession: false,    // 分辨率由服务端定死，观看端不得改（硬约束）
      focusOnClick: false,
    });
    // 1.5.0 的 npm CJS 构造器不读 options 里的这三个（实测全被默认成 false）——
    // 必须构造后用 setter 显式设；resizeSession 全程钉 false。
    rfb.viewOnly = true;
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    window.__screenRfb = rfb;  // 验收测试读 viewOnly／scaleViewport 用

    rfb.addEventListener('connect', function () {
      connected = true;
      retryCount = 0;
      setBadge('只读观看');
      setReadOnlyUI(true);
      startPolling();
      // 布局稳定后让 noVNC 按挂载点实际尺寸重算缩放（scaleViewport 依赖它；
      // 首帧后布局竞态，连发两次：120ms＋600ms）
      setTimeout(function () { window.dispatchEvent(new Event('resize')); }, 120);
      setTimeout(function () { window.dispatchEvent(new Event('resize')); }, 600);
    });
    rfb.addEventListener('disconnect', function (ev) {
      connected = false;
      stopPolling();
      if (closedByUser) return;
      if (ev && ev.detail && ev.detail.clean) {
        setBadge('已断开');
        return;
      }
      // 意外断开：3 秒后重连，最多 5 次
      if (retryCount < MAX_RETRY) {
        retryCount += 1;
        setBadge('重连中…（' + retryCount + '/' + MAX_RETRY + '）');
        retryTimer = setTimeout(connect, 3000);
      } else {
        setBadge('桌面未启动或连接失败');
      }
    });
  }).catch(function (e) {
    console.error('[screen] noVNC 加载失败', e);
    setBadge('桌面未启动或连接失败');
  });
}

function openScreen() {
  closedByUser = false;
  retryCount = 0;
  cid = (crypto && crypto.randomUUID) ? crypto.randomUUID()
        : 'cid-' + Date.now() + '-' + Math.random().toString(16).slice(2);
  window.__screenCid = cid;   // 验收脚本读本路 cid 用（接口直连验 409）
  overlay.hidden = false;
  setBadge('连接中…');
  setReadOnlyUI(true);
  viewersEl.textContent = '👀 0';
  connect();
}

function closeScreen() {
  closedByUser = true;
  if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
  stopPolling();
  if (rfb) {
    try { rfb.disconnect(); } catch (e) {}
    rfb = null;
    window.__screenRfb = null;
  }
  overlay.hidden = true;
  // 后端在 WS 断开时自动 leave；若本路持有操作权也一并自动释放
  connected = false;
  window.__screenCid = null;
}

/* 第 51 班（README 四十.35.1②）：主界面点「看屏幕」改开独立新窗口（/screen 独立页，1280×760）；
   被浏览器弹窗拦截时用主界面既有 #toast 元素提示。独立 /screen 页里没有 #screen-btn，
   模块加载完自动连接（openScreen），「关闭」按钮顺手关掉整个窗口。
   第 53c 班：主页面（/）零遮罩残留——index.html 的 #screen-overlay 块删掉，本模块只在
   /screen 独立页挂遮罩/WS 接线（下面所有 load 时 addEventListener 都用 if (overlay) 门住），
   主界面的 #screen-btn／简洁模式「工具→看屏幕」／#term-window-btn 只做 window.open。 */
const screenBtn = document.getElementById('screen-btn');
if (screenBtn) {
  screenBtn.addEventListener('click', function () {
    let w = null;
    try { w = window.open('/screen', '_blank', 'width=1280,height=760'); } catch (e) { /* 弹窗被禁 */ }
    if (!w) screenToast('浏览器拦下了新窗口——请允许本站弹出窗口后再点「看屏幕」');
  });
} else {
  openScreen();
  closeBtn.addEventListener('click', function () {
    closeScreen();
    try { window.close(); } catch (e) { /* 老浏览器不管 */ }
  });
}

function screenToast(msg) {
  const t = document.getElementById('toast');   // app.js 的 toast 是 IIFE 内部函数够不到，直接写同一个元素
  if (t) {
    t.textContent = msg;
    t.hidden = false;
    setTimeout(function () { t.hidden = true; }, 4000);
  } else {
    try { alert(msg); } catch (e) { /* 无弹窗环境忽略 */ }
  }
}

/* ---- /screen 独立页专属接线：主页面没有这些元素，裸挂会在模块加载时 TypeError——
   第 53c 班起全部用 if (overlay) 门住，主页面只保留 #screen-btn 的 window.open 一条路 ---- */
if (overlay) {
  takeBtn.addEventListener('click', async function () {
    const res = await postControl('acquire');
    if (res.ok) {
      if (rfb) {
        rfb.viewOnly = false;
        try { rfb.focus(); } catch (e) {}
      }
      setBadge('正在操作');
      setReadOnlyUI(false);
    } else if (res.conflict) {
      setBadge('他人操作中');
      takeBtn.disabled = true;       // K3：他人持有时按钮禁用（下轮轮询仍会纠正）
    } else {
      setBadge('接管失败');
    }
  });

  releaseBtn.addEventListener('click', async function () {
    const res = await postControl('release');
    if (res.ok && rfb) {
      rfb.viewOnly = true;
      try { rfb.unfocus(); } catch (e) {}
    }
    setBadge('只读观看');
    setReadOnlyUI(true);
    takeBtn.disabled = false;
  });

  fitBtn.addEventListener('click', function () {
    if (!rfb) return;
    rfb.scaleViewport = !rfb.scaleViewport;
    fitBtn.textContent = rfb.scaleViewport ? '原始大小' : '适应窗口';
  });

  fullBtn.addEventListener('click', function () {
    if (stage.requestFullscreen) stage.requestFullscreen();
  });
}
