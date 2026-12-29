'use strict';

function kitchenPage(){
 if(!data.ready){view.innerHTML=zero('正在整理厨房','第一次盘点完成后，刷新就能看到记录。');return}
 const items=Object.entries, keys=Object.keys;
 const tabs={pantry:'我的冰箱',recipes:'菜谱',shopping:'买菜计划',journal:'饮食日记',fish:'鱼获',special:'拿手菜',taste:'口味',pictures:'厨房相册',cost:'生活开销'};
 const list=(m,unit='')=>items(m||{}).map(([k,v])=>esc(k)+' × '+num(v)+unit).join('、');
 const note=t=>'<p class="k-note">'+esc(t)+'</p>';
 const stamp=value=>value?new Date(value*1000).toLocaleDateString('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric'}):'';
 const tag=(t,mode='')=>'<span class="k-tag '+mode+'">'+esc(t)+'</span>';
 const card=(title,body,extra='')=>'<article class="k-entry"><div class="k-cap"><h3>'+esc(title)+'</h3>'+extra+'</div>'+body+'</article>';
 const grid=(a,label='还没有相关记录')=>a.length?'<div class="k-grid">'+a.join('')+'</div>':zero(label,'等听澜有了新的经历，这里就会更新。');
 const keyValue=(k,v)=>'<div class="k-kv"><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong></div>';
 const cards=data.recipes,events=data.events,storage=data.storage,estimate=data.estimate;
 const byName=Object.fromEntries(cards.map(r=>[r.name,r]));
 const latest=events.find(x=>x.kind==='出锅');
 const ready=cards.filter(r=>r.can>0);
 const sorting=(a,b)=>b.runs-a.runs||a.name.localeCompare(b.name,'zh');
 const pantryNames=[...new Set([...keys(data.stock),...data.unknown,...storage.map(x=>x.name),...keys(data.plates)])];
 const sum=(rows,kind,field)=>rows.filter(x=>x.kind===kind).reduce((n,x)=>n+(x[field]||0),0);
 const art='<svg class="k-pot" aria-hidden="true" viewBox="0 0 350 174" fill="none">'+
 '<circle cx="208" cy="93" r="81" fill="#f8d697"/><ellipse cx="181" cy="152" rx="154" ry="11" fill="#d7b582" opacity=".53"/>'+
 '<g stroke="#587e66" stroke-width="4" stroke-linecap="round"><path d="M110 140Q35 99 63 43M110 139Q55 98 29 94"/><path d="M252 136Q323 79 292 39"/></g>'+
 '<path fill="#547e69" d="M59 98Q16 95 21 55Q52 57 59 98M63 79Q57 35 102 34Q104 72 63 79M86 122Q54 93 94 73Q112 96 86 122M291 91Q304 50 337 58Q324 90 291 91M294 67Q254 62 257 23Q287 32 294 67"/>'+
 '<path d="M115 92H85Q70 93 77 106H112M260 92H292Q309 95 298 106H269" stroke="#244e48" stroke-width="8"/>'+
 '<path d="M99 82H273L263 131Q260 149 236 149H136Q110 149 108 130Z" fill="#21675f"/><path d="M111 94L117 124Q120 139 140 139" stroke="#5e9e88" stroke-width="5" stroke-linecap="round"/>'+
 '<path d="M97 78Q187 40 275 78L272 84H99Z" fill="#fcf1d4" stroke="#30584f" stroke-width="4"/><rect x="167" y="49" width="38" height="12" rx="6" fill="#30584f"/>'+
 '<g stroke="#fffaf1" stroke-width="6" stroke-linecap="round"><path d="M162 41Q147 32 159 19M188 37Q202 28 186 10M215 44Q229 33 219 24"/></g>'+
 '<circle cx="73" cy="137" r="20" fill="#ce5739"/><circle cx="106" cy="141" r="16" fill="#ec8457"/><path d="M59 118L71 115L76 104L78 116L91 118L75 124ZM95 126L106 124L109 115L113 127L122 131L107 132Z" fill="#376453"/>'+
 '<g transform="rotate(13 277 135)"><ellipse cx="278" cy="135" rx="39" ry="19" fill="#86b8aa"/><path d="M305 136L334 119L332 151Z" fill="#5c9388"/><circle cx="253" cy="134" r="3" fill="#213a39"/><path d="M272 121Q282 135 272 149M285 121Q295 135 285 149" stroke="#e5f3dc" stroke-width="3"/></g></svg>';
 if(!Object.hasOwn(tabs,subtab))subtab='pantry';
 view.innerHTML='<section class="k-space"><div class="k-banner">'+art+'<div><small>听澜的灶台　/　鱼世界</small><h2>'+
 (latest?'最近做了'+esc(latest.name):'等下一锅热气腾腾')+'</h2><p>'+esc(latest?[latest.date,latest.detail].filter(Boolean).join(' · '):'从厨房、菜场和鱼竿边记下的日常')+
 '</p></div></div><div class="k-stats">'+[['盘点品种',pantryNames.length,'pantry'],['学会的菜',cards.length,'recipes'],['出锅记录',sum(events,'出锅','qty'),'journal'],['钓到的鱼',sum(events,'钓获','qty'),'fish']].map(([title,n,key],i)=>
 '<button data-shelf="'+key+'"><span>'+title+'</span><b>'+num(n)+'<small>'+['种','道','份','条'][i]+'</small></b></button>').join('')+
 '</div><div class="k-tabs" role="group" aria-label="厨房栏目">'+items(tabs).map(([k,label])=>'<button data-shelf="'+k+'">'+label+'</button>').join('')+
 '</div><div class="k-content"></div></section>';
 const panel=view.querySelector('.k-content');
 const history=rows=>rows.length?'<div class="k-log">'+rows.map(r=>'<div><time>'+esc(r.date)+'</time>'+tag(r.kind)+
 '<strong>'+esc(r.name)+' <small>× '+num(r.qty)+esc(r.unit)+'</small></strong><span>'+esc(r.detail||'')+
 (r.amount!=null?'<b>'+(r.kind==='卖鱼'?'+':'−')+num(r.amount)+' 贝</b>':'')+'</span></div>').join('')+'</div>':zero('这段时间没有记录','只展示已确认的经历。');
 function recipe(r){
  const status=r.can?'可做 '+num(r.can)+' 份':r.vessel?'缺'+r.vessel:r.missing?'缺'+r.missing.join('、'):'待查';
  const fields=[r.tool,r.batch?'每锅最多 '+r.batch+' 份':'',r.minutes?'约 '+r.minutes+' 分钟':''].filter(Boolean);
  return card(r.name,'<p>'+(list(r.needs)||'完整用量待查')+'</p>'+note(r.season?.length?'调料 · '+r.season.join('、'):r.season?'未列调料':'调料待查')+
   (fields.length?note(fields.join(' · ')):'')+'<div class="k-tail">'+tag(r.source)+(r.skill?tag(r.skill,'warm'):'')+
   (r.taste?tag(r.taste,'warm'):'')+(r.runs?tag('做过 '+r.runs+' 次'):'')+'</div>',tag(status,r.can?'':'dim'))
 }
 function tab(){
  view.querySelectorAll('[data-shelf]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.shelf===subtab)));
  const title=topBar(tabs[subtab]);
  let html=title;
  if(subtab==='pantry'){
   html+=note('食材盘点 '+(data.checked||'待核对')+' · '+(data.changed?'之后有变动，数量待复核':'仅代表盘点时的数量')+'。包装、位置和可用份数不重复相加。');
   if(data.stored)html+=note('存放位置核对于 '+data.stored+(data.free!=null?' · 冰箱还可放 '+data.free+' 格':''));
   html+=grid(pantryNames.map(name=>{
    const spots=storage.filter(row=>row.name===name);
    const stock=data.unknown.includes(name)?'余量待核实':data.plates[name]?data.plates[name]+' 份成品':data.stock[name]!=null?'可用 '+data.stock[name]+' 份':'数量待查';
    return card(name,spots.length?spots.map(x=>'<p>'+esc(items(x.places).map(([k,v])=>k+' '+v+x.unit).join(' · ')||'位置待核对')+
      '</p>'+tag(x.status==='未标'?'未标新鲜度':x.status,x.status.includes('不新鲜')?'warm':'dim')).join(''):note('位置及新鲜度待核对'),
      tag(stock,data.plates[name]?'warm':''))
   }),'等她下一次查看厨房')
  }else if(subtab==='recipes'){
   html+=note('上次核对 '+(data.available||'时间待查')+' · 当时有 '+ready.length+' 道可做。各道菜共用库存，可做份数不能直接相加。')+
    '<div class="k-search"><input type="search" aria-label="搜索菜谱和食材" placeholder="搜菜名、厨具或食材"><select aria-label="筛选菜谱"><option value="">全部菜谱</option><option value="can">上次能做</option><option value="missing">还缺食材</option><option value="vessel">还缺厨具</option><option value="planned">想做的菜</option></select></div><div id="k-results"></div>';
  }else if(subtab==='shopping'){
   const c=estimate.comparison;
   html+=grid([card('她想做的菜',note(data.menu.join('、')||'还没定菜单')+keyValue('自己想买',items(data.buy).map(([k,v])=>k+' × '+v+'件').join('、')||'还没列清单')),
    card('按菜单试算','<p>'+(list(estimate.need,'份')||'暂无已知用料')+'</p>'+
     note(data.changed?'库存有变化，缺口待复核':keys(estimate.missing).length?'按上次盘点还缺 '+items(estimate.missing).map(([k,v])=>k+' × '+v+'份').join('、'):'暂无已核实的缺口')+
     (estimate.spices.length?note('调料另核对 · '+estimate.spices.join('、')):'')+(estimate.unverified.length?note('用量待查 · '+estimate.unverified.join('、')):'')),
    card('采购参考',keyValue('已核价部分',c['已核价部分合计']!=null?c['已核价部分合计']+' 贝':'待询价')+
     note('钱包记录 '+(data.cash==null?'待核实':data.cash+' 贝 · '+data.cashAt))+note('只作参考，尚未付款。'))]);
   html+=topBar('店铺与历史单价')+note('价格按整件标注，实际以到店时为准。');
   const shops=[...new Set([...keys(data.shops),...Object.values(data.offers).flatMap(keys)])];
   html+=grid(shops.map(shop=>card(shop,items(data.offers).flatMap(([item,offers])=>{
     const p=offers[shop];return p?[keyValue(item+' · '+stamp(p.at),p.sold?'曾售罄':p.price+' 贝 / '+p.pack+' 份')]:[]
    }).join('')||note('等待她查看货架'),tag(data.shops[shop]?.hours?.join('–')||'营业时间待查'))))
  }else if(subtab==='special'){
   html+=note('按留存的出锅次数排列。熟手和拿手标记来自城市评价，历史里程碑可能早于这本手记。')+
     grid(cards.filter(r=>r.runs).sort(sorting).map(r=>card(r.name,keyValue('出锅',r.runs+' 次 · '+r.servings+' 份')+
       keyValue('好吃或特别好吃',r.good+' 次')+note('最近一次 '+r.last)+(r.milestone?note('城市里程碑 · '+r.milestone+' 锅'):''),r.skill?tag(r.skill,'warm'):'')))
  }else if(subtab==='taste'){
   html+=topBar('她自己的感受')+grid(items(data.tastes).map(([k,v])=>card(k,tag(v,'warm'))),'还没有写下口味偏好')+
    topBar('常吃的食物')+note('次数只反映吃过的记录，喜不喜欢由她自己说。')+
    grid(items(data.regular).sort((a,b)=>b[1][0]-a[1][0]).map(([k,v])=>card(k,note('最近一次 · '+stamp(v[1])),tag(v[0]+' 次'))))+
    topBar('和鱼友吃饭',go('friends','看鱼友网络'))+grid(data.guests.map(x=>card(x.name,note(x.taste+x.dish+' · '+x.date))),'还没听鱼友明确说过口味')
  }else if(subtab==='pictures'){
   html+=note('从私人相册按作品描述选出。点照片查看原有留存版本。')+
    (data.pictures.length?'<div class="k-pics">'+data.pictures.map((p,i)=>'<button data-kpic="'+i+'">'+photoImage(p.ref)+'<span>'+esc(p.title)+'</span><small>'+esc(p.date)+'</small></button>').join('')+'</div>':zero('还没有相关照片','听澜可以自行决定什么时候拍照。'))
  }else{
   const fish=subtab==='fish',cost=subtab==='cost';
   const rows=events.filter(r=>fish?r.kind==='钓获'||r.kind==='卖鱼'||(data.catch[r.name]&&['入菜','丢弃','送出','冷藏'].includes(r.kind)):cost?['卖鱼','买菜','丢弃'].includes(r.kind):['吃过','出锅','送出'].includes(r.kind));
   if(fish)html+=note('按鱼种记录。钓到的数量不代表现在还剩多少，入菜用量按已知配方计算。')+
    grid(items(data.catch).map(([name,r])=>card(name,note('最近 · '+r.kind+' '+r.qty+' 条')+note('可做 · '+(data.fishDishes[name]?.join('、')||'菜谱待查'))+
     (data.fish[name]?tag('打算 · '+data.fish[name],'warm'):''),tag('钓到 '+r.total+' 条'))));
   if(cost)html+=note('只统计有回执的买菜支出、卖鱼收入和已丢弃食物，不含现实消费。');
   html+='<div class="k-search"><select aria-label="按月份查看"><option value="">全部月份</option>'+[...new Set(rows.map(r=>r.date.slice(0,7)))].map(m=>'<option>'+esc(m)+'</option>').join('')+'</select></div><div id="k-log"></div>';
   panel.innerHTML=html;
   const draw=()=>{const visible=rows.filter(r=>r.date.startsWith(panel.querySelector('select').value));
    $('#k-log').innerHTML=(cost?'<div class="k-tally">'+tag('买菜 '+sum(visible,'买菜','amount')+' 贝')+tag('卖鱼 '+sum(visible,'卖鱼','amount')+' 贝')+tag('丢弃 '+visible.filter(r=>r.kind==='丢弃').length+' 笔','warm')+'</div>':'')+history(visible)};
   panel.querySelector('select').onchange=draw;draw();return
  }
  panel.innerHTML=html;
  if(subtab==='recipes'){
   const input=panel.querySelector('input'),select=panel.querySelector('select');
   const filter=()=>{const term=input.value.trim(),k=select.value;
    const matched=cards.filter(r=>(!k||(k==='planned'?data.menu.includes(r.name):r[k]))&&[r.name,r.tool,...keys(r.needs||{}),...(r.season||[]),...(r.missing||[])].some(x=>x?.includes(term)));
    $('#k-results').innerHTML=grid(matched.sort((a,b)=>Number(!!b.can)-Number(!!a.can)||sorting(a,b)).map(recipe),'没有匹配的菜谱')};
   input.oninput=select.onchange=filter;filter()
  }
 }
 view.querySelector('.k-space').onclick=e=>{
  const b=e.target.closest('button');if(!b||closed||active!=='kitchen')return;
  if(b.dataset.shelf){subtab=b.dataset.shelf;tab()}
  if(b.dataset.kpic!==undefined){
   const p=data.pictures[Number(b.dataset.kpic)];if(!p)return;
   $('#inside').innerHTML='<h2 id="detail-title">'+esc(p.title)+'</h2>'+note(p.date+' · '+p.tag)+photoImage(p.ref,true);
   dialog.showModal();dialog.scrollTop=0
  }
 };
 tab()
}
