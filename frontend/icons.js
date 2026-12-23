/* frontend/icons.js — 由 W/uibase1_build_icons.py 生成；图标内容来自 design/icons（Lucide v1.91.0，ISC）。 */

/* UI-BASE-1 D：表情符号→线性图标渲染时替换（Lucide v1.91.0，ISC 许可，源自 design/icons/）。
 * 只换骨架区的图标：元素 id、文案、title、aria-label 一律不动；对话内容（气泡/终端/附件名）不碰；
 * 彩色席位灯（🟢🟡🔴⚪）按灯语保留不换。映射拿不准的（⏸ 等）不换，见本班回执。 */
(function () {
  var ICONS = {"wrench": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.106-3.105c.32-.322.863-.22.983.218a6 6 0 0 1-8.259 7.057l-7.91 7.91a1 1 0 0 1-2.999-3l7.91-7.91a6 6 0 0 1 7.057-8.259c.438.12.54.662.219.984z\" /></svg>", "crown": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M11.562 3.266a.5.5 0 0 1 .876 0L15.39 8.87a1 1 0 0 0 1.516.294L21.183 5.5a.5.5 0 0 1 .798.519l-2.834 10.246a1 1 0 0 1-.956.734H5.81a1 1 0 0 1-.957-.734L2.02 6.02a.5.5 0 0 1 .798-.519l4.276 3.664a1 1 0 0 0 1.516-.294z\" />   <path d=\"M5 21h14\" /></svg>", "history": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8\" />   <path d=\"M3 3v5h5\" />   <path d=\"M12 7v5l4 2\" /></svg>", "house": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8\" />   <path d=\"M3 10a2 2 0 0 1 .709-1.528l7-6a2 2 0 0 1 2.582 0l7 6A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z\" /></svg>", "monitor": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"20\" height=\"14\" x=\"2\" y=\"3\" rx=\"2\" />   <line x1=\"8\" x2=\"16\" y1=\"21\" y2=\"21\" />   <line x1=\"12\" x2=\"12\" y1=\"17\" y2=\"21\" /></svg>", "folder-open": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2\" /></svg>", "key-round": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z\" />   <circle cx=\"16.5\" cy=\"7.5\" r=\".5\" fill=\"currentColor\" /></svg>", "lock": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"18\" height=\"11\" x=\"3\" y=\"11\" rx=\"2\" ry=\"2\" />   <path d=\"M7 11V7a5 5 0 0 1 10 0v4\" /></svg>", "shield": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z\" /></svg>", "message-square": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z\" /></svg>", "settings": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915\" />   <circle cx=\"12\" cy=\"12\" r=\"3\" /></svg>", "gauge": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m12 14 4-4\" />   <path d=\"M3.34 19a10 10 0 1 1 17.32 0\" /></svg>", "zap": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M15.914 4a1.5 1.5 0 0 0-2.474-1.561l-9 9A1.5 1.5 0 0 0 5.5 14h4.002a.5.5 0 0 1 .471.666L8.086 20a1.5 1.5 0 0 0 2.475 1.56l9-9A1.5 1.5 0 0 0 18.5 10h-3.997a.5.5 0 0 1-.472-.667z\" /></svg>", "pencil": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z\" />   <path d=\"m15 5 4 4\" /></svg>", "paperclip": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m16 6-8.414 8.586a2 2 0 0 0 2.829 2.829l8.414-8.586a4 4 0 1 0-5.657-5.657l-8.379 8.551a6 6 0 1 0 8.485 8.485l8.379-8.551\" /></svg>", "octagon": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M2.586 16.726A2 2 0 0 1 2 15.312V8.688a2 2 0 0 1 .586-1.414l4.688-4.688A2 2 0 0 1 8.688 2h6.624a2 2 0 0 1 1.414.586l4.688 4.688A2 2 0 0 1 22 8.688v6.624a2 2 0 0 1-.586 1.414l-4.688 4.688a2 2 0 0 1-1.414.586H8.688a2 2 0 0 1-1.414-.586z\" /></svg>", "clipboard-list": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"8\" height=\"4\" x=\"8\" y=\"2\" rx=\"1\" ry=\"1\" />   <path d=\"M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2\" />   <path d=\"M12 11h4\" />   <path d=\"M12 16h4\" />   <path d=\"M8 11h.01\" />   <path d=\"M8 16h.01\" /></svg>", "puzzle": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M15.39 4.39a1 1 0 0 0 1.68-.474 2.5 2.5 0 1 1 3.014 3.015 1 1 0 0 0-.474 1.68l1.683 1.682a2.414 2.414 0 0 1 0 3.414L19.61 15.39a1 1 0 0 1-1.68-.474 2.5 2.5 0 1 0-3.014 3.015 1 1 0 0 1 .474 1.68l-1.683 1.682a2.414 2.414 0 0 1-3.414 0L8.61 19.61a1 1 0 0 0-1.68.474 2.5 2.5 0 1 1-3.014-3.015 1 1 0 0 0 .474-1.68l-1.683-1.682a2.414 2.414 0 0 1 0-3.414L4.39 8.61a1 1 0 0 1 1.68.474 2.5 2.5 0 1 0 3.014-3.015 1 1 0 0 1-.474-1.68l1.683-1.682a2.414 2.414 0 0 1 3.414 0z\" /></svg>", "users": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2\" />   <path d=\"M16 3.128a4 4 0 0 1 0 7.744\" />   <path d=\"M22 21v-2a4 4 0 0 0-3-3.87\" />   <circle cx=\"9\" cy=\"7\" r=\"4\" /></svg>", "upload": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 3v12\" />   <path d=\"m17 8-5-5-5 5\" />   <path d=\"M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4\" /></svg>", "sparkles": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M11.017 2.814a1 1 0 0 1 1.966 0l1.051 5.558a2 2 0 0 0 1.594 1.594l5.558 1.051a1 1 0 0 1 0 1.966l-5.558 1.051a2 2 0 0 0-1.594 1.594l-1.051 5.558a1 1 0 0 1-1.966 0l-1.051-5.558a2 2 0 0 0-1.594-1.594l-5.558-1.051a1 1 0 0 1 0-1.966l5.558-1.051a2 2 0 0 0 1.594-1.594z\" />   <path d=\"M20 2v4\" />   <path d=\"M22 4h-4\" />   <circle cx=\"4\" cy=\"20\" r=\"2\" /></svg>", "terminal": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 19h8\" />   <path d=\"m4 17 6-6-6-6\" /></svg>", "play": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z\" /></svg>", "check": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M20 6 9 17l-5-5\" /></svg>", "triangle-alert": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3\" />   <path d=\"M12 9v4\" />   <path d=\"M12 17h.01\" /></svg>", "rotate-ccw": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8\" />   <path d=\"M3 3v5h5\" /></svg>", "pin": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 17v5\" />   <path d=\"M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z\" /></svg>", "x": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M18 6 6 18\" />   <path d=\"m6 6 12 12\" /></svg>"};
  var MAP = {
    '\u{1F6E0}': 'wrench', '\u{1F6E0}️': 'wrench', '\u{1F527}': 'wrench',
    '\u{1F451}': 'crown',
    '\u{1F4DC}': 'history', '\u{1F558}': 'history',
    '\u{1F5A5}': 'monitor', '\u{1F5A5}️': 'monitor',
    '\u{1F4C2}': 'folder-open',
    '\u{1F511}': 'key-round', '\u{1F510}': 'key-round',
    '\u{1F512}': 'lock',
    '\u{1F6E1}': 'shield', '\u{1F6E1}️': 'shield',
    '\u{1F4AC}': 'message-square',
    '⚙': 'settings', '⚙️': 'settings',
    '\u{1F6A6}': 'gauge',
    '⚡': 'zap',
    '\u{1F4DD}': 'pencil',
    '\u{1F4CE}': 'paperclip',
    '⛔': 'octagon', '⛔️': 'octagon',
    '\u{1F4CB}': 'clipboard-list',
    '\u{1F9E9}': 'puzzle',
    '\u{1F465}': 'users',
    '\u{1F4E4}': 'upload',
    '✨': 'sparkles',
    '⌨': 'terminal', '⌨️': 'terminal',
    '▶': 'play', '▶️': 'play',
    '✅': 'check',
    '⚠': 'triangle-alert', '⚠️': 'triangle-alert',
    '↩': 'rotate-ccw', '↩️': 'rotate-ccw',
    '\u{1F4CC}': 'pin',
    '\u23F8': 'triangle-alert', '\u23F8️': 'triangle-alert',   /* UI-BASE-2：⏸＝席位变 blocked 的跨席提醒（等待确认），按 app 内「待确认＝⚠」同族对映 triangle-alert */
    '✕': 'x',
    '💠': 'folder-open',   /* UI-BASE-2 打回补做二：💠 工作文件夹（WSL2 直连）——彩色菱形与线性图标混排；语义按标题文字「工作文件夹」定，对映已有的 folder-open */
    '⏭': 'rotate-ccw',    /* UI-BASE-2 打回补做二：⏭ /clear（开新会话）——语义＝回到干净起点，对映已有的 rotate-ccw（同 ↩） */
    '\u{1F3E0}': 'house', '\u{1F3E0}\u{FE0F}': 'house'   /* UI-BASE-3：🏠 常驻服务（左栏分组名 span.name 等，文案来自名册/骨架渲染，源头换装覆盖不到，靠引擎换装）——Lucide house 入集（design/icons/house.svg，v1.91.0） */
  };
  /* UI-BASE-2 旧→新：旧版整域排除 #chat-stream/#feed-stream，把「新会话提示条」「历史回看条」「空态文案」这些骨架也漏掉了；
     改成只按对话内容类排除（气泡、群聊气泡、TUI 行、回看文本、附件名、历史会话行、思考卡、工单正文、代码块、终端画面）。 */
  /* UI-BASE-2 打回补做：提示条/历史条/网格空态这三类骨架改在 app.js 渲染点直接出图标（源头换装），
     引擎不再事后替换它们——不加进 SKIP 就会跟「应用每拍 innerHTML 写回表情」的旧来源打拉锯。 */
  var SKIP = 'svg,script,style,textarea,input,#term-screen,.fresh-banner,.history-banner,.fg-idle,.bubble,.feed-bubble,.fg-lines,.fg-msg-text,.ui-made-text,.ui-attach-item,.hist-row,.think-card,.wo-body,.md-pre,.md-code,[contenteditable="true"]';
  var KEYS = Object.keys(MAP).sort(function (a, b) { return b.length - a.length; });
  var rx = new RegExp(KEYS.map(function (k) { return k.replace(/[\u0000-\u001f]/g, ''); }).map(esc).join('|'), 'g');
  function esc(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  window.__uibIcons = { swapped: 0 };
  /* UI-BASE-2 打回补做二（主件·改时序）：骨架区的表情换装要赶在浏览器绘制之前。
     旧→新：旧版 MutationObserver 回调里只挂一个 150ms 防抖的整页扫——浏览器早把彩色表情画上屏了（队长验收二的拉锯机理），
     且整页扫每趟每个文本节点只换一个表情；新版在同一个回调里把「本次被改写、且不在 SKIP 里」的文本节点立刻换完
     （一次把该节点里所有可换的表情都换掉），150ms 防抖的整页扫只留作首次加载与兜底。 */
  function swapText(n) {
    if (!n || n.nodeType !== 3 || !n.nodeValue) return 0;
    var p = n.parentElement;
    if (!p || !p.closest) return 0;
    if (p.closest(SKIP)) return 0;
    var txt = n.nodeValue, frag = null, pos = 0, count = 0, m;
    rx.lastIndex = 0;
    while ((m = rx.exec(txt))) {
      var name = MAP[m[0]];
      if (!name || !ICONS[name]) continue;
      if (!frag) frag = document.createDocumentFragment();
      if (m.index > pos) frag.appendChild(document.createTextNode(txt.slice(pos, m.index)));
      var sp = document.createElement('span');
      sp.className = 't-icon';
      sp.innerHTML = ICONS[name];
      frag.appendChild(sp);
      pos = m.index + m[0].length;
      count++;
    }
    if (!count) return 0;
    frag.appendChild(document.createTextNode(txt.slice(pos)));
    p.replaceChild(frag, n);
    window.__uibIcons.swapped += count;
    return count;
  }
  /* 只处理被改写的节点；SKIP 子树在元素层就剪掉（高频终端输出时不必往下走） */
  function swapTree(root) {
    if (!root) return 0;
    if (root.nodeType === 3) return swapText(root);
    if (root.nodeType !== 1 && root.nodeType !== 11 && root.nodeType !== 9) return 0;
    if (root.nodeType === 1 && root.closest && root.closest(SKIP)) return 0;
    var kids = [].slice.call(root.childNodes), n = 0;
    for (var i = 0; i < kids.length; i++) {
      var c = kids[i];
      if (c.nodeType === 3) n += swapText(c);
      else if (c.nodeType === 1) n += swapTree(c);
    }
    return n;
  }
  function swap(root) { return swapTree(root); }
  var st = document.createElement('style');
  st.textContent = '.t-icon{display:inline-block;width:1em;height:1em;vertical-align:-0.15em;flex:none}.t-icon svg{width:100%;height:100%;display:block}';
  document.head.appendChild(st);
  swap(document.body);
  window.uiIcon = function (name) { return ICONS[name] || ''; };   /* UI-BASE-2：app.js 渲染点直接出图标的取图口子（提示条/历史条/网格空态源头换装） */
  var pend = false;
  var obs = new MutationObserver(function (records) {
    /* 同一个回调里立刻换装——MutationObserver 回调是微任务，跑在浏览器绘制之前：
       页面上不会先露出彩色表情再被换回去（队长验收二指出的拉锯机理）。 */
    for (var i = 0; i < records.length; i++) {
      var r = records[i];
      if (r.type === 'childList') {
        for (var j = 0; j < r.addedNodes.length; j++) swapTree(r.addedNodes[j]);
      } else if (r.type === 'characterData') {
        swapText(r.target);
      }
    }
    obs.takeRecords();   /* 丢掉引擎自己插入 .t-icon 产生的记录：引擎不触发自己，不许死循环 */
    if (pend) return;
    pend = true;
    setTimeout(function () { pend = false; swap(document.body); }, 150);   /* 兜底：首次加载与漏网时的整页扫 */
  });
  obs.observe(document.body, { childList: true, subtree: true, characterData: true });
})();

