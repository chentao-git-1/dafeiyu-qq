'use strict';
const $=s=>document.querySelector(s);
const remoteRoom=location.protocol==='https:'&&location.pathname==='/room/';
const pages={home:['此刻的听澜','此刻的听澜','M3 10 12 3l9 7v10h-6v-7H9v7H3z'],
 wishes:['我的愿望','我的愿望','M10 3c0 5 2 7 7 8-5 1-7 3-7 9-1-6-3-8-8-9 5-1 7-3 8-8ZM19 2v5m-2.5-2.5h5M19 16v6m-3-3h6'],
 growth:['性格成长','性格成长','M12 21v-8M4 5c5 0 8 2 8 8C7 13 4 10 4 5ZM20 3c-5 0-8 3-8 9 5-1 8-4 8-9ZM5 21h14'],
 timeline:['人生时间线','人生时间线','M5 3v2m0 4v6m0 4v2M3 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M3 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0M11 6h10m-10 4h6m-6 6h10m-10 4h6'],
 life:['生活手账','生活手账','M5 3h15v18H5zM9 3v18M3 8h3M3 15h3M13 8h4'],
 kitchen:['我的厨房','我的厨房','M3 10h18v6a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4v-6ZM1 13h2m18 0h2M4 7h16M9 7V5a3 3 0 0 1 6 0v2'],
 friends:['鱼友网络','鱼友网络','M3 13c4-9 12-9 15-3l4-3v10l-4-3C14 20 6 19 3 13ZM8 11v.2M10 6l1-3 5 4M10 18l2 3 3-4'],
 bonds:['私信关系','QQ 私信关系','M6 18l-3 3V6q0-2 2-2h14q2 0 2 2v10q0 2-2 2zM12 15l-4-4a2.4 2.4 0 0 1 4-3 2.4 2.4 0 0 1 4 3z'],
 album:['私人相册','私人相册','M3 4h18v16H3zM3 16l5-5 4 4 3-3 6 5M14 8a1.4 1.4 0 1 0 2.8 0 1.4 1.4 0 1 0-2.8 0'],
 memory:['记忆中心','记忆中心','M12 21S3 15 3 9a5 5 0 0 1 9-3 5 5 0 0 1 9 3c0 6-9 12-9 12Z'],
 health:['健康检查','健康检查','M2 12h5l3-8 4 16 3-8h5']};
const paths={refresh:'M4 11a8 8 0 1 1 2 7M4 5v6h6',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
 right:'m9 5 7 7-7 7',where:'M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0ZM10 10a2 2 0 1 1 4 0 2 2 0 1 1-4 0',
 star:'m12 3 3 6 7 1-5 5 1 6-6-3-6 3 1-6-5-5 7-1z',
 sun:'M12 1v3m0 16v3M1 12h3m16 0h3M4 4l2 2m12 12 2 2M4 20l2-2M18 6l2-2M7 12a5 5 0 1 0 10 0 5 5 0 1 0-10 0',
 pulse:pages.health[2],cloud:'M6 19h12a4 4 0 0 0 0-8 6 6 0 0 0-12-1 4.5 4.5 0 1 0 0 9Z',
 clock:'M12 7v5l4 2M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0', search:'M16 16l5 5M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0'};
const ico=(k,dim=20)=>'<svg class="ico" width="'+dim+'" height="'+dim+'" viewBox="0 0 24 24" aria-hidden="true"><path d="'+(paths[k]||pages[k][2])+'"/></svg>';
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const str=(t,alt='暂未记录')=>esc(t||alt);
const num=n=>Number.isFinite(n)?n.toLocaleString('zh-CN'):'—';
const small=t=>'<span class="tag">'+esc(t)+'</span>';
const mark=(k,txt)=>'<span class="mark">'+ico(k,17)+esc(txt)+'</span>';
const zero=(label,info)=>'<div class="empty">'+ico('life',28)+'<strong>'+esc(label)+'</strong><p>'+esc(info)+'</p></div>';
const go=(k,label)=>'<button class="link" data-go="'+k+'">'+esc(label)+' '+ico('right',15)+'</button>';
const topBar=(title,extra='')=>'<div class="bar"><h2>'+esc(title)+'</h2>'+extra+'</div>';
const asTime=t=>t?new Date(t*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false}):'—';
const relative=t=>t?t.slice(5).replace('-',' / '):'';
let active='home',subtab='',activeTag='',onlyStars=false,q='',data={},pins=new Set(),display=[],take=20,req=0,noticeTimer,closed=false;
const view=$('#view'),dialog=$('#detail');
let expiresAt=0,expiryTimer;
function expireRoom(){
 clearRoom();
 location.replace('./?expired=1&page='+active)
}
function checkExpiry(){
 if(closed||!expiresAt)return;
 clearTimeout(expiryTimer);
 const remaining=expiresAt-Date.now();
 if(remaining<=0)expireRoom();
 else expiryTimer=setTimeout(checkExpiry,Math.min(remaining,2147483647))
}
function resetExpiry(header){
 const seconds=header?.trim()?Number(header):1800;
 const ms=Number.isFinite(seconds*1000)?Math.max(0,seconds*1000):1800000;
 expiresAt=Date.now()+ms;
 checkExpiry()
}
function clearRoom(){
 closed=true;++req;clearTimeout(noticeTimer);
 clearTimeout(expiryTimer);expiresAt=0;
 pondResize?.disconnect();pondResize=null;pondState=null;bondState=null;
 if(dialog.open)dialog.close();
 view.replaceChildren();dialog.querySelector('#inside').replaceChildren();
 data={};display=[];pins.clear();q=activeTag=subtab='';
 document.title='听澜手记';
 document.body.replaceChildren()
}
function notice(t){clearTimeout(noticeTimer);$('#notice').textContent=t;$('#notice').hidden=false;noticeTimer=setTimeout(()=>$('#notice').hidden=true,3600)}
function renderNav(){
 $('#sections').innerHTML=Object.entries(pages).map(([k,a])=>'<button aria-current="'+(k===active?'page':'false')+'" data-go="'+k+'">'+ico(k)+esc(a[0])+'</button>').join('');
 $('#headline').textContent=pages[active][1];document.title=pages[active][1]+' · 听澜手记';
 $('#refresh').innerHTML=ico('refresh',17)+'刷新';
 $('#privacy').innerHTML=ico('lock',15)+(remoteRoom?'已登录 · 私人手记':'仅你可见 · 私人连接');
 $('#exit').textContent=remoteRoom?'退出登录':'关闭私人连接';
 $('#date').textContent=new Date().toLocaleDateString('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'long',day:'numeric',weekday:'long'});
}
async function api(path,value){
 const opts={credentials:'same-origin',mode:'same-origin',cache:'no-store'};
 if(value!==undefined){opts.method='POST';opts.headers={'Content-Type':'application/json'};opts.body=JSON.stringify(value)}
 if(remoteRoom&&path==='./close'){
  opts.redirect='error';
  if(AbortSignal.timeout)opts.signal=AbortSignal.timeout(15000)
 }
 const r=await fetch(path,opts);
 if(remoteRoom&&r.status===401&&!closed)expireRoom();
 if(!r.ok)throw new Error(String(r.status));
 if(remoteRoom&&path==='./close')return null;
 if(remoteRoom&&!closed)resetExpiry(r.headers.get('X-Tinglan-Expires'));
 return r.status===204?null:r.json()
}
async function navigate(k,tab='',refresh=false){
 if(closed||!Object.hasOwn(pages,k))return;
 if(active==='friends'&&k!=='friends'){pondResize?.disconnect();pondState=null}
 if(active==='bonds'&&k!=='bonds')bondState=null;
 const token=++req;active=k;
 if(remoteRoom)history.replaceState(null,'','./?page='+k);
 if(!refresh){subtab=tab;activeTag='';onlyStars=false;q='';take=20;window.scrollTo(0,0)}
 renderNav();$('#refresh').disabled=true;$('#updated').textContent='读取中';
 if(!refresh)view.innerHTML='<div class="loading">正在翻到这一页…</div>';
 try{
  const result=await api('./api/'+(['wishes','timeline'].includes(k)?'life':k));
  if(k==='timeline'&&token===req&&!closed){
   try{result.gallery=(await api('./api/album')).photos}
   catch{if(closed||token!==req)return;result.galleryUnavailable=true}
  }
  if(token!==req)return;data=result;pins=new Set(result.pinned||[]);
  $('#updated').textContent='更新于 '+asTime(Date.now()/1000);
  if(k==='home')home();else if(k==='health')health();else if(k==='friends')fishNetwork(refresh);else if(k==='bonds')bondPage(refresh);else if(k==='kitchen')kitchenPage();else if(k==='wishes'||k==='timeline')journalView();else section();
 }catch(err){
  if(token!==req)return;
  $('#updated').textContent='未连接';
  view.innerHTML=zero('这次没能读到手记',err.message==='403'?(remoteRoom?'当前登录没有访问权限。':'请从电脑上的“打开听澜手记”重新进入。'):'请检查服务器连接，稍后点右上角刷新。')
 }finally{if(token===req)$('#refresh').disabled=false}
}
const art='<svg class="coast" viewBox="0 0 1100 300" preserveAspectRatio="none" aria-hidden="true">'+
 '<circle cx="881" cy="112" r="76" fill="#ffdf9a"/><path d="M400 200q80-48 155-43t155-41q70-32 131 25t115-34q60-44 144-15v210H350" fill="#afd8cf"/>'+
 '<path d="M710 196q96-65 184-31t147-44l59-18v210H540" fill="#84bab3"/>'+
 '<path d="M0 228C217 246 478 193 692 185S899 237 1100 170V300H0" fill="#6fafa9"/>'+
 '<path d="M0 249Q130 252 383 218T780 245T1100 209V300H0" fill="#509896"/>'+
 '<path d="M0 280Q164 248 480 265T1100 249V300H0" fill="#347e80"/>'+
 '<g stroke="#ecffed" opacity=".72" stroke-width="2" fill="none"><path d="m388 229 52-4m100 21 71-2m390-31 55-8M65 278l74-6m161-22 37 3m132-45 20-2m172 66 83 3m201 2 55-5"/></g>'+
 '<g transform="translate(608 126)"><path fill="#f8f4df" d="M7 41h112L99 60H24zM67 39V-19L18 39z"/><path fill="#e98b62" d="M72 39V-6L108 39z"/></g>'+
 '<g stroke="#438983" stroke-width="3.5" stroke-linecap="round" fill="none"><path d="M507 70q13-2 20 9 8-14 23-14m24 27q9-3 16 6 6-11 18-11m64-37q12-1 21 9 6-14 21-15"/></g></svg>';
function lineChart(m){
 const now=Date.now()/1000,min=now-24*3600,pts=(m.points||[]).filter(r=>r[0]>=min);
 if(!pts.length)return zero('最近一天还没有情绪变化','新的心情出现后，曲线会在这里更新。');
 const list=[...pts,[now,m.current,m.tone]];
 const lo=Math.max(0,Math.min(42,Math.floor(Math.min(...list.map(p=>p[1]))-6))),hi=Math.min(100,Math.max(58,Math.ceil(Math.max(...list.map(p=>p[1]))+5)));
 const px=x=>Math.round(28+Math.min(1,Math.max(0,(x-min)/86400))*599);
 const py=y=>Math.round(9+120*(hi-y)/(hi-lo));
 let line=list.map(([t,y],i)=>(i?'L':'M')+px(t)+' '+py(y)).join(' ');
 let html='<svg viewBox="0 0 640 167" class="graph" role="img" aria-label="过去二十四小时心情趋势"><defs><linearGradient id="fill" x2="0" y2="1"><stop stop-color="#76c8b8" stop-opacity=".46"/><stop offset="1" stop-color="#76c8b8" stop-opacity=".01"/></linearGradient></defs>';
 for(const a of [hi,50,lo])html+='<text x="2" y="'+(py(a)+4)+'">'+a+'</text><path class="grid" d="M28 '+py(a)+'h599"/>';
 html+='<path d="'+line+'L627 133 L'+px(list[0][0])+' 133 Z" fill="url(#fill)"/><path d="'+line+'" fill="none" stroke="#278c80" stroke-width="3.1" stroke-linejoin="round"/>';
 html+=list.map(([t,v,tone],i)=>'<circle cx="'+px(t)+'" cy="'+py(v)+'" r="'+(i===list.length-1?5:2.6)+'" data-mood="'+esc(asTime(t)+' · '+tone+'  '+v)+'" fill="'+(i===list.length-1?'#ee885a':'#32978c')+'"><title>'+esc(asTime(t)+' '+tone+' '+v)+'</title></circle>').join('');
 for(let n=0;n<=4;n++)html+='<text x="'+px(min+n*21600)+'" text-anchor="'+(n===0?'start':n===4?'end':'middle')+'" y="157">'+(n===4?'此刻':asTime(min+n*21600))+'</text>';
 return html+'</svg>'
}
function avatarUrl(){
 const slot=data.avatar?.slot;
 return './photo/cover'+(Number.isInteger(slot)&&slot>=1&&slot<=96?'?v='+slot:'')
}
function home(){
 const {world:w,mood:m,notes,activity,plans}=data;
 const timed=(w.activity||[]).filter(r=>r.name),doing=timed.map(r=>r.name).join('、');
 const stats=[['memory','私人记忆',data.memories,'memory'],['growth','成长经历',data.growth,'growth'],['album','留存照片',data.photos,'album'],['life','性格倾向',data.up,'growth']];
 let headline=doing||w.where||'等下一次近况';
 let planRows=plans.map(p=>({title:p.title,date:p.due,label:'鱼世界日程',detail:'按计划，待实际发生'})).concat(notes.map(s=>({...s,date:s.due||s.date,label:s.state==='已约定'?'已约定':s.label,detail:s.text}))).slice(0,4);
 const portrait=data.avatar, label=portrait?.title?(portrait.chosen?'自选':'初始')+' · '+portrait.title:'听澜';
 const hint=portrait?.chosen?'听澜于 '+portrait.at+' 自己选的手记头像':'手记的初始头像';
 view.innerHTML='<section class="hero">'+art+'<div class="hero-copy"><div class="hero-row"><span class="live">'+(w.at?'实时近况':'上次状态')+'</span>'+mark(w.sky==='晴'?'sun':'cloud',[w.sky,Number.isFinite(w.temp)?w.temp+'°C':''].filter(Boolean).join(' ')||'天气未同步')+'</div><h2>'+esc(headline)+'</h2><p>'+mark('where',w.where||'位置未同步')+'</p><p class="hero-tail">'+esc((w.at?'观察于 '+w.at:'上次心跳 '+(data.heartbeat||'未记录'))+' · 北京时间')+'</p></div><figure class="portrait"><img id="hero-avatar" src="'+avatarUrl()+'" alt="听澜的 Q 版头像"><figcaption title="'+esc(hint)+'">'+esc(label)+'</figcaption></figure></section>'+
 '<div class="strip">'+[['身上穿着',w.outfit||w.look],['身体状态',w.body],['鱼世界余额',Number.isFinite(w.money)?num(w.money)+' 贝':'']].map(([k,v])=>'<div><span>'+k+'</span><strong title="'+esc(v)+'">'+str(v,'暂未同步')+'</strong></div>').join('')+'</div>'+
 '<div class="two"><section class="panel mood">'+topBar('心情潮汐','<span class="muted">过去 24 小时</span>')+'<div class="points"><b>'+num(m.current)+'</b>'+small(m.tone)+'<span class="muted" id="mood-read">50 为日常基准</span></div>'+lineChart(m)+'</section>'+
 '<section class="panel">'+topBar('她的打算',go('wishes','看愿望'))+(planRows.length?'<ul class="plans">'+planRows.map(row=>'<li><div><strong>'+esc(row.title)+'</strong><small>'+esc(row.label)+' · '+esc(relative(row.date))+'</small></div></li>').join('')+'</ul>':zero('留一页空白给她','等她有了想做的事，会自己写下来。'))+'</section></div>'+
 '<div class="stats">'+stats.map(([icon,k,v,to])=>'<button data-go="'+to+'" class="stat">'+ico(icon,22)+'<div><span>'+k+'</span><b>'+num(v)+'</b></div>'+ico('right',16)+'</button>').join('')+'</div>'+
 '<div class="two"><section class="panel">'+topBar('最近的成长',go('growth','看性格'))+'<div class="events">'+data.newest.map(x=>'<div><small>'+esc(relative(x.date))+'</small><b>'+esc(x.title)+'</b></div>').join('')+'</div></section><section class="panel">'+topBar('常做的事 · 天数',go('life','看收藏'))+bars(activity.slice(0,6))+'</section></div>';
 const past=(data.recent||[]).slice(0,3);
 const inner=[...(data.inner||[]),...notes.filter(s=>['thread','together','thought'].includes(s.kind))].sort((a,b)=>b.date.localeCompare(a.date)).slice(0,3);
 const log=rows=>'<div class="now-lines">'+rows.map(x=>'<div><small>'+esc(x.state==='已约定'?'已约定':x.label)+'　'+esc(relative(x.date))+'</small><strong>'+esc(x.title)+'</strong></div>').join('')+'</div>';
 if(past.length||inner.length)view.querySelector('.stats').insertAdjacentHTML('beforebegin',
  '<div class="two now-extra"><section class="panel">'+topBar('最近的经历',go('timeline','人生时间线'))+
  (past.length?log(past):'<p class="intro">暂无新的生活记录。</p>')+'</section><section class="panel">'+topBar('心里惦记的',go('life','翻开手账'))+
  (inner.length?log(inner):'<p class="intro">还没有新的牵挂和感受。</p>')+'</section></div>');
 view.querySelectorAll('[data-mood]').forEach(node=>node.addEventListener('pointerenter',()=>$('#mood-read').textContent=node.dataset.mood));
 $('#hero-avatar').addEventListener('error',e=>{e.target.parentElement.hidden=true})
}
function bars(rows){
 const max=Math.max(...rows.map(x=>x[1]),1);
 return '<div class="bars">'+rows.map(([k,v])=>'<div><span>'+esc(k)+'</span><progress max="'+max+'" value="'+Number(v)+'"></progress><b>'+num(v)+'</b></div>').join('')+'</div>'
}

const subpages={
 life:{pages:'她的手记',collection:'生活收藏',peers:'鱼友往来',interests:'兴趣与游戏'},
 memory:{memories:'长期记忆',highlights:'共同片段'},
 album:{photos:'留存照片',cards:'来自听澜'},
 growth:{angles:'情境与变化',traits:'生效倾向',themes:'正在形成',history:'成长经历',versions:'版本与更正',feelings:'感受与兴趣',network:'记忆网络',recalls:'私信回忆'}
};
const details={
 pages:'心愿、目标、共同计划、梦和惦记的事都由她自己写。点开一条可以查看依据和修订。',
 collection:'按实际经历整理鱼获、做过的菜、穿搭和到过的地方。犹豫和计划不会计成经历。',
 peers:'这里记下有确切记录的鱼友往来。点击查看最近一次互动。',
 memories:'可按日期、关键词或类别查找。星标仅供你整理，纠正或遗忘仍由你在私信中明确提出。',
 highlights:'只取你们已确认的私信片段。星标不会改变听澜的记忆或聊天方式。',
 photos:'点开照片查看留存版本。想让她再发一张，可以在私信里告诉她日期和画面。',
 cards:'她成功寄出的信、明信片和小礼物，都会在这里留下一份文字。',
 traits:'点开看它在什么情况下生效，以及哪些经历让她有了这样的变化。',
 history:'按经历发生时间倒序排列。全局成长和你们的私人关系分别标记。'
};
// All joins are local to one authenticated response. Topic overlap never counts as a new receipt.
const growthItem=ref=>data.history.find(row=>row.ref===ref)||data.traits.find(row=>row.ref===ref)||data.knowledge?.[ref]||data.recallDetails?.[ref];
const growthTags=(t,extra='')=>'<div class="caption">'+small(t.label)+(t.area?small(t.area):'')+extra+'</div>';
function relatedButton(ref,title,subtitle){
 return '<button type="button" class="gl-related" data-growth-ref="'+esc(ref)+'"><span><small>'+esc(subtitle)+'</small><strong>'+esc(title)+'</strong></span>'+ico('right',16)+'</button>'
}
function sourceRows(refs){
 return refs.map(ref=>growthItem(ref)).filter(Boolean).map(row=>relatedButton(row.ref,row.title,
   [row.date,row.tag||row.label,row.state,row.feelings].filter(Boolean).join(' · '))).join('')
}
function topicMap(tabs){
 const all=[...new Set([...data.themes.map(x=>x.topic),...Object.keys(data.topics||{})])];
 if(!all.length){view.innerHTML=tabs+zero('关联还在整理','这时仍可以查看生效倾向和完整经历。');return}
 const first=data.themes.find(t=>t.supports.length&&data.topics[t.topic])?.topic||data.themes[0]?.topic||all[0];
 const title=all.includes(data._topic)?data._topic:first;
 const themes=data.themes.filter(x=>x.topic===title);
 const related=data.topics[title]||{};
 const history=themes.flatMap(x=>x.refs).map(growthItem).filter(Boolean);
 const observed=history.filter(r=>r.feelings||r.reflection||r.ideas);
 const activeTraits=data.traits.filter(x=>[...x.sources,...(x.counter||[])].some(r=>history.includes(growthItem(r.ref))));
 const local=history.filter(x=>x.label==='私人关系');
 const self=history.filter(x=>x.label==='全局成长');
 const sources=[
  ['对话',related['对话']||[]],['记忆',related['记忆']||[]],['经历',self],['感受',observed],
  ['性格',activeTraits],['相处',local],['认知',related['认知']||[]],['影像',related['影像']||[]]
 ];
 let pick=data._pick;
 if(!sources[pick]?.[1].length)pick=[2,5,4,3,6,0,1,7].find(i=>sources[i][1].length)??0;
 const [kind,items]=sources[pick];
 const places=[[207,32],[315,75],[365,165],[315,255],[207,298],[99,255],[49,165],[99,75]];
 const links=places.map(([x,y],i)=>'<path class="'+(i===pick?'focus':sources[i][1].length?'exists':'')+'" d="M207 165 Q'+(207+(x-207)*.55-(y-165)*.12)+' '+(165+(y-165)*.55+(x-207)*.12)+' '+x+' '+y+'"/>').join('');
 const buttons=places.map(([x,y],i)=>{
  const [label,rows]=sources[i],ok=!!rows.length;
  return '<g class="gl-node '+(i===pick?'active':!ok?'vacant':'')+'" transform="translate('+x+' '+y+')" role="button" aria-label="'+label+' '+rows.length+' 条" aria-pressed="'+(i===pick)+'" tabindex="'+(ok?'0':'-1')+'" '+(ok?'data-branch="'+i+'"':'aria-disabled="true"')+'><rect x="-43" y="-28" width="86" height="56" rx="21"/><text y="-4">'+label+'</text><text y="16">'+num(rows.length)+'</text></g>'
 }).join('');
 const svg='<svg class="gl-map" role="group" aria-label="'+esc(title)+'的记忆关联" viewBox="0 0 414 330"><g class="gl-edges">'+links+'</g><circle cx="207" cy="165" r="65" class="gl-glow"/><circle cx="207" cy="165" r="54" class="gl-hub"/><text x="207" y="162" class="gl-title">'+esc(title)+'</text><text x="207" y="183" class="gl-label">同一主题</text>'+buttons+'</svg>';
 const scope=themes.map(x=>'<span>'+esc(x.label)+' · '+num(x.days)+' 天</span>').join('');
 const descriptions=['仅显示已送达、通过隐私检查的对话日期。可展示的共同片段能打开原话。','只关联当前可见、未合并的长期记忆。','可查到发生时间、完成情况和当时的来源。','有记录的感受和作品反思。它们描述的是当时。','只有被正式引用的经历才能连到生效倾向。','只有你和听澜之间的事会出现在这里。','最新版本附带适用条件。如有更正，点开可看以前的版本。','根据作品要求或看过的画面查找。创作要求不能证明照片内容。'];
 const rows=items.slice(0,data._show||8).map(row=>{
  if(!Array.isArray(row))return relatedButton(row.ref,row.title,[row.date,row.tag||row.label,row.state].filter(Boolean).join(' · '));
  const [ref,date]=row,entry=data.knowledge?.[ref];
  if(kind==='对话'&&!data.excerpts?.includes(ref))return '<div class="gl-date"><time>'+esc(date)+'</time><small>仅日期</small></div>';
  if(entry)return relatedButton(ref,entry.title,entry.label+' · '+date);
  return relatedButton(ref,kind==='影像'?'查看相关照片':kind==='记忆'?'查看当时的记忆':'查看共同片段',date+' · '+kind+'线索')
 }).join('');
 view.innerHTML=tabs+'<section class="panel gl-board"><div class="bar"><h2>记忆网络</h2><label>话题 <select id="gl-topic" aria-label="切换记忆话题">'+all.map(x=>'<option '+(x===title?'selected':'')+'>'+esc(x)+'</option>').join('')+'</select></label></div>'+
 '<div class="gl-split"><div><div class="gl-pills">'+scope+'</div>'+svg+'<p class="gl-help">点亮的节点可以打开。同一话题下的记录可能来自不同的时间和场景。</p></div>'+
 '<section class="gl-evidence"><h3>'+esc(title)+' · '+kind+' <small>'+num(items.length)+' 条</small></h3><p>'+descriptions[pick]+'</p><div class="gl-list">'+rows+
 (items.length>(data._show||8)?'<button class="link" id="gl-more">再看一些 '+ico('right',14)+'</button>':'')+'</div></section></div></section>'+
 '<section class="panel">'+topBar('你们聊天时，她怎样接话')+'<p class="gl-help">从她已送达的回复里，比较每种场合和平时有哪些差别。同一句可有多种特点，实际怎么说仍由她决定。</p><div class="gl-rhythm">'+
 Object.entries(data.styles||{}).map(([mode,row])=>'<div><strong>'+esc(mode)+'</strong><span>'+esc((row.features||Object.keys(row.ways)).slice(0,2).join('、')||'暂未看出明显差别')+'</span><small>'+num(row.days)+' 天 · '+num(row.samples)+' 个样本</small></div>').join('')+'</div></section>';
 $('#gl-topic').onchange=e=>{data._topic=e.target.value;data._pick=null;data._show=8;section();$('#gl-topic').focus({preventScroll:true})};
 function choose(i){data._pick=i;data._show=8;section();view.querySelector('[data-branch="'+i+'"]')?.focus({preventScroll:true})}
 view.querySelectorAll('[data-branch]').forEach(el=>{
  el.onclick=()=>choose(Number(el.dataset.branch));
  el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();choose(Number(el.dataset.branch))}}
 });
 if($('#gl-more'))$('#gl-more').onclick=()=>{const top=view.querySelector('.gl-list').scrollTop;data._show=(data._show||8)+12;section();view.querySelector('.gl-list').scrollTop=top}
}
function themeList(tabs){
 const topics=data.themes||[];
 view.innerHTML=tabs+'<p class="intro">同一天的同类尝试合为一次。阶段表示积累了多少独立经历，只有复核通过的倾向才会生效。</p><div class="gl-grid">'+
 topics.map((t,i)=>'<section class="panel gl-card">'+growthTags(t)+'<h3>'+esc(t.topic)+' <small>'+esc(t.stage)+'</small></h3>'+
 '<strong>'+num(t.cases)+' 次 · 跨 '+num(t.days)+' 个记录日</strong><p>'+esc(t.first)+' 至 '+esc(t.last)+'</p>'+
 '<p>生效依据 '+num(t.supports.length)+' 条　反例 '+num(t.contrasts.length)+' 条'+(t.pauses.length?'　想法变化 '+num(t.pauses.length)+' 条':'')+'</p>'+
 '<button class="link" data-growth-theme="'+i+'">查看经历 '+ico('right',15)+'</button></section>').join('')+'</div>';
 if(!topics.length)view.insertAdjacentHTML('beforeend',zero('还没有整理结果','原始记录仍在成长经历里。'))
}
function versionList(tabs){
 const edits=data.versions||[];
 view.innerHTML=tabs+'<p class="intro">全局性格和你们的相处方式各自保存版本。旧版只供回看，版本号也包含来源变化。</p>'+
 edits.map(x=>'<section class="panel gl-version">'+growthTags(x,x.active?small('当前生效'):'')+'<h3>第 '+num(x.rev)+' 版 · '+esc(x.action)+'</h3><small>'+esc(x.date)+'</small><p>'+esc(x.reason)+'</p>'+
 x.items.map(t=>'<details><summary>'+esc(t.title)+'</summary><p>'+esc(t.text)+'</p><p>她的分寸　'+esc(t.balance)+'</p><div class="gl-list">'+sourceRows(t.refs)+'</div>'+(t.counter?.length?'<h4>反向证据</h4>'+sourceRows(t.counter):'')+'</details>').join('')+'</section>').join('')+
 '<section class="panel gl-version">'+topBar('你们聊过的更正与进展','<small>'+num(data.updates.length)+' 件</small>')+'<p>按同一条记录的版本串联，条件和变更时间都会保留。</p>'+
 data.updates.map(x=>relatedButton(x.ref,x.title,x.date+' · '+x.label+' · '+num(x.earlier.length)+' 次更新')).join('')+'</section>'
}
function feelingList(tabs){
 const moments=data.moments.map(growthItem).filter(Boolean);
 const daily=new Map();
 for(const row of data.history){
  if(row.label!=='全局成长')continue;
  const date=row.date.slice(0,10);
  if(!daily.has(date))daily.set(date,{active:new Set(),feelings:new Set(),refs:[]});
  const d=daily.get(date);
  if(row.area==='兴趣创作'&&row.state==='已完成')d.active.add(row.topic);
  if(row.feelings)d.feelings.add(row.feelings);
  if(moments.includes(row))d.refs.push(row.ref)
 }
 const lines=Array.from(daily.entries()).filter(([,d])=>d.refs.length||d.active.size).map(([date,d])=>{
  const text=Array.from(d.active).join('、')||'无记录';
  const tones=Array.from(d.feelings).join('、')||'未记下感受';
  return '<details><summary><span class="gl-day"><strong>'+esc(date)+'</strong><span>'+esc(text)+'</span><em>'+esc(tones)+'</em></span></summary>'+
   d.refs.map(growthItem).map(x=>relatedButton(x.ref,x.feelings||x.reflection||x.title,[x.date.slice(11),x.tag,x.ideas].filter(Boolean).join(' · '))).join('')+
   (d.refs.length?'':'<p>这天有相关活动，未记录想法。</p>')+'</details>'
 }).join('');
 view.innerHTML=tabs+'<p class="intro">按记录日看她做过的事、当时的心情与后来想到的事。活动次数不能说明喜欢程度。</p>'+
 '<section class="panel gl-version">'+topBar('感受与兴趣轨迹','<small>北京时间</small>')+'<div class="gl-day gl-head"><span>记录日</span><span>兴趣相关活动</span><span>她记下的感受</span></div>'+lines+'</section>'+
 '<section class="panel gl-version">'+topBar('她回头再想时')+(data.reflections.length?data.reflections.map(x=>'<details><summary>'+esc(x.date)+'　'+esc(x.label)+' · '+esc(x.action)+'</summary>'+x.details.map(([k,v])=>'<p><b>'+esc(k)+'</b>　'+esc(v)+'</p>').join('')+sourceRows(x.refs)+'</details>').join(''):zero('暂无新回顾','只有她实际写下的回顾才会出现在这里。过往作品反思可以展开上面的日期查看。'))+'</section>'
}
function recallSource([ref,kind,cited,date,allowed]){
 const title=cited?'明确引用':'可供参考';
 const caption=[kind,date].filter(Boolean).join(' · ');
 const listed=ref?.startsWith('memory-')?data.excerpts?.includes(ref):Boolean(growthItem(ref)||/^[rp][0-9a-f]{20}$/.test(ref||''));
 if(allowed!==false&&listed)return relatedButton(ref,title,caption);
 return '<div class="gl-date"><span>'+esc(caption)+'</span><small>'+title+' · '+(date?'仅日期':'仅来源')+'</small></div>'
}
function recallList(tabs){
 const rows=data.recalls||[];
 view.innerHTML=tabs+'<p class="intro">这里只记录已送达的私信。候选表示当时可参考，明确引用表示回复指明了来源且对应内容确实发出。</p>'+
 (rows.length?'<section class="panel gl-version">'+topBar('最近的私信回忆')+rows.map(x=>'<details><summary>'+esc(x.date)+'　'+num(x.offered.length)+' 条候选 · '+num(x.used)+' 条明确引用</summary>'+
 x.offered.map(recallSource).join('')+'</details>').join('')+'</section>':
 zero('还没有可展示的回忆记录','从这次升级起，在实际引用或取到候选的私信送达后更新。不会倒推过去的聊天。'))
}
async function openGrowth(ref){
 if(closed||active!=='growth')return;
 const item=growthItem(ref);
 if(item){readDetail(item);return}
 if(!/^(?:[rp]|memory-)[0-9a-f]{20}$/.test(ref)){notice('这条记录只展示来源类别。');return}
 const token=req,page=ref.startsWith('p')?'album':'memory';
 try{
  const result=await api('./api/'+page);
  if(token!==req||closed)return;
  const row=[...result.photos||[],...result.memories||[],...result.highlights||[]].find(r=>r.ref===ref);
  if(!row){if(dialog.open)dialog.close();notice('这条线索没有可展示的内容，仅保留日期与来源。');return}
  readDetail(row,page==='album')
 }catch{if(!closed){if(dialog.open)dialog.close();notice('暂时读不到原记录。')}}
}
function themeDetail(i){
 const t=data.themes[i];if(!t)return;
 const rest=t.refs.filter(ref=>!t.supports.includes(ref)&&!t.contrasts.includes(ref)&&!t.pauses.includes(ref));
 $('#inside').innerHTML=growthTags(t)+'<h2 id="detail-title">'+esc(t.topic)+' · '+esc(t.stage)+'</h2>'+
 [['已经采用的依据',t.supports],['明确的反例',t.contrasts],['当时想换做法或放下',t.pauses],['其他观察',rest]].filter(([,refs])=>refs.length).map(([title,refs])=>'<h3>'+title+'</h3>'+sourceRows(refs)).join('');
 dialog.showModal();dialog.scrollTop=0
}

const goalKinds=new Set(['goal','wish','interest','explore','thought','together','thread']);
function pathLines(x){
 const p=x.path||{}, proof=p.receipt&&(data.receipts?.[p.receipt]||data.collection?.find(r=>r.ref===p.receipt));
 return [['方向',p.domain],['最初的缘由',p.why],['眼下在意',p.focus],['可选的几步',p.steps?.join('　/　')],
         ['她记下的进展',p.progress],['遇到的困难',p.setback],['换个办法',p.instead],['后来怎么想',p.change],
         ['想怎么分享',p.tell],['关联的经历',proof?[proof.date,proof.label,proof.title,proof.text].filter(Boolean).join(' · '):'']].filter(([,v])=>v)
}
function datedMoment(ts){
 const date=new Date((ts+28800)*1000);
 return Number.isFinite(date.getTime())?date.toISOString().slice(0,16).replace('T',' '):''
}
function chapters(){
 const rows=[];
 for(const page of data.pages){
  const edits=data.editions?.[page.ref]||[];
  const tag=goalKinds.has(page.kind)?'愿望与牵挂':'生活手账';
  for(const ed of edits.length?edits:[page]){
   rows.push({...ed,ref:page.ref,label:page.label,tag,source:'手记 · 第 '+ed.rev+' 版'})
  }
 }
 for(const x of data.collection)rows.push({...x,tag:'生活经历',source:'生活记录'});
 for(const x of data.peers)rows.push({...x,tag:'鱼友往来',source:'最近一次往来'});
 for(const x of data.gallery||[])rows.push({...x,source:x.tag,tag:'画作与照片',photo:true});
 const known=new Set(data.collection.map(r=>r.ref));
 for(const x of Object.values(data.receipts||{})){
  if(known.has(x.ref))continue;
  const peer=rows.find(r=>r.ref==='f'+x.ref.slice(1));
  if(peer)peer.proof=x.ref;
  else rows.push({...x,tag:x.label==='鱼友'?'鱼友往来':'生活经历',source:'已关联的生活记录'})
 }
 for(const x of data.changes||[])rows.push({...x,tag:x.label});
 for(const [ts,,tone] of data.mood?.points||[]){
  if(tone)rows.push({date:datedMoment(ts),label:'心情',tag:'感受',title:tone,source:'心情记录'})
 }
 return rows.filter(x=>x.date).sort((a,b)=>b.date.localeCompare(a.date))
}
function wishStage(x){
 return x.state==='已完成'?'已完成':x.state==='放下'?'已放下':x.state==='暂停'?'暂停中':
  x.kind==='thread'||x.kind==='together'?'牵挂与约定':'想做的事'
}
function wishCard(x,i){
 const path=x.path||{},source=path.focus||path.why||path.progress||path.change;
 return '<button class="wish-sheet" data-read="'+i+'"><span class="sheet-head">'+caption(x)+ico('right',17)+'</span>'+
  '<strong>'+esc(x.title)+'</strong>'+(source?'<span class="sheet-body">'+esc(source)+'</span>':'')+
  (x.text?'<span class="next-line"><b>'+(x.kind==='thread'?'惦记着':'下一步')+'</b>'+esc(x.text)+'</span>':'')+
  '<span class="sheet-foot"><span>'+esc(x.date)+'</span><span>'+num(data.editions?.[x.ref]?.length||1)+' 次记录</span></span></button>'
}
function chronicle(){
 let day='',html='';
 for(const [i,x] of display.slice(0,take).entries()){
  const date=x.date.slice(0,10);
  if(date!==day){
   html+=(day?'</section>':'')+'<section class="journey-day"><h3>'+esc(date.replaceAll('-',' / '))+'</h3>';
   day=date
  }
  const note=x.path?.change||x.path?.progress||x.text;
  html+='<button class="journey-line" data-read="'+i+'"><time>'+esc(x.date.slice(11,16))+'</time><span class="journey-copy">'+
   caption({...x,tag:''})+'<strong>'+esc(x.title)+'</strong>'+(note?'<span>'+esc(note)+'</span>':'')+'</span>'+ico('right',16)+'</button>'
 }
 return html+(day?'</section>':'')
}
function journalView(){
 const ledger=active==='timeline',rows=ledger?chapters():data.pages.filter(x=>goalKinds.has(x.kind));
 if(ledger)data.chapters=rows;
 const tag=x=>ledger?x.tag:wishStage(x);
 const types=[...new Set(rows.map(tag))],months=ledger?[...new Set(rows.map(x=>x.date.slice(0,7)))]:[];
 if(!types.includes(activeTag))activeTag='';
 if(!months.includes(subtab))subtab='';
 const intro=ledger?'按北京时间回看经历、作品和愿望的变化。点开一条记录，看看那天还发生了什么。'+(data.galleryUnavailable?' 暂时未能读取相册。':''):
  '她愿意分享的心愿和牵挂。点开一页，可以看到记下的缘由、下一步和后来改变的想法。';
 const menu=(name,all,key,items)=>'<select id="'+name+'" aria-label="'+all+'"><option value="">'+all+'</option>'+
  items.map(v=>'<option value="'+esc(v)+'"'+(v===key?' selected':'')+'>'+esc(v)+'</option>').join('')+'</select>';
 view.innerHTML='<div class="book-lead">'+ico(active,25)+'<span>'+intro+'</span></div>'+
  '<div class="tools"><label class="search">'+ico('search',18)+'<input type="search" id="find" autocomplete="off" placeholder="搜索内容或日期" aria-label="搜索内容或日期" value="'+esc(q)+'"></label>'+
  menu('filter',ledger?'全部主题':'全部状态',activeTag,types)+(ledger?menu('month','全部月份',subtab,months):'')+
  '<span id="count" aria-live="polite"></span></div><div id="records"></div>';
 function render(){
  display=rows.filter(x=>(!activeTag||tag(x)===activeTag)&&(!subtab||x.date.startsWith(subtab))&&
    (!q||[x.date,x.label,x.tag,x.title,x.text,x.state, ...pathLines(x).flat()].join(' ').toLowerCase().includes(q.trim().toLowerCase())));
  $('#count').textContent=num(display.length)+(ledger?' 条记录':' 页');
  $('#records').innerHTML=(!display.length?zero(rows.length?'没有找到相关记录':'还没有可展示的记录',rows.length?'换个关键词或筛选条件试试。':'等她想记下来时，这里就会有新的一页。'):
    ledger?chronicle():'<div class="wish-grid">'+display.slice(0,take).map(wishCard).join('')+'</div>')+
    (display.length>take?'<button class="button more" id="more">再看 '+num(Math.min(20,display.length-take))+' 条</button>':'');
  if($('#more'))$('#more').onclick=()=>{take+=20;render()}
 }
 $('#find').oninput=e=>{q=e.target.value;take=20;render()};
 $('#filter').onchange=e=>{activeTag=e.target.value;take=20;render()};
 if($('#month'))$('#month').onchange=e=>{subtab=e.target.value;take=20;render()};
 render()
}

function growthAngles(tabs){
 const scopes=['全局成长','私人关系'];
 const angles=[...new Set(data.history.flatMap(x=>x.angles||[]))];
 if(!angles.includes(activeTag))activeTag='';
 const choose=k=>'<button class="lens-choice" data-angle="'+esc(k)+'" aria-pressed="'+(k===activeTag)+'">'+esc(k||'全部角度')+'</button>';
 view.innerHTML=tabs+'<div class="lens-list" aria-label="观察角度">'+['',...angles].map(choose).join('')+'</div>'+
  '<p class="intro">不同角度可以回看同一段经历。点开倾向查看依据和例外，单次经历不代表固定性格。</p><div id="situations" class="two"></div>';
 function angle(){
  const html=scopes.map(scope=>{
   const cases=data.history.filter(x=>x.label===scope&&(!activeTag||x.angles?.includes(activeTag)));
   const ids=new Set(cases.map(x=>x.ref));
   const traits=data.traits.filter(t=>t.label===scope&&(!activeTag||[...t.sources,...t.counter||[]].some(x=>ids.has(x.ref))));
   const notes=data.reflections.filter(r=>r.label===scope&&r.refs.some(ref=>ids.has(ref)));
   const visible=traits.map(t=>'<button class="gl-related tendency" data-growth-ref="'+esc(t.ref)+'"><span><small>'+esc(t.tag)+' · 第 '+num(t.rev)+' 版</small><strong>'+
    esc(t.title)+'</strong><span>'+esc(t.text)+'</span>'+(t.balance?'<span class="turning">也有例外　'+esc(t.balance)+'</span>':'')+
    '<small>'+num(t.sources.length)+' 条依据　'+num(t.counter?.length||0)+' 条反例</small></span>'+ico('right',15)+'</button>').join('');
   const why=notes.length?'<h3>后来怎么想</h3>'+notes.slice(0,2).map(n=>'<details><summary>'+esc(n.date)+'　'+esc(n.action)+'</summary>'+
    n.details.map(([k,v])=>'<p>'+esc(k)+'　'+esc(v)+'</p>').join('')+sourceRows(n.refs)+'</details>').join(''):'';
   return '<section class="panel perspective">'+topBar(scope==='全局成长'?'她自己的经历':'你们相处时',small(num(cases.length)+' 条经历'))+
    (visible||'<p class="intro">这个角度还有待观察。</p>')+why+(cases.length?'<h3>从当时看到现在</h3>'+sourceRows(cases.slice(0,3).map(r=>r.ref))+
     (cases.length>3?'<details><summary>再往前看 '+num(cases.length-3)+' 条</summary>'+sourceRows(cases.slice(3).map(r=>r.ref))+'</details>':''):'')+'</section>'
  }).join('');
  $('#situations').innerHTML=html
 }
 for(const b of view.querySelectorAll('[data-angle]'))b.onclick=()=>{
  activeTag=b.dataset.angle;
  view.querySelectorAll('[data-angle]').forEach(v=>v.setAttribute('aria-pressed',String(v===b)));
  angle()
 };
 angle()
}

function section(){
 const opts=subpages[active];
 if(!Object.hasOwn(opts,subtab))subtab=Object.keys(opts)[0];
 const tabs='<div class="tabs" aria-label="查看分类">'+Object.entries(opts).map(([key,name])=>'<button data-tab="'+key+'" aria-pressed="'+(key===subtab)+'">'+name+(data[key]?'<em>'+data[key].length+'</em>':'')+'</button>').join('')+'</div>';
 if(active==='growth'){
  if(subtab==='angles')return growthAngles(tabs);
  if(subtab==='network')return topicMap(tabs);
  if(subtab==='themes')return themeList(tabs);
  if(subtab==='versions')return versionList(tabs);
  if(subtab==='feelings')return feelingList(tabs);
  if(subtab==='recalls')return recallList(tabs)
 }
 if(subtab==='interests'){
  const p=data.playing;
  view.innerHTML=tabs+'<div class="two"><section class="panel">'+topBar('实际活动天数')+(data.activity.length?bars(data.activity):zero('还没有活动记录','完成活动后会记在这里。'))+'</section><section class="panel">'+topBar('你们的小游戏')+(p?'<h3>'+esc(p.title)+'</h3><p>第 '+num(p.round)+' 轮　·　得分 '+num(p.score)+'</p><small>上次一起玩　'+esc(p.date)+'</small>':zero('暂时没有进行中的游戏','在私信里和她玩猜物品、猜照片、知识问答或文字冒险。'))+'</section></div>';
  return
 }
 const labels=[...new Set(data[subtab].map(x=>x.label).filter(Boolean))];
 const extra=subtab==='photos'&&data.unavailable?' 另有 '+num(data.unavailable)+' 条作品记录暂时没有图片。':'';
 view.innerHTML=tabs+'<p class="intro">'+esc(details[subtab]+extra)+'</p><div class="tools"><label class="search">'+ico('search',18)+'<input type="search" id="find" autocomplete="off" maxlength="80" value="'+esc(q)+'" placeholder="搜索内容或日期" aria-label="搜索内容或日期"></label>'+
 (labels.length>1?'<select id="filter" aria-label="按类别查找"><option value="">全部类别</option>'+labels.map(k=>'<option '+(k===activeTag?'selected ':'')+'value="'+esc(k)+'">'+esc(k)+'</option>').join('')+'</select>':'')+
 (subtab==='cards'?'':'<button class="favorite" id="starred" aria-pressed="'+onlyStars+'">'+ico('star',17)+'已星标</button>')+'<span id="count"></span></div><div id="records"></div>';
 $('#find').oninput=e=>{q=e.target.value;take=20;records()};
 if($('#filter'))$('#filter').onchange=e=>{activeTag=e.target.value;take=20;records()};
 if($('#starred'))$('#starred').onclick=e=>{onlyStars=!onlyStars;e.currentTarget.setAttribute('aria-pressed',String(onlyStars));take=20;records()};
 if(subtab==='peers')view.querySelector('.intro').insertAdjacentHTML('beforeend','　'+go('friends','看鱼友网络与好感度'));
 records()
}
const star=x=>'<button class="pin" data-pin="'+esc(x.ref)+'" aria-label="'+(pins.has(x.ref)?'取消星标':'添加星标')+'" aria-pressed="'+pins.has(x.ref)+'" title="星标">'+ico('star',19)+'</button>';
const caption=x=>'<div class="caption">'+small(x.label)+(x.tag?small(x.tag):'')+(x.state?'<small>'+esc(x.state)+'</small>':'')+'</div>';
function photoImage(ref,original=false){
 if(typeof ref!=='string'||!/^p[0-9a-f]{20}$/.test(ref))return '';
 return original?'<img class="original" src="./photo/'+ref+'" alt="留存照片">':
  '<img loading="lazy" decoding="async" src="./thumb/'+ref+'" alt="相册缩略图">'
}
function records(){
 const photo=subtab==='photos',trail=subtab==='history';
 const query=q.trim().toLowerCase().split(/\s+/);
 display=data[subtab].filter(x=>{
  if((onlyStars&&!pins.has(x.ref))||(activeTag&&activeTag!==x.label))return false;
  const line=[x.date,x.title,x.text,x.due,x.label,x.tag,x.source,x.state,x.evidence,x.balance].join(' ').toLowerCase();
  return query.every(k=>line.includes(k))
 });
 $('#count').textContent=num(display.length)+' 条';
 if(!display.length){
  $('#records').innerHTML=(q||onlyStars||activeTag)?zero('没找到符合条件的记录','可以换个关键词或清除筛选。'):zero('这一页还空着',subtab==='pages'?'等听澜自己有了想写的事，就会在这里出现。':'有了新的记录后会出现在这里。');
  return
 }
 let html='',month='';
 display.slice(0,take).forEach((x,i)=>{
  const mon=x.date.slice(0,7);
  if((photo||trail)&&mon!==month){month=mon;html+='<h3 class="month">'+esc(mon.replace('-',' 年 '))+' 月</h3>'}
  const detail=x.count?'共互动 '+num(x.count)+' 次':x.sources?num(x.sources.length)+' 条成长依据':x.due?'关联日期 '+x.due:x.source||'';
  html+='<article class="entry"><button class="read" data-read="'+i+'">'+(photo?photoImage(x.ref):'')+'<div class="summary">'+caption(x)+'<strong>'+str(x.title,'无标题')+'</strong>'+(x.text?'<p>'+esc(x.text)+'</p>':'')+'<small>'+esc([x.date,detail].filter(Boolean).join('　·　'))+'</small></div></button>'+(subtab==='cards'?'':star(x))+'</article>'
 });
 $('#records').innerHTML='<div class="entries '+(photo?'photos':trail?'trail':'')+'">'+html+'</div>'+(display.length>take?'<button class="more button" id="more">再看 '+num(Math.min(20,display.length-take))+' 条</button>':'');
 if($('#more'))$('#more').onclick=()=>{take+=20;records()}
}
function readDetail(x,showPhoto=false){
 const photo=showPhoto||x.photo||subtab==='photos',ed=(data.editions||{})[x.ref]||[];
 const lines=[['来源',x.source],['记录状态',x.state],['关联日期',x.due],['当时的依据',x.evidence],['她会怎样权衡',x.balance],['往来次数',x.count],['记录版本',x.rev]];
 lines.push(['成长主题',x.topic],['感受',x.feelings],['当时想法',x.ideas],['作品反思',x.reflection]);
 if(x.knowledge)lines.push(['追溯结果',x.verifiedChat?'已对上同一条送达私信':x.knowledge==='view'?'有来源的主观看法':'由原偏好和来源版本确认']);
 let source=(x.sources||[]).length?topBar('形成这条倾向的经历')+sourceRows(x.sources.map(y=>y.ref))+
  topBar('反向证据')+((x.counter||[]).length?sourceRows(x.counter.map(y=>y.ref)):'<p>暂未记录独立的反例。适用分寸与反例分开保存。</p>'):'';
 if(x.knowledge&&data.knowledge?.[x.knowledge])source+=relatedButton(x.knowledge,'查看原偏好与修订','来源版本');
 if(x.chatRef)source+=relatedButton(x.chatRef,'查看留存片段','已核对来源');
 if(x.earlier?.length)source+=topBar('过去的版本')+x.earlier.map(y=>'<p><small>'+esc(y.date)+' · 第 '+num(y.rev)+' 版 · 当时的记录</small><br>'+esc(y.title)+'<br>'+esc(y.text)+'</p>').join('');
 lines.push(...pathLines(x));
 if(active==='timeline'){
  const other=[],linked=[],ref=x.proof||x.ref;
  data.chapters.forEach((y,i)=>{
   if(x===y||(ref&&ref===y.ref))return;
   const proof=(ref&&ref===y.path?.receipt)||(x.path?.receipt&&x.path.receipt===(y.proof||y.ref));
   if(!proof&&(x.date.slice(0,10)!==y.date.slice(0,10)||x.tag===y.tag))return;
   const link='<button class="gl-related" data-chapter="'+i+'"><span><small>'+esc(y.date)+'　'+esc(y.label)+'</small><strong>'+esc(y.title)+'</strong></span>'+ico('right',15)+'</button>';
   (proof?linked:other).push(link)
  });
  if(linked.length)source+=topBar('明确关联的记录')+linked.join('');
  if(other.length)source+='<details class="same-date"><summary>同一天的其他记录 · '+num(other.length)+'</summary><p class="intro">日期相同，不一定彼此有关。</p>'+other.join('')+'</details>'
 }
 const past=ed.length>1?topBar('修订记录')+'<div class="events">'+ed.map(y=>'<div><small>'+esc(y.date)+'　'+esc(y.state)+'　·　第 '+num(y.rev)+' 版</small><p>'+esc(y.title)+'　'+esc(y.text)+'</p>'+
  pathLines(y).map(([k,v])=>'<p><small>'+esc(k)+'</small>　'+esc(v)+'</p>').join('')+'</div>').join('')+'</div>':'';
 $('#inside').innerHTML=caption(x)+'<h2 id="detail-title">'+str(x.title,'无标题')+'</h2><small>'+esc(x.date)+'</small>'+(photo?photoImage(x.ref,true):'')+(x.text?'<p class="full">'+esc(x.text)+'</p>':'')+
 '<dl>'+lines.filter(([,v])=>v).map(([k,v])=>'<dt>'+k+'</dt><dd>'+esc(v)+'</dd>').join('')+'</dl>'+source+past;
 if(!dialog.open)dialog.showModal();dialog.scrollTop=0
}
async function togglePin(e){
 const ref=e.dataset.pin,k=active; e.disabled=true;
 try{
  const result=await api('./api/pin',{section:k,ref,enabled:!pins.has(ref)});
  if(closed||active!==k||!$('#records'))return;
  pins=new Set(result.pinned);
  notice(pins.has(ref)?'已加星标':'已取消星标');records()
 }catch{if(!closed){e.disabled=false;notice('星标没能确定是否保存，请刷新查看。')}}
}
function health(){
 const s=data.summary||{},checks=data.history||[];
 const tone=(v,good,bad)=>'<b class="'+(v?'ok':'warn')+'">'+(v?good:bad)+'</b>';
 const metrics=[['聊天服务',tone(data.server,'运行正常','需要查看')],['鱼世界连接',s.at?tone(s.active,'已启用','已暂停或未绑定'):'等待采样'],['每日备份',tone(data.timer&&data.backup_ok,'按时运行','需要检查')],['可用磁盘',num(data.free)+' GB']];
 const fields=[['疑似未回复','missing_candidates'],['整轮处理超过 20 秒','slow_recent'],['格式已在本地修复','format_local'],['格式重试成功','format_retry'],['格式最终失败','format'],['鱼世界拒绝','refusals'],['媒体待确认','media_unknown'],['已拦截重复发送','prevented']];
 const kinds={format:'模型格式',interest:'兴趣更新',world:'鱼世界',duplicate:'重复投递',media:'照片与礼物',delivery:'私信投递',runtime:'运行状态'};
 const reasons={missing_reply:'缺少回复字段',fields:'字段不完整或多余',json:'JSON 语法',reply:'回复类型异常',learning:'学习字段异常',duplicate:'重复字段',conflict:'返回内容冲突',schema:'结构异常'};
 const results={recovered_local:'本地已修复',recovered_retry:'重试成功',reconsider:'下次自主核对',invalid:'未恢复',rejected:'未接受',prevented:'已避免',not_sent:'未送达',unconfirmed:'待确认',failed:'未完成'};
 const info=(k,v)=>'<div><span>'+esc(k)+'</span><b>'+esc(v)+'</b></div>';
 function eventRow(x){
  const where=x.channel==='world'?'自主活动':x.channel==='private'?'私信':'';
  const title=[where,reasons[x.reason]||kinds[x.kind]||'运行记录'].filter(Boolean).join(' · ');
  const duration=Number.isFinite(x.elapsed_ms)&&x.elapsed_ms>=100?' · '+(x.elapsed_ms/1000).toFixed(1)+' 秒':'';
  return '<div><span><small>'+esc(x.at)+'</small><br>'+esc(title)+'</span><b>'+esc((results[x.result]||'待查看')+duration)+'</b></div>'
 }
 const latest=checks[0]?.at;
 view.innerHTML='<div class="stats">'+metrics.map(([label,value])=>'<div class="stat"><div><span>'+label+'</span><strong>'+value+'</strong></div></div>').join('')+'</div>'+
 '<div class="two"><section class="panel">'+topBar('最近 24 小时',small(s.at?'自动检查':'等待首次检查'))+'<div class="measure">'+fields.map(([label,k])=>info(label,s[k]>=0?num(s[k]):'—')).join('')+'</div><p class="muted">整轮耗时包含发送后的处理。每次格式异常只按最终结果计一次，检查不会替她补发消息。</p></section>'+
 '<section class="panel">'+topBar('运行记录')+'<div class="measure">'+info('最近检查',latest||'等待采样')+info('鱼世界待处理',num(s.world_pending))+info('下次日常备份',data.timer?'每天 21:00':'未启用')+info('最近备份',data.backup||'未找到')+info('备份份数',num(data.copies))+'</div></section></div>'+
 '<section class="panel">'+topBar('异常与恢复记录','<small>最近 24 小时</small>')+(data.issues.length?'<div class="measure">'+data.issues.map(eventRow).join('')+'</div>':zero('暂时没有新的异常','这里只记录时间和错误类别，不保存私信原文。'))+'</section>'
}
document.addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b||b.disabled||closed)return;
 if(b.dataset.go)navigate(b.dataset.go);
 if(b.dataset.tab){subtab=b.dataset.tab;q=activeTag='';take=20;onlyStars=false;section()}
 if(b.dataset.read!==undefined)readDetail(display[Number(b.dataset.read)]);
 if(b.dataset.chapter!==undefined&&active==='timeline')readDetail(data.chapters[Number(b.dataset.chapter)]);
 if(b.dataset.growthRef)openGrowth(b.dataset.growthRef);
 if(b.dataset.growthTheme!==undefined)themeDetail(Number(b.dataset.growthTheme));
 if(b.dataset.pin)togglePin(b)
});
$('#dismiss').onclick=()=>dialog.close();
dialog.addEventListener('click',e=>{if(e.target===dialog)dialog.close()});
dialog.addEventListener('close',()=>dialog.querySelector('#inside').replaceChildren());
$('#refresh').onclick=()=>navigate(active,subtab,true);
async function leaveRoom(){
 clearRoom();
 if(!remoteRoom){
  document.body.innerHTML=zero('已退出手记','下次请从电脑上的“打开听澜手记”进入。');
  try{await api('./close',{})}catch{}
  return
 }
 document.body.innerHTML=zero('正在退出登录','当前页面已清空。');
 try{
  await api('./close',{});
  location.replace('./?ended=1')
 }catch(error){
  if(error.message==='401'){expireRoom();return}
  document.body.innerHTML=zero('当前页面已清空','尚未确认退出，请重新连接后再试');
  const retry=document.createElement('button');
  retry.type='button';retry.className='button';retry.id='retry-exit';
  retry.textContent='重试退出';retry.onclick=leaveRoom;
  $('.empty').append(retry);retry.focus()
 }
}
$('#exit').onclick=leaveRoom;
(async()=>{
 if(remoteRoom){
  // Clear the outgoing document before it can enter the back-forward cache.
  window.addEventListener('pagehide',clearRoom);
  window.addEventListener('pageshow',e=>{if(e.persisted){clearRoom();location.reload()}});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)checkExpiry()});
  resetExpiry();
  const page=new URLSearchParams(location.search).get('page');
  await navigate(Object.hasOwn(pages,page)?page:'home');
  return
 }
 const start=new URLSearchParams(location.hash.slice(1)),entry=start.get('entry');
 history.replaceState(null,'',location.pathname);
 try{await api('./session',{entry});await navigate(Object.hasOwn(pages,start.get('page'))?start.get('page'):'home')}
 catch{document.body.innerHTML=zero('需要从本机进入','请双击电脑上的“打开听澜手记”，原连接可能已经过期。')}
})();
