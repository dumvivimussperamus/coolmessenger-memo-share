const DATA=JSON.parse(document.getElementById('data').textContent);
const $=(s,r=document)=>r.querySelector(s),form=$('#form');
const el=(t,p={},...k)=>{const e=Object.assign(document.createElement(t),p);e.append(...k);return e};
const THEMES=[['coral','산호','#e96b5a'],['forest','숲','#a2c058'],['sky','하늘','#a0b6d8'],['dark','다크','#212121']];
const SIZES=[['small','작게'],['normal','보통'],['large','크게'],['xlarge','아주 크게']];
const radio=(name,id,text,on,color)=>{const l=el('label',{},el('input',{type:'radio',name,value:id,checked:on}));if(color){const d=el('span',{className:'dot'});d.style.background=color;l.append(d)}l.append(text);return l};
$('#themes').append(...THEMES.map(([id,t,c],i)=>radio('theme',id,t,!i,c)));
$('#sizes').append(...SIZES.map(([id,t],i)=>radio('size',id,t,i===1)));

const today=()=>{const d=new Date();return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,0)}-${String(d.getDate()).padStart(2,0)}`};
form.start.value=form.filesStart.value=today();
const yearsAgo=n=>{const [y,m,d]=today().split('-').map(Number);return `${y-n}-${String(m).padStart(2,0)}-${String(m===2&&d===29?28:d).padStart(2,0)}`};
const KEY='memo-guide-options';
try{const saved=JSON.parse(localStorage.getItem(KEY)||'{}');for(const [n,v] of Object.entries(saved)){const f=form.elements[n];if(!f)continue;if(f.type==='checkbox')f.checked=v===true;else f.value=v}}catch{}

const daysAgo=n=>{const d=new Date();d.setDate(d.getDate()-n);return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,0)}-${String(d.getDate()).padStart(2,0)}`};
const clock=v=>{const [h,m]=v.split(':').map(Number);return `${h<12?'오전':h<18?'오후':'저녁'} ${h%12||12}시${m?` ${m}분`:''}`.replace('오후 12시','낮 12시').replace('오전 12시','밤 12시')};
const day=v=>{const [y,m,d]=v.split('-').map(Number);return `${y}년 ${m}월 ${d}일`};
const folder=()=>form.folder.value.replace(/["'`\\\/<>{}$\u0000-\u001f]/g,'').trim()||'업무 알림';
function read(){
  const f=form,theme=THEMES.find(t=>t[0]===f.theme.value)||THEMES[0],size=SIZES.findIndex(s=>s[0]===f.size.value);
  const list=f.listOn.checked?f.list.value||'08:00':'',alert=f.alertOn.checked?f.alert.value||'12:20':'',start={today:today(),1:yearsAgo(1),2:yearsAgo(2)}[f.startKind.value]||f.start.value||today(),filesFrom=f.filesKind.value==='date'&&f.filesStart.value||'',weekends=f.weekends.value==='1';
  return {raw:{theme:theme[0],text_size:SIZES[size][0],start_date:start,files_start_date:filesFrom===start?'':filesFrom,period:start<daysAgo(60)?start:'60',folder_name:folder(),list_time:list,alert_time:alert,weekends},
    list:list&&clock(list),alert:alert&&clock(alert),weekends,days:weekends?'매일':'평일',notes:f.notes.checked,files:f.files.checked,start:day(start),old:start<daysAgo(60),filesFrom:filesFrom&&filesFrom!==start?day(filesFrom):'',folder:folder(),
    auto:f.auto.checked,autoFrom:f.auto.checked&&f.autoFrom.value?day(f.autoFrom.value):'',theme:theme[0],themeName:theme[1],size,sizeName:SIZES[size][1]};
}
const webFile=(name,o)=>{
  const t=DATA.web[name];
  if(name==='코드.gs')return t.replace("const FOLDER_NAME = '업무 알림'",()=>`const FOLDER_NAME = '${o.folder}'`);
  if(name==='index.html')return t.replace('data-theme="coral"',`data-theme="${o.theme}"`).replace('FIRST_SIZE=1',`FIRST_SIZE=${o.size}`);
  return t;
};

let timer;const toast=t=>{$('#toast').textContent=t;$('#toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('#toast').hidden=true,2600)};
async function copy(text,source){
  try{await navigator.clipboard.writeText(text)}
  catch{ // 파일로 열었을 때 복사가 막힌 브라우저
    const a=el('textarea',{value:text});a.style.cssText='position:fixed;opacity:0';document.body.append(a);a.select();const ok=document.execCommand('copy');a.remove();
    if(!ok){const r=document.createRange();r.selectNodeContents(source);getSelection().removeAllRanges();getSelection().addRange(r);toast('내용을 선택했습니다. Ctrl + C를 눌러 복사하세요.');return}
  }
  toast('복사했습니다. 붙여 넣으세요.');
}
document.addEventListener('click',e=>{const b=e.target.closest('[data-copy]');if(b){const s=$(b.dataset.copy);copy(s.textContent,s)}});
let made=0;
function block(title,note,text,cls=''){
  const id='c'+(++made);
  return el('div',{className:'code'},el('header',{},el('b',{textContent:title}),el('button',{type:'button',className:'btn small'+(cls?'':' quiet'),textContent:'복사',ariaLabel:title+' 복사'})),
    ...(note?[el('p',{className:'sub',textContent:note})]:[]),el('pre',{id,className:cls,tabIndex:0,textContent:text}));
}
const bind=n=>{const b=$('button',n);b.dataset.copy='#'+$('pre',n).id;return n};

const web={};for(const name of Object.keys(DATA.web)){web[name]=bind(block(name,'',''));$('#webcode').append(web[name])}
for(const [name,note] of DATA.order){
  const d=el('details',{},el('summary',{textContent:`${name}`})),box=el('div');d.append(box);
  d.addEventListener('toggle',()=>{if(d.open)box.replaceChildren(bind(block(name,note,pcText(name))))});$('#pccode').append(d);
}
function pcText(name){return name==='options.json'?JSON.stringify(read().raw,null,2)+'\n':DATA.pc[name]}
const cards=PROMPTS.map(p=>{const n=bind(block(p.title,p.where,'','text'));const c=el('div',{className:'card'},n);$('#prompts').append(c);return [p,$('pre',n)]});
const stepPre=STEPS.map(([title,fn])=>{const li=el('li',{className:'card'});const n=block(title,'','','text');$('header b',n).replaceWith(el('h3',{textContent:title}));const pre=$('pre',n);li.append(bind(n));$('#steps').append(li);return [fn,pre]});

function update(){
  const o=read(),f=form,ask=$('[name=mode]:checked').value==='ask';
  f.list.disabled=!f.listOn.checked;f.alert.disabled=!f.alertOn.checked;f.autoFrom.disabled=!f.auto.checked;
  f.start.hidden=f.startKind.value!=='date';f.filesStart.hidden=f.filesKind.value!=='date';$('#filesFromRow').hidden=!o.files;$('#longNote').hidden=!o.old;
  const same=o.raw.list_time&&o.raw.list_time===o.raw.alert_time;
  $('#formNote').textContent=same?'목록과 알림의 시각이 같습니다. 서로 다르게 골라 주세요.':f.folder.value.trim()!==o.folder?`폴더 이름은 "${o.folder}"(으)로 넣습니다. 따옴표나 빗금은 쓸 수 없습니다.`:'';
  $('#zip').disabled=Boolean(same);
  document.querySelectorAll('[data-v=folder]').forEach(n=>n.textContent=o.folder);
  $('#noNotes').hidden=o.notes;
  const on=[];
  if(o.notes)on.push(`쪽지 전문 저장: ${o.start} 이후 쪽지를 한 건씩 Google 문서로 저장합니다.`);
  if(o.files)on.push(`첨부파일과 공문 저장: ${o.filesFrom||o.start} 이후 PC에 받은 파일을 올립니다. 받은 파일 폴더가 맞는지 먼저 확인하세요. 공문 폴더를 따로 고르면 그 폴더에 새로 넣는 파일도 올립니다.`);
  on.push('완료 여부 맞추기: PC와 Google 할 일의 완료 표시를 똑같이 맞춥니다.');
  if(o.list||o.alert)on.push(`캘린더 할 일 목록과 미완료 알림: ${[o.list&&`${o.days} ${o.list}에 목록`,o.alert&&`${o.days} ${o.alert}에 알림`].filter(Boolean).join(', ')}`);
  if(o.auto)on.push(`컴퓨터를 켤 때 자동 실행: 환경 설정 맨 아래의 "프로그램"에서 켭니다.${o.autoFrom?` 자동 실행 시작 날짜에 ${o.autoFrom}을 넣으세요.`:''} 쿨메신저도 켜져 있어야 새 쪽지가 PC에 저장됩니다.`);
  $('#turnOn').replaceChildren(...on.map(t=>{const i=t.indexOf(':');return el('li',{},el('b',{textContent:t.slice(0,i)}),t.slice(i))}));
  $('#calText').textContent=[o.list&&`${o.days} ${o.list}에 소리 없이 목록이 들어갑니다.`,o.alert&&`${o.days} ${o.alert}에 남은 일이 있으면 울립니다.`].filter(Boolean).join(' ')||'목록과 알림을 쓰지 않는 것으로 골랐습니다. 나중에 환경 설정에서 켤 수 있습니다.';
  for(const [n,node] of Object.entries(web))$('pre',node).textContent=webFile(n,o);
  for(const [p,pre] of cards)pre.textContent=p.text(o,ask);
  for(const [fn,pre] of stepPre)pre.textContent=fn(o);
  document.querySelectorAll('#pccode details[open]').forEach(d=>{if($('summary',d).textContent==='options.json')$('pre',d).textContent=pcText('options.json')});
  try{const v={};for(const e of form.elements)if(e.name&&(e.type!=='radio'||e.checked))v[e.name]=e.type==='checkbox'?e.checked:e.value;localStorage.setItem(KEY,JSON.stringify(v))}catch{}
}
form.addEventListener('input',update);form.addEventListener('submit',e=>e.preventDefault());
document.querySelectorAll('[name=mode]').forEach(r=>r.addEventListener('change',update));

// ---- 두 갈래 ----
const TABS=['use','ask'];
function choose(id,focus){for(const t of TABS){const b=$('#tab-'+t),on=t===id;b.setAttribute('aria-selected',on);b.tabIndex=on?0:-1;$('#'+t).hidden=!on;if(on&&focus)b.focus()}}
TABS.forEach((t,i)=>{const b=$('#tab-'+t);b.addEventListener('click',()=>{choose(t);const top=$('#'+t).getBoundingClientRect().top+scrollY-$('.ways').offsetHeight;if(scrollY>top)scrollTo({top,behavior:'instant'})});b.addEventListener('keydown',e=>{if(/^Arrow(Left|Right)$/.test(e.key))choose(TABS[1-i],true)})});
choose(location.hash==='#ask'?'ask':'use');

// ---- 압축 파일 ----
const TABLE=Array.from({length:256},(_,n)=>{for(let k=0;k<8;k++)n=n&1?0xedb88320^(n>>>1):n>>>1;return n>>>0});
const crc=b=>{let c=~0;for(const x of b)c=TABLE[(c^x)&255]^(c>>>8);return ~c>>>0};
function zip(files){
  const enc=new TextEncoder(),parts=[],dir=[];let at=0,size=0;const d=new Date();
  const time=d.getHours()<<11|d.getMinutes()<<5|d.getSeconds()>>1,date=d.getFullYear()-1980<<9|d.getMonth()+1<<5|d.getDate();
  const pack=(n,list)=>{const v=new DataView(new ArrayBuffer(n));let i=0;for(const [w,x] of list){w===2?v.setUint16(i,x,true):v.setUint32(i,x,true);i+=w}return new Uint8Array(v.buffer)};
  for(const [name,body] of files){
    const n=enc.encode(name),b=typeof body==='string'?enc.encode(body):body,c=crc(b);
    const common=[[2,20],[2,0x800],[2,0],[2,time],[2,date],[4,c],[4,b.length],[4,b.length],[2,n.length],[2,0]];
    parts.push(pack(30,[[4,0x04034b50],...common]),n,b);
    const h=pack(46,[[4,0x02014b50],[2,20],...common,[2,0],[2,0],[2,0],[4,0],[4,at]]);dir.push(h,n);size+=46+n.length;at+=30+n.length+b.length;
  }
  return new Blob([...parts,...dir,pack(22,[[4,0x06054b50],[2,0],[2,0],[2,files.length],[2,files.length],[4,size],[4,at],[2,0]])],{type:'application/zip'});
}
$('#zip').addEventListener('click',()=>{
  const files=Object.keys(DATA.pc).concat('options.json').map(n=>['memo-calendar/'+n,n.endsWith('.cmd')?pcText(n).replace(/\r?\n/g,'\r\n'):pcText(n)]);
  for(const [n,b64] of Object.entries(DATA.bin))files.push(['memo-calendar/'+n,Uint8Array.from(atob(b64),c=>c.charCodeAt(0))]);
  const url=URL.createObjectURL(zip(files)),a=el('a',{href:url,download:'memo-calendar.zip'});document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);
  toast('내려받기를 시작했습니다. 다운로드 폴더를 확인하세요.');
});
update();
