// node scripts/multi-pack.cjs extract ../ntd-web dist/starship.taopack
// node scripts/multi-pack.cjs install dist/starship.taopack
const fs=require('node:fs'), path=require('node:path'), crypto=require('node:crypto');
const codec=require('../packs/multi-format.js');
const dir=path.join(__dirname,'../packs/tao-multi');
const [command,source,destination]=process.argv.slice(2);
const read=p=>fs.readFileSync(p,'utf8');
if(command==='extract') {
  const agentText=read(path.join(source,'src/assets/agents.ts')).split('export const AGENT_INFO:')[1];
  const chat=read(path.join(source,'src/pages/Chat.tsx'));
  const rules=Array.from(chat.slice(chat.indexOf('const analyzeEmotion'),chat.indexOf('const getAgentAvatar')).matchAll(/if \(([^\n]+)\) \{\s*return '([a-z]+)';/g), x=>({emotion:x[2],words:[...new Set(Array.from(x[1].matchAll(/includes\('([^']+)'\)/g),v=>v[1]))]}));
  if(rules.length!==7) throw Error('ntd-web 表情格式变化');
  // Give explicit errors/warnings priority over punctuation, which can occur in a failure too.
  const priority=['sad','serious','worried','thinking','determined','smile','surprised'];
  rules.sort((a,b)=>priority.indexOf(a.emotion)-priority.indexOf(b.emotion));
  rules.find(r=>r.emotion==='smile').words=rules.find(r=>r.emotion==='smile').words.filter(x=>x!=='！');
  const m={format:'tao.multi',schema:1,id:'starship',name:'星舰小队',version:'1.0.0',source:'ntd-web · Layout / Chat / assets/agents.ts',
    layout:{rail:80,profile:'left',profileWidth:232,workspace:'right',workspaceWidth:224,scheme:'dark',font:'mono',radius:4},
    colors:{bg:'#090a0d',panel:'#12151b','panel-2':'#1b2029',border:'#52262b',accent:'#ff8585','accent-2':'#c1ccdc','user-bubble':'#342025','agent-bubble':'#191f2a',text:'#f4f5f7',muted:'#b5bfce',ok:'#83d9a4',danger:'#ff9a9a',selection:'#392127',line:'#8a6b70','on-accent':'#170f10'},
    dialogue:{style:'columns',avatarSize:80,gap:16,fontSize:15,userLabel:'我',placeholder:'给{角色}发消息…',rules},
    bindings:{cap1:'audrey',solo1:'relena',wiki:'nina',vnc:'lacus',footman:'stark',Resident:'audrey',mechanics:'stark'},
    states:{idle:'normal',working:'determined',thinking:'thinking',blocked:'worried',done:'smile',error:'sad',unknown:'normal'},characters:{}};
  const lines={audrey:['奥黛丽','这次要安排哪件事？','先说结论，再列待办和需要确认的事项。'],nina:['妮娜','想查一份资料，还是一起分析问题？','区分证据与推断，注明依据和不确定性。'],relena:['莉莉娜','想从哪份材料开始？','先比较选项，再给建议与取舍。'],lacus:['拉克丝','想在桌面上完成什么操作？','用简短、清晰的步骤说明操作和看到的结果。'],stark:['斯塔克','今天先解决哪个问题？','直奔问题，给出可操作的解决步骤。']};
  for(const [id,[name,greeting,voice]] of Object.entries(lines)) {
    const raw=agentText.split('\n  '+id+': {')[1].split('\n  }')[0];
    const color=raw.match(/color: '(#[0-9a-f]{6})'/i)[1];
    const faces={};for(const e of codec.emotions) faces[e]=fs.readFileSync(path.join(source,'public/avatars',id,e+'.png')).toString('base64');
    m.characters[id]={name,color,greeting,voice,faces};
  }
  const text=JSON.stringify(m);codec.parse(text);if(Buffer.byteLength(text)>codec.maxBytes) throw Error('文件过大');
  fs.writeFileSync(destination,text,{flag:'wx'});console.log(destination,Buffer.byteLength(text),'bytes');
} else if(command==='install') {
  if(fs.statSync(source).size>codec.maxBytes) throw Error('文件过大');
  const text=read(source), m=codec.parse(text);
  const key=crypto.createHash('sha256').update(text).digest('hex').slice(0,16);
  const base=JSON.parse(read(path.join(__dirname,'../packs/tao-chat/pack.json')));
  const out=path.join(dir,'suites',key);fs.mkdirSync(out,{recursive:true});
  const pack=codec.materialize(m,base,(id,e,data)=>{
    const name=id+'-'+e+'.png',filename=path.join(out,name),bytes=Buffer.from(data,'base64');
    if(!fs.existsSync(filename))fs.writeFileSync(filename,bytes,{flag:'wx'});
    else if(!fs.readFileSync(filename).equals(bytes))throw Error('资源不匹配：'+name);
    return '/packs/tao-multi/suites/'+key+'/'+name;
  });
  const temp=path.join(dir,'.pack-'+process.pid+'.tmp');fs.writeFileSync(temp,JSON.stringify(pack,null,2)+'\n',{flag:'wx'});
  fs.renameSync(temp,path.join(dir,'pack.json'));console.log(m.name,m.version,key,fs.readdirSync(out).length,'portraits');
} else throw Error('extract <ntd-web> <输出.taopack> | install <输入.taopack>');
