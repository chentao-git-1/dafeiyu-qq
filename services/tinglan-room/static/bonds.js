'use strict';
let bondState=null;
const bondAxes=['好感度','信任度','亲密度','熟悉度','安全感'];
const bondTone=['#bd665f','#4978a6','#956196','#20786d','#a86b29'];
const bondDescription=[
 '她对这段相处产生的喜欢或不适。',
 '她在这段交流中感到可以信赖的程度。',
 '她在这段关系里感受到的亲近程度。',
 '按有确认私信的天数积累，同一天只计一次。',
 '她在对话中感受到的放松与安心程度。'
];
const bdDate=day=>`${Number(day.slice(5,7))}月${Number(day.slice(8,10))}日`;
const bdDelta=n=>n>0?'+'+num(n):num(n);
const bdColor=p=>(parseInt(p.ref.slice(-2),16)||0)%5;
const bdHistoric=p=>data.roster&&!p.owner&&p.listed===false;
const bdStored=()=>remoteRoom?'留存记录':'本地记录';
const bdType=p=>!data.roster?bdStored():bdHistoric(p)?'历史会话':p.owner?'固定身份':'QQ 好友';
const bdReviewed=p=>p.review?.used>0;
const bdUnknown=p=>bdReviewed(p)?'回看未变':'证据不足';
const bdPageSize=6;
const bdSafe=s=>String(s||'').replace(/[\u202a-\u202e\u2066-\u2069]/g,'').replace(/\d{5,}/g,'…');
const bdReasons=(p,row)=>p.owner?(row.reasons||[]).map(bdSafe).filter(Boolean):[];
function bdNames(people){
 const groups=new Map(),names=new Map();
 for(const p of people){
  const name=bdSafe(p.name).trim()||'联系人';
  if(!groups.has(name))groups.set(name,[]);
  groups.get(name).push(p.ref)
 }
 for(const [name,refs] of groups){
  refs.sort().forEach((ref,i)=>{
   const suffix=refs.length>1?' · '+(i+1):'';
   names.set(ref,{name,full:name+suffix,label:`<span class="bd-name">${esc(name)}</span>${suffix?`<span class="bd-suffix">${suffix}</span>`:''}`})
  })
 }
 return p=>names.get(p.ref)
}
function bdRosterCount(people){
 if(!data.roster)return `${bdStored()} ${num(people.length)} 位`;
 const current=people.filter(p=>p.listed).length,old=people.filter(bdHistoric).length;
 const fixed=people.length-current-old;
 return `当前好友 ${num(current)} 位 · 历史会话 ${num(old)} 位`+(fixed?` · 固定身份 ${num(fixed)} 位`:'')
}
function bdReview(p){
 const r=p.review;
 if(!r)return '';
 const events=Number.isInteger(r.events)?`，涉及 ${num(r.events)} 件事`:'';
 const result=!r.used?'没有可用于分析的记录':r.changes?`补计 ${num(r.changes)} 轮${events}`:'已回看，未发现足以计分的变化';
 const recovery=r.restored?`其中 ${num(r.extended)} 轮补齐后续内容，${num(r.restored-r.extended)} 轮仅去重。`:``;
 return `<div class="bd-review"><strong>回溯至 ${esc(r.through)}</strong><span>保留 ${num(r.turns)} 轮。${recovery}${num(r.used)} 轮参与分析。${result}。</span></div>`
}
function bondPage(refresh){
 if(!refresh||!bondState)bondState={mode:'map',ref:'',axis:3,q:'',filter:'chat',date:''};
 const state=bondState,people=data.people,recorded=people.filter(p=>p.turns>0),label=bdNames(people);
 const listScroll=refresh?$('#bd-list')?.scrollTop||0:0;
 if(!recorded.length)state.filter='all';
 view.innerHTML=`<div class="bond-grid">
 <section class="panel bond-left" aria-label="私信联系人">
 <div class="bar"><h2>联系人</h2><small>${data.roster?num(data.total)+' 位好友':bdStored()}</small></div>
 <label class="search">${ico('search',16)}<input type="search" id="bd-find" placeholder="搜索联系人" value="${esc(state.q)}" autocomplete="off" aria-label="搜索称呼或昵称" maxlength="40"></label>
 <div class="bd-filter"><button data-bd-filter="chat">有记录 ${num(recorded.length)}</button><button data-bd-filter="all">全部 ${num(people.length)}</button></div>
 <div id="bd-list"></div>
 <div class="bd-mobile"><label for="bd-switch">查看</label><select id="bd-switch" aria-label="选择私信联系人"></select></div>
 <p class="bd-footnote">${data.roster?'历史会话保留往来记录，已不在当前好友列表。同名联系人用序号区分。':'暂时无法同步好友名单，当前仅展示'+bdStored()+'。'}</p>
 </section><div class="bond-right">
 <div class="bd-toolbar"><div class="bd-modes" role="group" aria-label="私信关系视图">
 <button data-bd-mode="map"><svg width="17" height="17" viewBox="0 0 24 24" class="ico" aria-hidden="true"><circle cx="12" cy="12" r="3"/><circle cx="5" cy="5" r="2.5"/><circle cx="19" cy="5" r="2.5"/><circle cx="12" cy="20" r="2.5"/><path d="m7 7 3 3m4 0 3-3m-5 8v2"/></svg>关系总览</button>
 <button data-bd-mode="person">${ico('memory',17)}个人详情</button></div>
 <button id="bd-help" class="link">计分说明 ${ico('right',14)}</button></div>
 <div id="bd-reader"></div></div></div>`;
 const list=$('#bd-list'),select=$('#bd-switch'),modes=view.querySelectorAll('[data-bd-mode]');
 // Reuse this page's same-origin portrait when switching dimensions or contacts.
 const avatar=new Image();
 avatar.onerror=()=>{avatar.hidden=true};
 function portrait(map){
  avatar.alt=map?'':'听澜';
  avatar.className=map?'':'bd-art';
  $(map?'.bd-core':'.bd-banner').append(avatar);
  if(!avatar.hasAttribute('src'))avatar.src=avatarUrl()
 }
 let pool=[],chat=[];
 function selectRef(ref){
  if(ref!==state.ref)state.date='';
  state.ref=ref
 }
 function sync(){
  for(const b of modes){
   b.setAttribute('aria-pressed',String(b.dataset.bdMode===state.mode));
   b.disabled=b.dataset.bdMode==='person'&&!pool.length
  }
  for(const b of list.children){
   if(!b.dataset.bdId)continue;
   const current=b.dataset.bdId===state.ref;
   b.setAttribute('aria-pressed',String(current));
   if(current){
    const r=b.getBoundingClientRect(),box=list.getBoundingClientRect();
    if(r.top<box.top)list.scrollTop+=r.top-box.top;
    else if(r.bottom>box.bottom)list.scrollTop+=r.bottom-box.bottom
   }
  }
  select.value=state.mode==='person'?state.ref:''
 }
 function open(ref){
  state.mode='person';selectRef(ref);draw();
  const toolbar=$('.bd-toolbar');
  if(toolbar.getBoundingClientRect().top<0)toolbar.scrollIntoView({block:'start'});
  modes[1].focus({preventScroll:true})
 }
 function draw(){
  const map=state.mode==='map',available=map?chat:pool;
  const current=available.find(p=>p.ref===state.ref)||available[0];
  selectRef(current?.ref||'');sync();
  if(!current){
   const empty=!recorded.length;
   $('#bd-reader').innerHTML=`<section class="panel">${zero(empty?'暂无已确认的私信记录':'没有匹配的往来记录',
    empty?'确认回复已送达后，这里才会出现联系人和分数。':pool.length?'匹配的联系人尚无确认记录，可在个人详情中查看。':'可以试试其他称呼，或切换到全部联系人。')}</section>`;
   return
  }
  if(!map){bondPerson(current,label(current).full);portrait(false);return}
  const page=Math.floor(chat.indexOf(current)/bdPageSize),start=page*bdPageSize;
  const shown=chat.slice(start,start+bdPageSize);
  bondOverview(shown,chat,page,label,state,open,(ref,axis,focus)=>{
   selectRef(ref);state.axis=axis;draw();
   const buttons=$('#bd-reader').querySelectorAll(focus);
   const button=Array.from(buttons).find(b=>b.getAttribute('aria-pressed')==='true'||!b.disabled&&b.hasAttribute('data-bd-page'));
   button?.focus({preventScroll:true})
  });
  portrait(true)
 }
 function listing(){
  const keyword=state.q.trim().toLowerCase();
  pool=people.filter(p=>(p.turns>0||state.filter==='all')&&label(p).full.toLowerCase().includes(keyword));
  chat=pool.filter(p=>p.turns>0);
  for(const b of view.querySelectorAll('[data-bd-filter]'))b.setAttribute('aria-pressed',String(b.dataset.bdFilter===state.filter));
  list.innerHTML=pool.map(p=>`<button data-bd-id="${esc(p.ref)}" title="${esc(label(p).full)} · ${bdType(p)}">
   <span class="bd-icon tint-${bdColor(p)}">${p.owner?ico('memory',20):esc(Array.from(label(p).name)[0])}</span>
   <span class="bd-who"><b>${label(p).label}</b><small>${p.days?`${num(p.days)} 天 · ${num(p.turns)} 轮`:'暂无相处记录'}</small>${bdHistoric(p)?'<span class="bd-old">历史会话</span>':''}</span>
   ${ico('right',15)}</button>`).join('')||'<p class="bd-no">没有找到匹配的联系人</p>';
  select.innerHTML=`<option value="" disabled>${pool.length?'选择联系人查看详情':'未找到联系人'}</option>`+
   pool.map(p=>`<option value="${esc(p.ref)}">${bdHistoric(p)?'历史会话 · ':''}${esc(label(p).full)}${p.days?' · '+num(p.days)+' 天':' · 暂无记录'}</option>`).join('');
  select.disabled=!pool.length;
  for(const b of list.querySelectorAll('button'))b.onclick=()=>open(b.dataset.bdId);
  draw()
 }
 select.onchange=()=>open(select.value);
 $('#bd-help').onclick=bondHelp;
 $('#bd-find').oninput=e=>{state.q=e.target.value;listing()};
 for(const b of modes)b.onclick=()=>{state.mode=b.dataset.bdMode;draw()};
 for(const b of view.querySelectorAll('[data-bd-filter]'))b.onclick=()=>{state.filter=b.dataset.bdFilter;listing()};
 listing();
 if(listScroll)list.scrollTop=listScroll
}

function bondOverview(shown,chat,page,label,state,open,change){
 const axis=state.axis,current=shown.find(p=>p.ref===state.ref);
 const pages=Math.ceil(chat.length/bdPageSize),rows=Math.ceil(shown.length/2);
 const edges=[],nodes=[];
 // The two banks have independent rows. Every edge terminates at Tinglan.
 shown.forEach((p,n)=>{
  const right=n%2===1,size=right?Math.floor(shown.length/2):rows;
  const slot=Math.floor(n/2),y=(slot+.5)*1000/size,x=right?795:205;
  const active=p===current,value=p.known[axis]?num(p.scores[axis])+' 分':bdUnknown(p);
  const type=bdHistoric(p)?'<span class="bd-old">历史会话</span>':'';
  edges.push(`<path class="bd-edge${active?' chosen':''}" d="M500 500C${right?645:355} 500 ${right?620:380} ${y} ${x} ${y}" vector-effect="non-scaling-stroke"/>`);
  nodes.push(`<button class="bd-node bd-${right?'east':'west'} bd-lane-${size}-${slot}" data-bd-node="${esc(p.ref)}" aria-pressed="${active}"
    title="${esc(label(p).full)} · ${bdType(p)} · ${bondAxes[axis]} ${value}" aria-label="${esc(label(p).full)}，${bdType(p)}，${bondAxes[axis]} ${value}">
   <span class="bd-icon tint-${bdColor(p)}">${p.owner?ico('memory',20):esc(Array.from(label(p).name)[0])}</span>
   <span class="bd-node-copy"><b>${label(p).label}</b>${type}
   <span class="bd-score${p.known[axis]?'':' pending'}">${value}</span></span></button>`)
 });
 const pager=pages>1?`<div class="bd-pager"><button class="bd-arrow" data-bd-page="-1" aria-label="上一页联系人" ${!page?'disabled':''}>‹</button>
  <span>${page+1} / ${pages}</span><button class="bd-arrow" data-bd-page="1" aria-label="下一页联系人" ${page+1===pages?'disabled':''}>›</button></div>`:'';
 const axes=bondAxes.map((title,i)=>`<button data-bd-axis="${i}" class="tint-${i}" aria-pressed="${axis===i}">${title}</button>`).join('');
 const selected=current.known[axis]?`${bondAxes[axis]} ${num(current.scores[axis])} 分`:
  `${bondAxes[axis]}${bdReviewed(current)?'已回看，未发现变化':'证据不足'}`;
 const compare=shown.map(p=>`<button class="bd-gridline-row" data-bd-row="${esc(p.ref)}" aria-current="${p===current}" title="查看${esc(label(p).full)}的个人详情">
   <span class="bd-row-name"><b>${label(p).label}</b>${bdHistoric(p)?'<span class="bd-old">历史会话</span>':''}</span>
   ${bondAxes.map((name,i)=>`<span class="bd-cell tint-${i}${i===axis?' chosen':''}" aria-label="${name} ${p.known[i]?num(p.scores[i])+' 分':bdUnknown(p)}">${
    p.known[i]?`<b>${num(p.scores[i])}</b><svg class="bd-track" width="100%" height="4" aria-hidden="true"><rect rx="2" width="${Number(p.scores[i])}%" height="4"/></svg>`:
     `<small>${bdReviewed(p)?'未变':'不足'}</small>`}</span>`).join('')}
   ${ico('right',15)}</button>`).join('');
 $('#bd-reader').innerHTML=`<section class="panel bd-card bd-atlas tint-${axis}">
  <div class="bd-atlas-head"><div><h2>听澜与 ${num(chat.length)} 位联系人</h2><small>${bdRosterCount(chat)}</small></div>
   <div class="bd-axes" role="group" aria-label="关系图指标">${axes}</div></div>
  <div id="bd-network" class="bd-size-${rows}" role="group" aria-label="听澜的${bondAxes[axis]}关系图，本页 ${shown.length} 位联系人">
   <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" class="bd-water" aria-hidden="true">
    <path d="M0 790Q180 710 387 870T1000 740V1000H0Z" fill="#97d0c4" opacity=".18"/>
    <path d="M0 919Q145 774 400 920T1000 820V1000H0Z" fill="#76b5b0" opacity=".16"/>
    <path d="M0 832Q180 730 387 890T1000 755" fill="none" stroke="#fff" stroke-width="1.5" vector-effect="non-scaling-stroke"/>
    ${edges.join('')}</svg>
   <div class="bd-core"><span>澜</span><b>听澜</b></div>
   ${nodes.join('')}</div>
  <div class="bd-key"><span>连线表示有确认往来，位置与亲疏无关。</span>${pager}</div>
  <div id="bd-selected"><div><h3>${esc(label(current).full)} <span class="${bdHistoric(current)?'bd-old':'bd-kind'}">${bdType(current)}</span></h3>
   <p><span>${num(current.days)} 天 · ${num(current.turns)} 轮私信</span><span>${selected}</span></p></div>
   <button id="bd-open">查看详情 ${ico('right',15)}</button></div>
 </section><section class="panel bd-card bd-table"><div class="bar"><h2>五维对照</h2><small>${pages>1?'本页 '+shown.length+' 位 · ':''}选一行查看详情</small></div>
  <div id="bd-compare"><div class="bd-gridline-row bd-columns"><span>联系人</span>${bondAxes.map((title,i)=>`<span class="tint-${i}${i===axis?' chosen':''}">${title}</span>`).join('')}</div>${compare}</div>
  <p class="bd-caption">“未变”表示已回看，未发现足以调整这项的变化。“不足”表示证据不足。两者均保留中性起点，不代表冷淡。</p>
 </section>`;
 for(const b of view.querySelectorAll('[data-bd-axis]'))b.onclick=()=>change(state.ref,Number(b.dataset.bdAxis),'[data-bd-axis]');
 for(const b of view.querySelectorAll('[data-bd-node]'))b.onclick=()=>change(b.dataset.bdNode,axis,'[data-bd-node]');
 for(const b of view.querySelectorAll('[data-bd-row]'))b.onclick=()=>open(b.dataset.bdRow);
 for(const b of view.querySelectorAll('[data-bd-page]'))b.onclick=()=>{
  const next=page+Number(b.dataset.bdPage);
  change(chat[next*bdPageSize].ref,axis,`[data-bd-page="${next===0?1:next===pages-1?-1:b.dataset.bdPage}"]`)
 };
 $('#bd-open').onclick=()=>open(current.ref)
}

function bondPerson(p,name){
 const state=bondState;
 const dates=p.days?`<time>首次记录 ${esc(p.first)}</time><time>最近往来 ${esc(p.last)}</time>`:'暂无确认送达的私信';
 const counts=p.turns?`<div class="bd-counts"><span><strong>${num(p.days)}</strong> 天往来</span><span><strong>${num(p.turns)}</strong> 轮私信</span><span><strong>${num(p.signals)}</strong> 轮有感受记录</span></div>`:'';
 $('#bd-reader').innerHTML=`<section class="bd-banner"><svg viewBox="0 0 800 170" preserveAspectRatio="none" class="bd-surf" aria-hidden="true">
 <circle cx="654" cy="95" r="78" fill="#fff3c8"/><path d="M0 156Q170 171 320 132T590 98Q708 124 800 70V170H0Z" fill="#b2dace"/>
 <path d="M0 167Q190 114 360 154T660 127Q745 100 800 122V170H0Z" fill="#87c2b7"/>
 <path d="M350 168Q530 127 680 157T800 143V170H350Z" fill="#529b98"/>
 <path d="M535 65q7-7 14 0 4-11 17-12M505 44q6-6 11-1 4-9 14-7" fill="none" stroke="#57958b" stroke-width="2" stroke-linecap="round"/></svg>
 <div class="bd-copy"><div><h2>${esc(name)}</h2><span>${bdType(p)}</span></div><div class="bd-dates">${dates}</div>${counts}</div>
 </section>`+(p.turns?`<section class="panel bd-card">
 <div class="bar"><h2>听澜的相处感受</h2><small>选择指标查看记录</small></div>
 <div id="bd-metrics" role="group" aria-label="选择要查看的关系维度"></div>
 ${bdReview(p)}
 <p class="bd-caption">分数仅反映听澜的感受。标为起点的 50 分表示尚无可计入的变化，不代表冷淡。</p>
 </section><section class="panel bd-card bd-chart"><div class="bar"><h2 id="bd-heading"></h2>
 <button class="link" id="bd-history">逐日明细 ${ico('right',14)}</button></div>
 <div id="bd-trend"></div><div id="bd-point" aria-live="polite"></div></section>`:
 `<section class="panel">${zero('还没有相处记录','双方有了确认送达的私信后，这里会显示五项关系记录。')}</section>`);
 if(!p.turns)return;
 const latest=p.history.at(-1);
 $('#bd-metrics').innerHTML=bondAxes.map((title,i)=>{
  const known=p.known[i],value=p.scores[i],status=known?i===3?'相处积累':'已有记录':bdUnknown(p);
  const delta=latest.change[i];
  return `<button class="bd-metric tint-${i}${known?'':' pending'}" data-bd-axis="${i}" aria-pressed="${i===state.axis}">
   <span>${title}</span><b>${num(value)}${!known?'<em>起点</em>':delta?`<em>${bdDelta(delta)}</em>`:''}</b>
   <svg class="bd-track" width="100%" height="5" aria-hidden="true">${known?`<rect rx="2.5" width="${Number(value)}%" height="5"/>`:''}</svg><small>${status}</small></button>`;
 }).join('');
 function update(){
  for(const b of view.querySelectorAll('[data-bd-axis]'))b.setAttribute('aria-pressed',String(Number(b.dataset.bdAxis)===state.axis));
  $('#bd-heading').textContent=bondAxes[state.axis]+(p.days>1&&p.known[state.axis]?'变化':'记录');
  bondTrend(p,state)
 }
 for(const b of view.querySelectorAll('[data-bd-axis]'))b.onclick=()=>{state.axis=Number(b.dataset.bdAxis);update()};
 $('#bd-history').onclick=()=>bondLog(p,name);
 update();
}

function bondTrend(p,state){
 const i=state.axis,rows=p.history,host=$('#bd-trend'),selected=rows.findIndex(x=>x.day===state.date);
 let idx=selected>=0?selected:rows.length-1;
 const color=bondTone[i],known=p.known[i],lineVisible=known&&rows.length>1;
 const reason=bdReviewed(p)?'已回看，未发现足以调整这一项的变化。':'证据不足，暂时保留中性起点。';
 const description=known?bondDescription[i]:reason;
 host.innerHTML=`<div class="bd-subtitle">${description}${rows.length===1?' 目前仅有一天记录，暂未形成趋势。':''}</div>`;
 let plot,points,bottom;
 if(lineVisible){
  const values=rows.map(t=>t.scores[i]),min=Math.min(...values),max=Math.max(...values);
  const step=[1,2,5,10,20,25].find(n=>(max-min)/n<=5);
  const low=Math.max(0,Math.floor((min-1)/step)*step);
  const high=Math.min(100,Math.max(low+4,Math.ceil((max+1)/step)*step));
  const floor=Math.min(low,high-4);
  const first=Date.parse(rows[0].day),span=Date.parse(rows.at(-1).day)-first;
  const width=host.clientWidth<480?350:610,pad=37;
  bottom=146;
  const y=value=>bottom-(value-floor)*(bottom-15)/(high-floor);
  const x=t=>span?pad+(width-pad-18)*(Date.parse(t.day)-first)/span:width/2;
  points=rows.map(t=>[x(t),y(t.scores[i])]);
  const line='M'+points.map(a=>a.join(' ')).join(' L');
  const dates=[0,Math.floor((rows.length-1)/2),rows.length-1];
  const axisLabels=[...new Set(dates)].filter(n=>n===0||n===rows.length-1||Math.min(x(rows[n])-x(rows[0]),x(rows.at(-1))-x(rows[n]))>120);
  let grid='';
  for(let v=floor;v<=high;v+=step)grid+=`<text x="28" y="${y(v)+5}" text-anchor="end">${v}</text><path d="M${pad} ${y(v)}H${width-18}" class="bd-gridline"/>`;
  const area=`<path d="${line}L${x(rows.at(-1))} ${bottom}H${pad}Z" fill="url(#bd-fade)"/>`;
  const circles=points.map(([cx,cy],k)=>`<circle cx="${cx}" cy="${cy}" r="${rows.length>65?1.8:3.6}" fill="${color}" stroke="white" stroke-width="1.4"><title>${esc(rows[k].day)} · ${num(rows[k].scores[i])} 分</title></circle>`).join('');
  host.insertAdjacentHTML('beforeend',`<svg id="bd-plot" viewBox="0 0 ${width} 185" role="slider" tabindex="0" aria-label="选择${bondAxes[i]}记录日期" aria-valuemin="1" aria-valuemax="${rows.length}">
   <defs><linearGradient id="bd-fade" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".21"/><stop offset="1" stop-color="${color}" stop-opacity=".015"/></linearGradient></defs>
   ${grid}${area}<path d="${line}" stroke="${color}" stroke-width="2.7" stroke-linejoin="round" fill="none"/>${circles}
   ${axisLabels.map(n=>`<text x="${x(rows[n])}" text-anchor="${n===0?'start':n===rows.length-1?'end':'middle'}" y="174">${bdDate(rows[n].day)}</text>`).join('')}
   <path id="bd-cursor" d="" stroke="${color}" stroke-dasharray="3 3" opacity=".7"/>
   <circle id="bd-ball" r="5.7" stroke="#fff" stroke-width="2" fill="${color}"/></svg>`);
  plot=$('#bd-plot');
  plot.onclick=pick;
  plot.onpointermove=e=>{if(e.pointerType==='mouse')pick(e)};
  plot.onkeydown=e=>{
   const keys={ArrowLeft:idx-1,ArrowRight:idx+1,ArrowDown:idx-1,ArrowUp:idx+1,Home:0,End:rows.length-1};
   if(Object.hasOwn(keys,e.key)){e.preventDefault();show(keys[e.key])}
  }
 }
 function show(n){
  idx=Math.max(0,Math.min(rows.length-1,n));const row=rows[idx];state.date=row.day;
  const change=row.change[i],step=row.step[i];
  if(plot){
   const [cx,cy]=points[idx];
   plot.setAttribute('aria-valuenow',idx+1);
   plot.setAttribute('aria-valuetext',row.day+'，'+num(row.scores[i])+' 分');
   $('#bd-cursor').setAttribute('d','M'+cx+' '+cy+' V'+bottom);
   $('#bd-ball').setAttribute('cx',cx);$('#bd-ball').setAttribute('cy',cy)
  }
  const reasons=bdReasons(p,row);
  let info=i===3?`累计相处 ${num(idx+1)} 天`:'当天没有新的主观变化';
  if(step)info=(i===3?info+'，':'')+'听澜记录的变化 '+bdDelta(step);
  const score=known?`${num(row.scores[i])} 分 <em>${change?bdDelta(change):'持平'}</em>`:'起点 50 分';
  const point=$('#bd-point');
  const prev=`<button class="bd-arrow" id="bd-prev" ${idx===0?'disabled':''} aria-label="前一条记录">‹</button>`;
  const next=`<button class="bd-arrow" id="bd-next" ${idx===rows.length-1?'disabled':''} aria-label="后一条记录">›</button>`;
  point.innerHTML=`<div class="bd-point-head">${rows.length>1?prev:''}
    <span>${esc(row.day)} · ${num(row.count)} 轮</span><strong>${score}</strong>${rows.length>1?next:''}</div>
    ${known?`<p>${esc(info)}</p>`:''}${step&&reasons.length?`<p class="bd-thought">${esc(reasons.join(' / '))}</p>`:''}`;
  if(rows.length>1){
   $('#bd-prev').onclick=()=>{show(idx-1);$(idx?'#bd-prev':'#bd-next').focus()};
   $('#bd-next').onclick=()=>{show(idx+1);$(idx===rows.length-1?'#bd-prev':'#bd-next').focus()}
  }
 }
 function pick(event){
  const pos=new DOMPoint(event.clientX,event.clientY).matrixTransform(plot.getScreenCTM().inverse()).x;
  const nearest=points.reduce((best,a,n)=>Math.abs(a[0]-pos)<Math.abs(points[best][0]-pos)?n:best,0);
  if(nearest!==idx)show(nearest)
 }
 show(idx)
}

function bondLog(p,name){
 const rows=p.history.slice().reverse().map(t=>{
  const changed=t.step.map((v,i)=>v?bondAxes[i]+bdDelta(v):'').filter(Boolean);
  const text=[...changed,...bdReasons(p,t)].join(' · ');
  return `<li><div class="bd-logline"><time>${esc(t.day)}<small>${num(t.count)} 轮</small></time>${t.scores.map((v,i)=>
   `<span>${num(v)}<small>${!p.known[i]?'起点':t.change[i]?bdDelta(t.change[i]):'—'}</small></span>`).join('')}</div>${text?`<p>${esc(text)}</p>`:''}</li>`
 }).join('');
 $('#inside').innerHTML=`<div class="bd-log"><small>北京时间 · 最近的记录在前</small><h2 id="detail-title">${esc(name)}的逐日记录</h2>
 <p>上方是当天分数，下方是相对上一次记录的变化。起点表示尚无可计入的感受变化。</p>
 <div class="bd-logline bd-keys"><span>往来日期</span>${bondAxes.map(k=>`<span>${k.slice(0,2)}</span>`).join('')}</div><ol>${rows}</ol></div>`;
 dialog.showModal();dialog.scrollTop=0
}
function bondHelp(){
 $('#inside').innerHTML=`<div class="bd-log"><small>QQ 私信关系</small><h2 id="detail-title">分数怎么变化</h2>
 <p>每个 QQ 账号独立记录。分数只表示听澜的感受，不影响身份、权限或她何时联系谁。</p>
 <dl><dt>关系图</dt><dd>只显示有确认记录的联系人，连线都从听澜出发。历史会话已不在当前好友名单中。若名单未能同步，页面只标记本地记录。</dd>
 <dt>相处天数</dt><dd>收到对方私信并确认回复已送达，记作一轮。熟悉度的基础值为 100 × 天数 ÷（天数 + 10），四舍五入。同一天无论聊多少轮，只累计一天。</dd>
 <dt>相处感受</dt><dd>好感度、信任度、亲密度和安全感从中性起点 50 开始。有依据的变化会记入分数。每次每项最多增减 2 分，每天每项主观净变化最多增减 4 分，最终显示在 0 到 100 分之间。安静一段时间不会扣分。</dd>
 <dt>历史回溯</dt><dd>只回看截止时刻前仍保留、已确认送达的私信，首次记录不一定是初次相识。一件事可以涉及多轮私信。纯数字、成对重复的时间文本、敏感内容和无法确认归属的消息不参与感受估算。时间为北京时间。“回看未变”表示已回看但没有发现足以调分的变化。“证据不足”表示缺少评分依据。中性起点不代表冷淡。</dd>
 <dt>范围与隐私</dt><dd>群聊、鱼世界、定时唤醒和未确认送达的消息均不计入。同名联系人分别记录。页面不展示私信原文或 QQ 号。其他好友只展示汇总，具体原因只在爸爸自己的页面展示。</dd></dl>
 </div>`;
 dialog.showModal();dialog.scrollTop=0
}
