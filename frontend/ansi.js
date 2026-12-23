/* tao v0.3 · ANSI(SGR) → HTML 渲染器（TrueColor/256色/反显/删除线/\r 覆写/OSC 清理） */
(function () {
  'use strict';

  var CSI = /\x1b\[([0-9;?]*)([A-Za-z])/g;
  var OSC = /\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?/g;

  var FG = ['', 'c-black', 'c-red', 'c-green', 'c-yellow', 'c-blue', 'c-magenta', 'c-cyan', 'c-white'];
  var FGB = ['c-gray', 'c-red-b', 'c-green-b', 'c-yellow-b', 'c-blue-b', 'c-magenta-b', 'c-cyan-b', 'c-white-b'];

  // 256 色调色板前 16 色对齐标准 ANSI；6x6x6 立方与灰阶程序化生成
  var PAL256 = (function () {
    var p = [
      '#000000', '#800000', '#008000', '#808000', '#000080', '#800080', '#008080', '#c0c0c0',
      '#808080', '#ff0000', '#00ff00', '#ffff00', '#0000ff', '#ff00ff', '#00ffff', '#ffffff',
    ];
    var lv = [0, 95, 135, 175, 215, 255];
    for (var r = 0; r < 6; r++) for (var g = 0; g < 6; g++) for (var b = 0; b < 6; b++) {
      p.push('rgb(' + lv[r] + ',' + lv[g] + ',' + lv[b] + ')');
    }
    for (var i = 0; i < 24; i++) {
      var v = 8 + i * 10;
      p.push('rgb(' + v + ',' + v + ',' + v + ')');
    }
    return p;
  })();

  function escHtml(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function freshState() {
    return {
      fg: null, bg: null, fgTrue: null, bgTrue: null,
      bold: false, dim: false, italic: false,
      underline: false, strike: false, inverse: false,
    };
  }

  function parse256(n) {
    if (n < 16) return PAL256[n];
    return PAL256[n] || null;
  }

  function toHtml(text) {
    // 先清理 OSC（窗口标题等）与 keypad 序列
    text = text.replace(OSC, '').replace(/\x1b[=>]/g, '');
    // 热修 H1（2026-12-09）：行尾的 \r（后面跟换行、或全文到此结束）是换行的一部分，
    // 不是「回到行首覆写」——去掉它，别让整行被清空；行中间的 \r 照旧留给下面的覆写逻辑。
    text = text.replace(/\r\n/g, '\n').replace(/\r$/, '');
    var out = '';
    var state = freshState();
    var open = 0;
    var lineStart = true; // 行首处理 \r 覆写：回到本行起点清掉已输出内容

    function cls() {
      var c = [];
      if (state.bold) c.push('a-bold');
      if (state.dim) c.push('a-dim');
      if (state.italic) c.push('a-italic');
      if (state.underline) c.push('a-underline');
      if (state.strike) c.push('a-strike');
      if (state.inverse) c.push('a-inverse');
      if (state.fg) c.push(state.fg);
      if (state.bg) c.push(state.bg);
      return c.join(' ');
    }
    function styleAttr() {
      var s = '';
      if (state.fgTrue) s += 'color:' + state.fgTrue + ';';
      if (state.bgTrue) s += 'background-color:' + state.bgTrue + ';';
      return s;
    }
    function closeAll() {
      while (open > 0) { out += '</span>'; open--; }
    }
    function openSpan() {
      var c = cls();
      var st = styleAttr();
      if (c || st) {
        out += '<span' + (c ? ' class="' + c + '"' : '') + (st ? ' style="' + st + '"' : '') + '>';
        open++;
      }
    }
    function applySgr(params) {
      var i = 0;
      while (i < params.length) {
        var p = params[i];
        if (p === 0) { closeAll(); state = freshState(); openSpan(); }
        else if (p === 1) state.bold = true;
        else if (p === 2) state.dim = true;
        else if (p === 3) state.italic = true;
        else if (p === 4) state.underline = true;
        else if (p === 7) state.inverse = true;
        else if (p === 9) state.strike = true;
        else if (p === 22) { state.bold = false; state.dim = false; }
        else if (p === 23) state.italic = false;
        else if (p === 24) state.underline = false;
        else if (p === 27) state.inverse = false;
        else if (p === 29) state.strike = false;
        else if (p === 38 || p === 48) {
          var isFg = p === 38;
          var v = null;
          if (params[i + 1] === 2) { // TrueColor 38;2;r;g;b
            v = 'rgb(' + (params[i + 2] | 0) + ',' + (params[i + 3] | 0) + ',' + (params[i + 4] | 0) + ')';
            i += 4;
          } else if (params[i + 1] === 5) { // 256 色
            v = parse256(params[i + 2] | 0);
            i += 2;
          }
          if (v) {
            if (isFg) { state.fgTrue = v; state.fg = null; }
            else { state.bgTrue = v; state.bg = null; }
          }
        } else if (p >= 30 && p <= 37) { state.fg = FG[p - 30]; state.fgTrue = null; }
        else if (p === 39) { state.fg = null; state.fgTrue = null; }
        else if (p >= 90 && p <= 97) { state.fg = FGB[p - 90]; state.fgTrue = null; }
        else if (p >= 40 && p <= 47) { state.bg = 'bg-' + FG[p - 40]; state.bgTrue = null; }
        else if (p === 49) { state.bg = null; state.bgTrue = null; }
        else if (p >= 100 && p <= 107) { state.bg = 'bg-' + FGB[p - 100]; state.bgTrue = null; }
        i++;
      }
    }

    var last = 0;
    var m;
    CSI.lastIndex = 0;
    while ((m = CSI.exec(text)) !== null) {
      var chunk = text.slice(last, m.index);
      if (chunk.indexOf('\r') !== -1) {
        // \r 覆写：截断当前行已输出部分（同屏回写 TUI 场景）
        var parts = chunk.split('\r');
        for (var pi = 0; pi < parts.length; pi++) {
          if (pi > 0) {
            // 回到行首：删除自上一个换行以来的输出（连同其开闭标签一并丢弃）
            var idx = out.lastIndexOf('\n');
            out = idx >= 0 ? out.slice(0, idx + 1) : '';
            open = 0;
            openSpan(); // 以当前 SGR 状态重新开 span
          }
          out += escHtml(parts[pi]);
        }
      } else {
        out += escHtml(chunk);
      }
      last = CSI.lastIndex;
      if (m[2] !== 'm') continue; // 非颜色序列：光标移动等视觉无操作
      var params = m[1].split(';').map(function (x) {
        var n = parseInt(x, 10);
        return isNaN(n) ? -1 : n;
      });
      closeAll();
      applySgr(params);
      openSpan();
    }
    var tail = text.slice(last);
    if (tail.indexOf('\r') !== -1) {
      var tparts = tail.split('\r');
      for (var ti = 0; ti < tparts.length; ti++) {
        if (ti > 0) {
          var idx2 = out.lastIndexOf('\n');
          out = idx2 >= 0 ? out.slice(0, idx2 + 1) : '';
          open = 0;
          openSpan();
        }
        out += escHtml(tparts[ti]);
      }
    } else {
      out += escHtml(tail);
    }
    closeAll();
    return out;
  }

  function strip(text) {
    return text
      .replace(/\x1b\[[0-9;?]*[A-Za-z]/g, '')
      .replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)?/g, '')
      .replace(/\x1b[=>]/g, '');
  }

  window.TAO_ANSI = { toHtml: toHtml, strip: strip, escHtml: escHtml };
})();
