/* Tao multi v1. Shared by the local installer and the browser; packages contain only data. */
(function (root) {
  'use strict';
  const maxBytes = 32 * 1024 * 1024;
  const emotions = ['normal','smile','thinking','worried','determined','surprised','sad','serious'];
  const roles = ['cap1','solo1','footman','Resident','vnc','wiki','mechanics'];
  const colors = ['bg','panel','panel-2','text','border','accent','accent-2','muted','ok','danger','user-bubble','agent-bubble','selection','line','on-accent'];
  function check(ok, at) { if (!ok) throw new Error('多元包格式不正确：' + at); }
  function word(s,n) { return typeof s === 'string' && s.trim() && s.length <= n; }
  function range(v,a,b) { return Number.isInteger(v) && v >= a && v <= b; }
  function parse(text) {
    check(typeof text === 'string' && text.length <= maxBytes,'文件超过 32 MiB');
    const m = JSON.parse(text);
    check(m && m.format === 'tao.multi' && m.schema === 1, '需要 tao.multi v1');
    check(/^[a-z][a-z0-9-]{1,47}$/.test(m.id) && word(m.name,48) && /^\d+\.\d+\.\d+$/.test(m.version),'名称或版本');
    const l=m.layout, d=m.dialogue;
    check(l && ['left','right','hidden'].includes(l.profile) && ['left','right','hidden'].includes(l.workspace), '面板位置');
    check(range(l.rail,64,112) && range(l.profileWidth,168,280) && range(l.workspaceWidth,168,280) && range(l.radius,0,24) && ['dark','light'].includes(l.scheme) && ['sans','mono'].includes(l.font),'布局尺寸');
    for (const key of colors) check(m.colors && /^#[\da-f]{6}$/i.test(m.colors[key]),key);
    check(d && ['columns','bubbles','plain'].includes(d.style) && range(d.avatarSize,24,96) && range(d.gap,4,32) && range(d.fontSize,14,20) && word(d.placeholder,120) && word(d.userLabel,24),'对话布局');
    check(Array.isArray(d.rules) && d.rules.length <= 16 && d.rules.every(r=>emotions.includes(r.emotion) && Array.isArray(r.words) && r.words.length<=24 && r.words.every(x=>word(x,24))),'表情规则');
    check(m.states && ['idle','working','thinking','blocked','done','error','unknown'].every(k=>emotions.includes(m.states[k])), '状态表情');
    check(m.characters && range(Object.keys(m.characters).length,1,24),'人物数量');
    for(const [id,c] of Object.entries(m.characters)) {
      check(/^[a-z][a-z0-9-]{0,31}$/.test(id) && word(c.name,40) && word(c.greeting,160) && word(c.voice,80) && /^#[0-9a-f]{6}$/i.test(c.color),'人物 '+id);
      for(const e of emotions) {
        const img=c.faces && c.faces[e];
        check(typeof img==='string' && img.length<=2800000 && img.startsWith('iVBORw0KGgo') && img.length%4===0 && !/[^A-Za-z0-9+/=]/.test(img),id+'/'+e);
        const h=atob(img.slice(0,32)), v=new DataView(Uint8Array.from(h,x=>x.charCodeAt(0)).buffer);
        check(h.slice(12,16)==='IHDR' && range(v.getUint32(16),1,2048) && range(v.getUint32(20),1,2048) && img.length>60,id+'/'+e+' PNG');
      }
    }
    for(const k of roles) check(m.bindings && typeof m.bindings[k]==='string' && Object.hasOwn(m.characters,m.bindings[k]), '席位 '+k);
    return m;
  }
  function materialize(m, base, image) {
    const theme={};
    colors.forEach(k=>theme['--'+k]=m.colors[k]);
    theme['--radius']=m.layout.radius+'px';
    theme['--font']=m.layout.font==='mono'?'ui-monospace,Consolas,monospace':"system-ui,'PingFang SC','Microsoft YaHei',sans-serif";
    const suite={id:m.id,name:m.name,version:m.version,layout:m.layout,dialogue:m.dialogue,states:m.states,characters:{}};
    for(const [id,c] of Object.entries(m.characters)) {
      const faces={}; for(const e of emotions) faces[e]=image(id,e,c.faces[e]);
      suite.characters[id]={name:c.name,color:c.color,greeting:c.greeting,voice:c.voice,faces};
    }
    const bound={};
    for(const k of roles) {
      const id=m.bindings[k], c=suite.characters[id], avatars={};
      for(const st of ['idle','working','thinking','blocked','done','error','unknown']) avatars[st]=c.faces[m.states[st]];
      bound[k]={display_name:c.name,title:base.roles[k].title,character:id,avatars};
    }
    return {id:'tao-multi',name:'多元台',description:'人物、对话与工作区，按套包切换。',greeting:'多元台',theme,roles:bound,suite,status_text:base.status_text,quick:base.quick};
  }
  function emotion(suite,text) {
    const hit=suite.dialogue.rules.find(r=>r.words.some(w=>String(text||'').includes(w)));
    return hit ? hit.emotion : 'normal';
  }
  const api={parse,materialize,emotion,emotions,colors,maxBytes};
  if(typeof module==='object' && module.exports) module.exports=api; else root.TaoSuite=api;
})(globalThis);
