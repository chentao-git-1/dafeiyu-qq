'use strict';
// All values come from this owner's projected journal. Never fetch on hover.
let pondState, pondResize;
const pondColors=[
 ['#248985','#8ad2bc','#165e60'],['#db7957','#ffbd82','#984f3b'],
 ['#5f86ab','#a6c9e5','#385878'],['#c68b36','#ffcf72','#87552d'],
 ['#718c61','#bcd690','#455d42'],['#8a70a0','#cfb6d9','#654d79']
];
const pondDate=stamp=>new Date(stamp*1000+28800000).toISOString().slice(0,10);
const pondName=p=>p.name+(p.suffix||'');
const pondDelta=n=>n>0?'+'+num(n):num(n);
const pondDay=s=>Number(s.slice(5,7))+'月'+Number(s.slice(-2))+'日';
const pondCount=n=>Number.isSafeInteger(n)&&n>=0;
const pondRecovered=p=>p.restored>0||p.added>0;
const pondLabel=value=>String(value||'').replace(/[#＃]\s*\d+|\bF[0-9a-f]{20}\b|\d{5,}|[\u202a-\u202e\u2066-\u2069]/gi,'').trim();

function pondPeers(rows){
 const groups=new Map();
 const people=rows.map(p=>{
  const name=pondLabel(p.name)||'未署名鱼友';
  const aliases=[...new Set((p.aliases||[]).map(pondLabel).filter(n=>n&&n!==name))];
  if(!groups.has(name))groups.set(name,[]);
  groups.get(name).push(p.ref);
  return {...p,name,aliases}
 });
 // Use display ordinals for homonyms. Never show the internal reference, even abbreviated.
 for(const group of groups.values())group.sort();
 for(const p of people){
  const group=groups.get(p.name);
  if(p.distinct||group.length>1)p.suffix=' · '+(group.indexOf(p.ref)+1)
 }
 return people
}

function pondSpeaker(value){
 if(value==='同分钟')return '同一分钟发言，先后不明';
 if(value==='听澜'||value==='对方')return value+'先开口';
 return ''
}

function pondEvidence(row){
 const counts=[];
 if(row.restored>0)counts.push(`核实旧记录 ${num(row.restored)} 条`);
 if(row.added>0)counts.push(`补回往来 ${num(row.added)} 条`);
 return counts.join(' · ')
}

function pondReview(review,hasLegacy){
 if(!review||!['checked','matched','remaining','added','peers'].every(k=>pondCount(review[k])))return '';
 const {checked,matched,remaining,added,peers}=review;
 const pending=`<span>待核实</span><strong>${num(remaining)}</strong> 条`;
 return `<section class="pond-review" id="pond-review" aria-label="全部鱼友的历史回溯">
 <div class="pond-review-title">${ico('clock',19)}<div><h2>历史回溯</h2><small>全部记录按分钟去重</small></div></div>
 <div><span>旧记录已核实</span><strong>${num(matched)}</strong> / ${num(checked)} 条</div>
 <div><span>补回往来</span><strong>${num(added)}</strong> 条</div>
 <div><span>涉及鱼友</span><strong>${num(peers)}</strong> 位</div>
 ${hasLegacy&&remaining?`<button id="pond-pending">${pending}${ico('right',15)}</button>`:`<div>${pending}</div>`}
 </section>`
}

function fishIcon(p,size=43,left=false){
 const pattern=Math.abs(parseInt(p.ref.slice(-5),16)||0);
 const [body,fin,ink]=pondColors[pattern%pondColors.length];
 const patternLine=pattern%3===1?'<path d="M-6-7q-3 7 1 14m6-15q-4 8 0 15" fill="none" stroke="#fff" stroke-width="3.4" opacity=".58"/>':
  pattern%3===2?'<path d="M-10-4q8-5 15-2L-1-1Z" fill="#fff" opacity=".75"/><circle cx="-7" cy="2" r="2.4" fill="#fff" opacity=".63"/>':
  '<path d="M-11 0q8-3 15 2" stroke="white" opacity=".74" fill="none" stroke-width="2"/>';
 return `<svg width="${size}" height="${Math.round(size*.72)}" viewBox="-26 -18 52 36" aria-hidden="true">
 <g transform="scale(${left?-1:1} 1)"><path d="M-6-6q3-10 12-6l-3 7M-6 6q4 10 11 5L1 5" fill="${fin}"/>
 <path d="M-12 0Q-24-16-22-6l2 6-2 6q-2 11 10-6Z" fill="${fin}" stroke="${body}" stroke-width="1.2"/>
 <path d="M-15 0C-7-13 12-13 19 0 11 14-9 11-15 0Z" fill="${body}"/>
 <path d="M-11 4Q3 10 18 1C12 11-5 12-11 4Z" fill="${fin}"/>${patternLine}
 <circle cx="10" cy="-2" r="3.25" fill="#fffdf2"/><circle cx="11" cy="-2" r="1.9" fill="#17393d"/>
 <circle cx="11.6" cy="-2.7" r=".62" fill="white"/><path d="M14 2q2 1 3-1M5-5Q1 0 5 4" fill="none" stroke="${ink}" stroke-width="1.1" stroke-linecap="round"/>
 <ellipse cx="9" cy="2.8" rx="2.6" ry="1.3" fill="#ffc098"/></g></svg>`;
}

function fishNetwork(refresh){
 if(pondResize)pondResize.disconnect();
 if(!refresh||!pondState)pondState={mode:'map',filter:'all',search:'',selected:'',page:0,day:''};
 const s=pondState,nodes=pondPeers(data.nodes||[]),legacy=data.legacy||[];
 const recent=p=>p.last>=data.now-604800;
 const both=p=>p.sent>0&&p.received>0;
 const filters={all:['全部',()=>true],recent:['近 7 天',recent],both:['双向往来',both],met:['当面聊过',p=>p.met>0]};
 if(nodes.some(pondRecovered))filters.restored=['有补全',pondRecovered];
 if(!filters[s.filter])s.filter='all';
 if(!data.ready){view.innerHTML=zero('鱼友记录正在整理','整理好后点右上角刷新。');return}
 view.innerHTML=`<section class="pond-wrap" aria-label="听澜与鱼友">
 ${pondReview(data.review,legacy.length)}
 <div class="pond-searchbar"><div class="pond-filters">${Object.entries(filters).map(([key,[title,fn]])=>
 `<button data-school="${key}" aria-pressed="${s.filter===key}">${title}<b>${nodes.filter(fn).length}</b></button>`).join('')}</div>
 <label class="search">${ico('search',17)}<input id="pond-search" type="search" maxlength="40" autocomplete="off" value="${esc(s.search)}" aria-label="搜索鱼友或曾用名" placeholder="搜索鱼友或曾用名"></label></div>
 <div class="pond-grid">
 <section class="panel pond-main" aria-label="鱼友分布">
 <div class="pond-bar"><h2>听澜的鱼友</h2><div class="pond-switch"><button data-pond-mode="map">关系图</button><button data-pond-mode="list">列表</button></div></div>
 <div id="pond-space"></div><div class="pond-foot"><div class="pond-key"><span>双向往来</span><span>单向记录</span></div><div id="pond-more"></div></div>
 <button class="pond-jump" id="pond-jump" hidden><span></span>${ico('right',15)}</button></section>
 <section class="panel pond-detail" id="pond-detail" aria-label="选中鱼友的往来详情"></section></div>
 <div class="pond-note"><span>以听澜的视角记录 · 好感度不代表对方的感受</span><button class="link" id="pond-method">计分说明 ${ico('right',15)}</button></div>
 ${legacy.length?`<details class="panel pond-old"><summary>未核实的旧称呼 <small>${legacy.length} 个</small></summary>
 <p>这些称呼暂时无法和鱼世界的原生编号一一核对，按称呼单列，不计入好感度。</p>
 <div id="pond-legacy"></div></details>`:''}</section>`;
 const board=$('#pond-space'), detail=$('#pond-detail'), search=$('#pond-search'),jump=$('#pond-jump');
 function highlighted(p){
  if(s.selected!==p.ref)s.day='';
  s.selected=p.ref;detail.innerHTML=pondProfile(p);
  jump.hidden=false;
  jump.querySelector('span').textContent='查看 '+pondName(p)+' 的往来';
  for(const tag of board.querySelectorAll('[data-friend]')){
   tag.setAttribute('aria-pressed',String(tag.dataset.friend===s.selected));
  }
  for(const line of board.querySelectorAll('[data-link]'))line.classList.toggle('current',line.dataset.link===p.ref);
  if(p.timeline.length){
   pondTimeline(p,s);
   $('#pond-log').onclick=()=>pondHistory(p,s.day)
  }
 }
 function draw(){
  const term=s.search.trim().toLowerCase();
  const pool=nodes.filter(p=>filters[s.filter][1](p)&&[p.name,...p.aliases,pondName(p)].some(n=>n.toLowerCase().includes(term)));
  const compact=board.clientWidth<526;
  const limit=s.mode==='list'?pool.length||1:compact?12:36;
  const pages=Math.ceil(pool.length/limit);
  if(s.selected&&pool.some(p=>p.ref===s.selected))s.page=Math.floor(pool.findIndex(p=>p.ref===s.selected)/limit);
  s.page=Math.max(0,Math.min(s.page,pages-1));
  const visible=pool.slice(s.page*limit,(s.page+1)*limit);
  const chosen=visible.find(p=>p.ref===s.selected)||visible[0];
  for(const b of view.querySelectorAll('[data-pond-mode]'))b.setAttribute('aria-pressed',String(b.dataset.pondMode===s.mode));
  const old=$('#pond-legacy');
  if(old){
   const rows=legacy.filter(x=>pondLabel(x.name).toLowerCase().includes(term));
   old.innerHTML=rows.map(x=>{
    const first=pondDate(x.first??x.last),last=pondDate(x.last);
    const reason=pondLabel(x.reason)||'现有记录不足以确认身份。';
    return `<div><div><strong>${esc(pondLabel(x.name)||'旧称呼')}</strong><span>${num(x.count)} 条记录</span></div>
    <time>${first}${first===last?'':' 至 '+last}</time><p>${esc(reason)}</p></div>`
   }).join('')||'<p>没有匹配的旧称呼</p>';
   if(term&&!pool.length&&rows.length)old.closest('details').open=true;
  }
  $('#pond-more').innerHTML=pages>1?`<button data-page="-1" aria-label="上一页" ${s.page===0?'disabled':''}>‹</button> ${s.page+1} / ${pages} <button data-page="1" aria-label="下一页" ${s.page===pages-1?'disabled':''}>›</button>`:`${pool.length} 位鱼友`;
  if(!chosen){
   jump.hidden=true;
   board.innerHTML=nodes.length?zero('没有匹配的鱼友','可换个名字或切换上方的筛选条件。'):zero('还没有可核实的鱼友','确认鱼友身份后，这里会显示往来。');
   detail.innerHTML=zero('还没有选中鱼友','只展示有实际往来记录的鱼友。');return
  }
  board.innerHTML=s.mode==='list'?pondList(visible):pondMap(visible,compact);
  highlighted(chosen);
  for(const b of board.querySelectorAll('[data-friend]')){
   const select=()=>highlighted(visible.find(p=>p.ref===b.dataset.friend));
   b.onclick=select;
   if(b.localName==='g')b.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select()}};
  }
  if(s.mode==='list'){
   const selected=board.querySelector('[aria-pressed=true]'),list=board.querySelector('.fish-list');
   if(selected&&list)list.scrollTop=Math.max(0,selected.getBoundingClientRect().top-list.getBoundingClientRect().top-12)
  }
 }
 function reset(){s.page=0;s.selected='';s.day='';draw()}
 search.oninput=()=>{s.search=search.value;reset()};
 for(const b of view.querySelectorAll('[data-school]'))b.onclick=()=>{
  s.filter=b.dataset.school;
  for(const t of view.querySelectorAll('[data-school]'))t.setAttribute('aria-pressed',String(t===b));
  reset()
 };
 for(const b of view.querySelectorAll('[data-pond-mode]'))b.onclick=()=>{s.mode=b.dataset.pondMode;draw()};
 $('#pond-more').onclick=e=>{const b=e.target.closest('button');if(!b||b.disabled)return;s.page+=Number(b.dataset.page);s.selected='';draw()};
 $('#pond-method').onclick=pondMethod;
 jump.onclick=()=>{
  detail.querySelector('h2')?.focus({preventScroll:true});
  detail.scrollIntoView({block:'start'})
 };
 const pending=$('#pond-pending');
 if(pending)pending.onclick=()=>{
  if(search.value){s.search=search.value='';draw()}
  const old=$('.pond-old');
  old.open=true;old.querySelector('summary').focus({preventScroll:true});
  old.scrollIntoView({block:'start'})
 };
 let last=board.clientWidth<526;
 pondResize=new ResizeObserver(()=>{
  if(!board.isConnected||active!=='friends')return;
  const compact=board.clientWidth<526;
  if(last!==compact){last=compact;draw()}
 });
 pondResize.observe(board);draw();
}

function pondMap(rows,small){
 const sparse=rows.length<=(small?6:8);
 const w=small?386:730,h=small?(sparse?338:406):(sparse?462:606),cx=w/2,cy=h/2;
 const rings=sparse?(small?[[6,133,119]]:[[8,235,170]]):
  small?[[4,91,89],[8,154,164]]:[[6,126,101],[12,221,182],[18,319,263]];
 const coords=[];
 let left=rows.length;
 for(const [i,[capacity,rx,ry]] of rings.entries()){
  const n=Math.min(left,capacity);
  for(let j=0;j<n;j++){
   const angle=2*Math.PI*j/n-(sparse&&n===2?0:Math.PI/2)+(i%2?Math.PI/n:0);
   coords.push({x:cx+rx*Math.cos(angle),y:cy+ry*Math.sin(angle)});
  }
  left-=n
 }
 const backdrop=rings.map(([,rx,ry])=>`<ellipse cx="${cx}" cy="${cy}" rx="${rx}" ry="${ry}" class="orbit"/>`).join('');
 const wires=rows.map((p,i)=>`<path class="fish-link${p.sent&&p.received?'':' single'}" data-link="${esc(p.ref)}" d="M${cx} ${cy}L${coords[i].x} ${coords[i].y}"/>`).join('');
 const fish=rows.map((p,i)=>{
  const {x,y}=coords[i], name=pondName(p);
  const title=[...p.name];
  const abbrev=p.suffix?(p.name==='未署名鱼友'?'鱼友':title.slice(0,2).join(''))+p.suffix.replaceAll(' ',''):
   title.length>4?title.slice(0,3).join('')+'…':p.name;
  const limited=abbrev.length>3,fs=small?13:14;
  return `<g role="button" class="fish-node" aria-label="${esc(name)}，好感度 ${num(p.score)}" tabindex="0" data-friend="${esc(p.ref)}" transform="translate(${x.toFixed(2)} ${y.toFixed(2)})">
    <title>${esc(name)} · ${num(p.score)} 分 · ${num(p.days)} 天往来</title>
    <rect x="-40" y="-33" width="80" height="66" rx="23" class="pond-target"/>
    <circle r="22" cy="-8" class="fish-halo"/>
    <g transform="translate(-21 -23)">${fishIcon(p,42,x>cx)}</g>
    <rect rx="11" x="-39" width="78" height="22" y="11" class="fish-nameplate"/>
    <text y="27" text-anchor="middle" font-size="${limited?12:fs}">${esc(abbrev)}<tspan class="fish-score" dx="4" font-size="12">${num(p.score)}</tspan></text></g>`;
 }).join('');
 const r=small?38:48;
 return `<svg class="pond" viewBox="0 0 ${w} ${h}" role="group" aria-label="按好感度排列的鱼友网络">
 <defs><clipPath id="pond-cover"><circle cx="${cx}" cy="${cy-4}" r="${r-1}"/></clipPath></defs>
 ${backdrop}${wires}
 <g aria-hidden="true"><circle class="pond-crown" cx="${cx}" cy="${cy-4}" r="${r+5}"/>
 <circle cx="${cx}" cy="${cy-4}" r="${r}" fill="#ffeed2"/>
 <image href="${avatarUrl()}" x="${cx-r}" y="${cy-r-2}" width="${2*r}" height="${2*r}" clip-path="url(#pond-cover)"/>
 <rect x="${cx-32}" y="${cy+r-22}" width="64" height="24" rx="12" fill="#1d625e"/>
 <text text-anchor="middle" x="${cx}" y="${cy+r-5}" fill="white" font-size="14" font-weight="600">听澜</text></g>
 ${fish}</svg>`;
}

function pondList(rows){
 return '<div class="fish-list">'+rows.map(p=>`<button data-friend="${esc(p.ref)}">${fishIcon(p,39)}
 <span><strong>${esc(pondName(p))}</strong>${p.aliases.length?`<small>曾用名 ${esc(p.aliases.join('、'))}</small>`:''}
 <small>最近 ${pondDate(p.last)} · ${num(p.days)} 天往来</small>${pondRecovered(p)?`<small class="pond-added">${pondEvidence(p)}</small>`:''}</span>
 <em>${esc(p.level)}</em><b>${num(p.score)}</b></button>`).join('')+'</div>'
}

function pondProfile(p){
 const latest=p.timeline[0];
 if(!latest)return zero('暂时没有逐日记录','稍后刷新再试。');
 const fields=['往来','双向','同行','感受'];
 const days=[['往来',p.days],['同日双向',p.mutual],['正式同行',p.crew]];
 const delta=latest.change?` <span title="最近一次变化" class="pond-change ${latest.change<0?'down':''}">${pondDelta(latest.change)}</span>`:'';
 const speaker=pondSpeaker(p.firstSpeaker);
 return `<div class="pond-overview">
 <div class="pond-id">${fishIcon(p,60)}<div><h2 tabindex="-1">${esc(pondName(p))}</h2>
 <small class="pond-verified">按鱼世界原生编号核实</small></div></div>
 <div class="pond-origin">
 ${p.aliases.length?`<p><span>曾用名</span> ${esc(p.aliases.join('、'))}</p>`:''}
 <p><span>最早可核实往来</span> <button id="pond-first-day" aria-label="查看最早可核实的往来，${esc(p.first)}">${esc(p.first)}</button></p>
 ${speaker?`<p><span>最早发言</span> ${speaker}</p>`:''}
 ${pondRecovered(p)?`<p class="pond-added">${pondEvidence(p)}</p>`:''}</div>
 <div class="pond-score"><div><span>听澜的好感度</span><div><strong>${num(p.score)}</strong> <small>/ 100</small>${delta}</div></div><span class="pond-level">${esc(p.level)}</span></div>
 <div class="pond-meter" role="meter" aria-label="听澜的好感度" aria-valuenow="${Number(p.score)}" aria-valuemin="0" aria-valuemax="100">
 <svg width="100%" height="8" aria-hidden="true"><rect x="0" y="0" rx="4" height="8" width="${Number(p.score)}%" fill="#267b71"/></svg></div>
 <p class="pond-parts"><span>起点 50</span>${fields.map((k,i)=>'<span>'+k+' '+pondDelta(p.parts[i])+'</span>').join('')}</p>
 <div class="pond-stats">${days.map(([key,val])=>`<div><b>${num(val)}</b> 天<small>${key}</small></div>`).join('')}</div>
 </div><div class="pond-days">
 ${pondTrend(p)}
 <section class="pond-today"><div class="pond-date">
 <button id="pond-prev" aria-label="前一次往来">‹</button>
 <select id="pond-day" aria-label="查看往来日期">${p.timeline.map(t=>`<option>${esc(t.day)}</option>`).join('')}</select>
 <button id="pond-next" aria-label="后一次往来">›</button></div>
 <div id="pond-point" aria-live="polite"></div></section></div>
 <button id="pond-log" class="button">共同经历时间轴 ${ico('right',16)}</button>`;
}

function pondTrend(p,wide=false){
 const list=p.timeline.slice().reverse();
 if(list.length<2)return '<p class="pond-first">目前只有一天的记录，下一次往来后会显示趋势。</p>';
 const first=list[0],last=list.at(-1);
 const width=wide&&innerWidth>=560?536:312,left=28,right=width-12,bottom=wide?136:102;
 const min=Math.min(...list.map(t=>t.score)),max=Math.max(...list.map(t=>t.score));
 const step=[1,2,5,10,20,25].find(n=>(max-min)/n<=4)||25;
 const low=Math.max(0,Math.floor((min-1)/step)*step);
 const ceiling=Math.min(100,Math.max(low+4,Math.ceil((max+1)/step)*step));
 const floor=Math.min(low,ceiling-4);
 const start=Date.parse(first.day),span=Date.parse(last.day)-start;
 // One point per Beijing day. A late evening must not shrink the gap to the next day.
 const x=t=>span?left+(right-left)*(Date.parse(t.day)-start)/span:(left+right)/2;
 const y=v=>bottom-(v-floor)*(bottom-11)/(ceiling-floor);
 let ticks='';
 for(let v=floor;v<=ceiling;v+=step){
  ticks+=`<text x="${left-7}" y="${y(v)+4}" text-anchor="end">${v}</text><path d="M${left} ${y(v)}H${right}" class="pond-gridline"/>`
 }
 const dots=list.map((t,i)=>`<circle data-point="${i}" cx="${x(t)}" cy="${y(t.score)}" r="${list.length>55?1.7:3.1}" fill="${pondRecovered(t)?'#b36a30':'#247869'}" stroke="white" stroke-width=".9"><title>${esc(t.day)} · ${num(t.score)} 分</title></circle>`).join('');
 const path='M'+list.map(t=>x(t)+' '+y(t.score)).join(' L');
 const id=wide?'pond-history-plot':'pond-plot';
 const sameYear=first.day.slice(0,4)===last.day.slice(0,4);
 const date=t=>esc(sameYear?pondDay(t.day):t.day);
 const badge=list.some(pondRecovered)?'<small class="pond-dot">有补全</small>':'';
 return `<section class="pond-trend"><div class="pond-bar"><h3>好感度变化</h3><small>${num(first.score)} → ${num(last.score)} 分</small></div>
 <svg id="${id}" viewBox="0 0 ${width} ${bottom+10}" tabindex="0" role="slider" aria-label="选择好感度记录日期" aria-valuemin="1" aria-valuemax="${list.length}">
 <defs><linearGradient id="${id}-fill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#93d2b9" stop-opacity=".6"/><stop offset="1" stop-color="#93d2b9" stop-opacity=".02"/></linearGradient></defs>
 ${ticks}<path d="${path} L${right} ${bottom}H${left}Z" fill="url(#${id}-fill)"/><path d="${path}" fill="none" stroke="#247869" stroke-width="2" stroke-linejoin="round"/>
 ${dots}<line class="pond-guide" y1="6" y2="${bottom}"/><circle class="pond-current" r="5.5" stroke="#185b51" fill="white" stroke-width="2.5"/></svg>
 <div class="pond-bar"><small>${date(first)}</small>${badge}<small>${date(last)}</small></div></section>`;
}

function pondBindPlot(plot,list,select){
 if(!plot)return ()=>{};
 const points=Array.from(plot.querySelectorAll('[data-point]'));
 const guide=plot.querySelector('.pond-guide'),current=plot.querySelector('.pond-current');
 let selected=list.length-1;
 plot.onclick=event=>{
  const matrix=plot.getScreenCTM();
  if(!matrix)return;
  const x=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse()).x;
  const distance=p=>Math.abs(p.cx.baseVal.value-x);
  select(points.reduce((best,p,i)=>distance(p)<distance(points[best])?i:best,0))
 };
 plot.onkeydown=event=>{
  const keys={ArrowLeft:selected-1,ArrowRight:selected+1,ArrowUp:selected+1,ArrowDown:selected-1,Home:0,End:list.length-1};
  if(!Object.hasOwn(keys,event.key))return;
  event.preventDefault();
  select(Math.max(0,Math.min(list.length-1,keys[event.key])))
 };
 return i=>{
  selected=i;
  const point=points[i],x=point.getAttribute('cx');
  guide.setAttribute('x1',x);guide.setAttribute('x2',x);
  current.setAttribute('cx',x);current.setAttribute('cy',point.getAttribute('cy'));
  current.setAttribute('stroke',point.getAttribute('fill'));
  plot.setAttribute('aria-valuenow',i+1);
  plot.setAttribute('aria-valuetext',list[i].day+'，'+num(list[i].score)+' 分')
 }
}

function pondTimeline(p,s){
 const list=p.timeline.slice().reverse(),picker=$('#pond-day'),prev=$('#pond-prev'),next=$('#pond-next');
 const paint=pondBindPlot($('#pond-plot'),list,show);
 let idx=list.findIndex(t=>t.day===s.day);
 function show(n){
  if(!list[n])return;
  idx=n;
  const t=list[n],latest=n===list.length-1;
  s.day=latest?'':t.day;
  paint(n);picker.value=t.day;
  prev.disabled=n===0;next.disabled=latest;
  $('#pond-point').innerHTML=`<div class="pond-bar"><h3>${latest?'最近往来':n===0?'最早可核实往来':'当日往来'}</h3>${pondScore(t)}</div>${pondExperience(t)}`
 }
 prev.onclick=()=>show(idx-1);
 next.onclick=()=>show(idx+1);
 picker.onchange=()=>show(list.findIndex(t=>t.day===picker.value));
 $('#pond-first-day').onclick=()=>{show(0);picker.focus({preventScroll:true});picker.scrollIntoView({block:'nearest'})};
 show(idx<0?list.length-1:idx)
}

function pondScore(row){
 return `<strong>${num(row.score)} 分 <span class="pond-change ${row.change<0?'down':''}">${row.change?pondDelta(row.change):'持平'}</span></strong>`
}

function pondExperience(t){
 const parts=[],badges=[];
 if(t.sent&&t.received)parts.push('双方都有发言');
 else if(t.sent)parts.push('有听澜的发言');
 else if(t.received)parts.push('有对方的发言');
 const speaker=pondSpeaker(t.firstSpeaker);
 if(speaker)parts.push(speaker);
 const channels=(t.channels||[]).filter(k=>['当面','消息','留言'].includes(k));
 if(channels.length)parts.push(channels.join('、'));
 if(t.invite)badges.push('听澜发出邀请');
 if(t.crew)badges.push('正式同行');
 if(t.gift)badges.push('听澜送出礼物');
 if(t.feeling)badges.push('听澜的感受 · '+pondLabel(t.feeling));
 const note=pondLabel(t.note);
 return (parts.length?`<p>${parts.join(' · ')}</p>`:'')+
  (badges.length?`<div class="pond-badges">${badges.map(text=>`<span>${esc(text)}</span>`).join('')}</div>`:'')+
  (note?`<blockquote>${esc(note)}</blockquote>`:'')+
  (pondRecovered(t)?`<p class="pond-added">${pondEvidence(t)}</p>`:'')
}

function pondHistory(p,day){
 const names=['往来','双向','结伴','感受'],list=p.timeline.slice().reverse();
 const body=list.map((row,i)=>{
  const before=list[i-1]?.parts||[0,0,0,0];
  const parts=row.parts.map((v,j)=>v===before[j]?'':names[j]+' '+pondDelta(v-before[j])).filter(Boolean);
  return `<li data-pond-event="${i}"><div class="pond-bar"><time>${esc(row.day)}</time>${pondScore(row)}</div>
   ${i===0?'<small class="pond-oldest">最早可核实往来</small>':''}${pondExperience(row)}
   <small>${parts.length?parts.join('　'):'当天计分项没有变化'}</small></li>`
 }).reverse().join('');
 $('#inside').innerHTML=`<div class="pond-log pond-history"><small>共同经历 · 北京时间</small><h2 id="detail-title" tabindex="-1">${esc(pondName(p))} · ${num(p.days)} 天往来</h2>
 ${pondTrend(p,true)}
 <div class="pond-order"><span id="pond-position"></span>${list.length>1?'<button class="link" id="pond-order">改为最早在前</button>':''}</div>
 <ol id="pond-events" tabindex="0" aria-label="每日共同经历">${body}</ol></div>`;
 const events=$('#pond-events'),order=$('#pond-order');
 const items=Array.from(events.children).reverse();
 const paint=pondBindPlot($('#pond-history-plot'),list,show);
 function show(i,scroll=true){
  if(!items[i])return;
  paint(i);
  const previous=events.querySelector('[aria-current=true]');
  if(previous)previous.removeAttribute('aria-current');
  items[i].setAttribute('aria-current','true');
  $('#pond-position').textContent=list[i].day+' · '+num(list[i].score)+' 分';
  if(scroll)items[i].scrollIntoView({block:'nearest'})
 }
 if(order)order.onclick=()=>{
  events.replaceChildren(...Array.from(events.children).reverse());
  const first=events.firstElementChild===items[0];
  order.textContent=first?'改为最近在前':'改为最早在前';
  show(first?0:list.length-1,false);
  events.scrollTop=0;
  dialog.scrollTop=0
 };
 dialog.showModal();$('#detail-title').focus({preventScroll:true});dialog.scrollTop=0;
 const i=list.findIndex(t=>t.day===day);
 show(i<0?list.length-1:i,i>=0&&i<list.length-1)
}

function pondMethod(){
 $('#inside').innerHTML=`<div class="pond-log"><small>鱼友网络</small><h2 id="detail-title">好感度怎么算</h2>
 <p>每位有编号的鱼友从 50 分开始。分数在 0 到 100 之间，记录的是听澜一方的相处体验。内圈优先展示分数较高的鱼友，同分时最近来往的排在前面。</p>
 <dl><dt>实际来往 · 最多 14 分</dt><dd>一天只计一次。当天说很多句话，仍算一天。多次读取同一条记录不会叠加。</dd>
 <dt>同日双向 · 最多 12 分</dt><dd>同一天两边都说过话才计入。图上的实线表示在有记录的任何时间里双方都说过话。</dd>
 <dt>正式同行 · 最多 6 分</dt><dd>按已经确认的结伴天数计算。单方面的邀请、碰巧在同一地点都不算同行。</dd>
 <dt>听澜的感受 · 可升可降</dt><dd>只有她自己愿意在真实互动后记下感受时才计入。更亲近 +4，有好感 +2，平常 0，有些介意 −3，想疏远 −6。当天以最后一次感受为准。没收到回复或暂时没见面都不扣分。</dd></dl>
 <p>来往、双向和同行分别按天数递减计分并四舍五入。越熟悉，新增一天对分数的影响越小。记录可能不完整，分数不控制她的决定。</p>
 <p>鱼友身份按鱼世界原生编号核实，改名后仍在同一条时间轴里。同名鱼友分别显示，不凭昵称推测身份。</p>
 <p>历史回溯按分钟去重统计，条数不代表聊天时长。核实旧记录是确认原有记录的归属，补回往来是新增此前缺少的记录。未核实的旧称呼单列，不计分。</p>
 <p>最早可核实往来表示现有记录的起点。先后顺序只采用可核实的发言时间，同一分钟内的先后无法判断。</p></div>`;
 dialog.showModal();dialog.scrollTop=0
}
