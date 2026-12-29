"use strict";
const $ = id => document.getElementById(id);
const escapeHtml = value => String(value).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const icon = name => '<svg class="ico" aria-hidden="true"><use href="#'+name+'"/></svg>';
const number = n => Number(n).toLocaleString("zh-CN", {maximumFractionDigits: 2});
const sum = (xs, fn) => xs.reduce((s,x) => s + fn(x), 0);
const bj = stamp => new Date(stamp + 28800000).toISOString();
const minOf = time => Number(time.slice(0,2))*60 + Number(time.slice(3,5));
const money = n => number(n)+" 贝";
const types = {sales:"卖鱼出货",catches:"逐竿鱼获",pay:"工资单",supplies:"饵料账"};
const periods = {today:"今天", week:"近 7 天", month:"本月", all:"全部"};
const data = {};
let offset = 0, active = false, page = "", period = "all", kind = "sales", index = 0;
let region = "all", picked = "", done = 4, liveClock = true, filtered = [], listing = [];
let timer, toastTimer, previousFocus, requestId = 0, requestInFlight = false;
const mobile = window.matchMedia("(max-width: 900px)");
const now = () => Date.now()+offset;
const today = () => bj(now()).slice(0,10);
const currentTime = () => bj(now()).slice(11,16);

function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").hidden = true, 2800);
}
function notice(text="") {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}
function buttons(target, options, selected, handler) {
  const node=$(target);
  node.replaceChildren();
  for(const [value,label] of Object.entries(options)) {
    const b=document.createElement("button");
    b.textContent=label;
    b.type="button";
    b.setAttribute("aria-pressed",String(value===selected));
    b.onclick=()=>handler(value);
    node.appendChild(b);
  }
}
function toggleGroup(id, value, options) {
  [...$(id).children].forEach((b,i)=>b.setAttribute("aria-pressed",String(Object.keys(options)[i]===value)));
}
function stats(items) {
  $("stats").innerHTML=items.map(([title,n,unit])=>'<div><span>'+escapeHtml(title)+'</span><b>'+escapeHtml(n)+'</b> '+escapeHtml(unit)+'</div>').join("");
}
async function api(path, body, retry=true) {
  const signal=typeof AbortSignal.timeout==="function"?AbortSignal.timeout(25000):undefined;
  const options={cache:"no-store",signal,redirect:"error"};
  if(body!==undefined) Object.assign(options,{method:"POST",body,headers:{"X-Board":"1","Content-Type":"text/plain"}});
  try {
    const r=await fetch("api/"+path, options);
    if(!r.ok) throw Object.assign(new Error("请求未完成"),{status:r.status});
    return await r.json();
  } catch(e) {
    if(retry && body===undefined && (!e.status || e.status>=500)) {
      return api(path,undefined,false);
    }
    throw e;
  }
}
function syncStatus(packet, which) {
  const stamp=packet.updated && bj(packet.updated*1000);
  let time=stamp ? (stamp.slice(0,10)===today()?"":stamp.slice(5,10)+" ")+stamp.slice(11,16) : "";
  $("status").textContent=packet.loading?"正在同步":stamp?time+" 更新":"暂时不可用";
  $("status").title=(which==="jobs"?"工价每 30 分钟":"账本每 5 分钟")+"按需更新，时间均为北京时间";
  $("reload").classList.toggle("turn",packet.loading);
  if(packet.delayed) notice(stamp?"官方数据暂时不可用，展示上次成功同步的记录。两分钟后重试。":"暂未取得数据，请稍后再试。");
  else if(packet.loading) notice(stamp?"正在核对最新记录，完成后自动替换。":"正在首次同步，通常需要几十秒。");
  else notice();
}
function schedule(ms) {
  clearTimeout(timer);
  timer=setTimeout(()=>{if(!document.hidden) refresh();},ms);
}
async function refresh(manual=false) {
  const view=page;
  if(view==="ledger" && !active) return;
  if(requestInFlight) return;
  const seq=++requestId;
  requestInFlight=true;
  $("reload").classList.add("turn");
  try {
    const packet=await api(view==="jobs"?"prices":"ledger");
    if(seq!==requestId) return;
    offset=packet.now*1000-Date.now();
    calendar();
    const changed=packet.updated!==data[view]?.updated;
    syncStatus(packet,view);
    if(packet.data){
      data[view]=packet;
      if(view==="jobs") showJobs();
      else showLedger();
      if(manual && !packet.loading && !packet.delayed) toast(changed?"已更新":"已是最新快照，"+(view==="jobs"?"工价每 30 分钟":"账本每 5 分钟")+"按需同步");
    }
    if(!packet.data && view==="jobs") $("empty").textContent=packet.loading?"正在查询各区工价…":"暂时读不到工价";
    schedule(packet.loading?3500:packet.delayed?121000:Math.max(10000,(packet.updated+packet.ttl-packet.now+1)*1000));
  } catch(e) {
    if(seq!==requestId) return;
    $("reload").classList.remove("turn");
    if(e.status===401 && view==="ledger") {
      clearPrivate();
      renderPage();
      $("loginError").textContent="本次访问已过期，请重新使用专属入口。";
    } else {
      $("status").textContent="连接中断";
      notice("暂时无法同步。已显示的数据可能过时，稍后会自动重试。");
      if(view==="jobs" && !data.jobs) $("empty").textContent="无法连接，请点右上角刷新。";
      schedule(30000);
    }
  } finally {
    if(seq===requestId) requestInFlight=false;
  }
}

function availability(job, minute) {
  if(!job.hours) return {ready:true,wait:0,text:"全天",hint:"24 小时可开工"};
  const [from,to]=job.hours;
  const a=minOf(from), b=minOf(to);
  const length=(b-a+1440)%1440 || 1440;
  const passed=(minute-a+1440)%1440;
  const ready=passed+60<=length;
  const wait=ready?0:(a-minute+1440)%1440;
  const hint=ready?"能上满一班":passed<length?"剩余时间不足一班":"当前未开工";
  return {ready,wait,text:from+"–"+to,hint:hint+(ready?"":" · "+(minute+wait>=1440?"次日 ":"")+from+" 开始")};
}
function shopIcon(job) {
  const name=job.name;
  return /健身|洗浴/.test(name)?"fitness":/饭|汉堡|烧烤|铜炉|面馆|包子|食堂|咖啡|米粉|奶茶/.test(name)?"food":
    /花坊|菜园|宠物|动物/.test(name)?"leaf":/海鲜/.test(name)?"fish":/书/.test(name)?"book":"shop";
}
function showJobs() {
  const {regions,jobs}=data.jobs.data;
  if(!jobs.some(j=>j.id===picked)) picked=jobs[0].id;
  if(!regions[region]) region="all";
  const top=Math.max(...jobs.map(j=>j.pay));
  stats([["招工店铺",jobs.length,"家"],["每班工钱",Math.min(...jobs.map(j=>j.pay))+"–"+top,"贝"],["全做完最高",top+10,"贝"]]);
  const options={all:"全部",...regions};
  buttons("regions",options,region,key=>{
    region=key;
    toggleGroup("regions",key,options);
    filterJobs();
  });
  $("shopChoice").replaceChildren(...jobs.map(job=>new Option(job.name,job.id)));
  $("jobCsv").disabled=false;
  filterJobs();
}
function filterJobs() {
  if(!data.jobs) return;
  const {regions,jobs}=data.jobs.data;
  const minute=minOf($("clock").value || currentTime());
  const q=$("keyword").value.trim().toLowerCase();
  const order=$("sort").value;
  filtered=jobs.filter(j=>(region==="all"||j.region===region) &&
    (j.name+regions[j.region]+j.id).toLowerCase().includes(q))
    .map(j=>({...j,...availability(j,minute)}))
    .filter(j=>!$("available").checked||j.ready)
    .sort((a,b)=>order==="asc"?a.pay-b.pay:order==="next"?a.wait-b.wait || b.pay-a.pay:b.pay-a.pay);
  if(filtered.length && !filtered.some(j=>j.id===picked)) picked=filtered[0].id;
  $("count").textContent=filtered.length+" 家";
  $("jobCsv").disabled=!filtered.length;
  $("rows").innerHTML=filtered.map(j=>{
    const pict=shopIcon(j);
    return '<tr data-place="'+escapeHtml(j.id)+'" class="'+(j.id===picked?"picked":"")+'">'+
      '<td><button class="rowbtn" aria-label="'+escapeHtml(j.name)+'，试算本班" aria-pressed="'+(j.id===picked)+'"><span class="tile '+pict+'">'+icon(pict)+'</span><span>'+escapeHtml(j.name)+'<small>'+escapeHtml(regions[j.region])+'</small></span></button></td>'+
      '<td>'+escapeHtml(regions[j.region])+'</td><td><div class="hours '+(j.ready?"ready":"")+'" title="'+escapeHtml(j.hint)+'"><i></i>'+j.text+'</div><small class="sr">'+escapeHtml(j.hint)+'</small></td>'+
      '<td><b>'+j.pay+'</b> 贝</td><td><b>'+ (j.pay+10)+'</b> 贝</td><td>'+icon("arrow")+'</td></tr>';
  }).join("");
  $("empty").hidden=filtered.length>0;
  $("empty").textContent=region!=="all" && !jobs.some(j=>j.region===region)?regions[region]+" 暂无挂牌零工。":"没有匹配的岗位，试试其他区域或时间。";
  calculate();
}
function calendar() {
  $("localTime").textContent="北京时间 "+currentTime();
  if(liveClock) $("clock").value=currentTime();
  $("resetClock").hidden=liveClock;
}
function choose(id) {
  picked=id;
  for(const row of $("rows").children) {
    const yes=row.dataset.place===picked;
    row.classList.toggle("picked",yes);
    row.querySelector("button").setAttribute("aria-pressed",String(yes));
  }
  calculate();
}
function calculate() {
  if(!data.jobs) return;
  const job=data.jobs.data.jobs.find(j=>j.id===picked);
  if(!job) return;
  $("shopChoice").value=job.id;
  const av=availability(job,minOf($("clock").value || currentTime()));
  $("openNote").textContent=av.hint;
  $("openNote").classList.toggle("warn",!av.ready);
  const tip=Number($("tip").value), fare=Number($("fare").value);
  const adjust=done===4?10:-6*(4-done);
  if(!["tip","fare"].every(id=>$(id).validity.valid)){
    $("take").textContent="—";
    $("math").textContent="请输入 0 至 9999 的整数";
    return;
  }
  $("take").textContent=number(job.pay+adjust+tip-fare);
  $("math").textContent=job.pay+" 工钱 "+(adjust>=0?"+ "+adjust+" 奖励":"− "+(-adjust)+" 漏单")+
    (tip?" + "+tip+" 小费":"")+(fare?" − "+fare+" 车费":"");
}
const steps={"0":"0","1":"1","2":"2","3":"3","4":"4"};
function setDone(n) {
  done=Number(n);
  toggleGroup("tasks",String(done),steps);
  calculate();
}
buttons("tasks",steps,"4",setDone);
function drawer(open) {
  document.body.classList.toggle("drawer",open);
  $("shade").hidden=!open;
  for (const node of document.querySelectorAll(".mast,.hero,.listings,.tips,footer")) node.inert=open;
  const panel=$("calculator");
  if(open) {
    panel.setAttribute("role","dialog");
    panel.setAttribute("aria-modal","true");
    panel.setAttribute("aria-label","班次试算");
    panel.focus();
  } else {
    for(const attr of ["aria-modal","aria-label","role"]) panel.removeAttribute(attr);
    if(previousFocus?.isConnected) previousFocus.focus({preventScroll:true});
    previousFocus=null;
  }
}
$("rows").onclick=e=>{
  const row=e.target.closest("tr");
  if(!row) return;
  choose(row.dataset.place);
  if(mobile.matches){
    previousFocus=row.querySelector("button");
    drawer(true);
  }
};
$("closeCalc").onclick=$("shade").onclick=()=>drawer(false);
document.addEventListener("keydown",e=>{if(e.key==="Escape" && !$("shade").hidden) drawer(false);});
mobile.addEventListener("change",()=>drawer(false));
$("shopChoice").onchange=()=>choose($("shopChoice").value);
$("keyword").oninput=filterJobs;
$("sort").onchange=$("available").onchange=filterJobs;
$("clock").onchange=()=>{liveClock=!$("clock").value;calendar();filterJobs();};
$("resetClock").onclick=()=>{liveClock=true;calendar();filterJobs();};
$("tip").oninput=$("fare").oninput=calculate;
$("resetCalc").onclick=()=>{$("tip").value=$("fare").value=0;setDone("4");};

function download(file,rows) {
  const csv=rows.map(row=>row.map(v=>{
    const s=String(v??"");
    return '"'+(/^\s*[=+@-]/.test(s)?"'":"")+s.replaceAll('"','""')+'"';
  }).join(",")).join("\r\n");
  const a=document.createElement("a");
  a.href=URL.createObjectURL(new Blob(["\uFEFF",csv],{type:"text/csv;charset=utf-8"}));
  a.download=file+"-"+today()+".csv";
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
}
$("jobCsv").onclick=()=>download("海湾城工价",[
  ["店铺","区域","工作时段","每班工钱（贝）","全做完（贝）","到店时间","能否上满一班","工价更新（北京）"],
  ...filtered.map(j=>[j.name,data.jobs.data.regions[j.region],j.text,j.pay,j.pay+10,$("clock").value,j.ready?"能":"否",bj(data.jobs.updated*1000).slice(0,16).replace("T"," ")])
]);

function spanStart() {
  const date=today();
  return {today:date,week:bj(now()-6*86400000).slice(0,10),month:date.slice(0,8)+"01",all:data.ledger.data.since}[period];
}
const fishList = row => row.items.map(i=>i.name+" × "+i.qty).join("、");
const pageSize=10;
function showLedger() {
  if(!active || !data.ledger) return;
  const d=data.ledger.data;
  const start=spanStart();
  const range=rows=>rows.filter(x=>x.date>=start && x.date<=today()).reverse();
  const shifts=range(d.pay), sales=range(d.sales), catches=range(d.catches), supplies=range(d.supplies||[]);
  const wage=sum(shifts,x=>x.wage), tip=sum(shifts,x=>x.tip);
  const gross=sum(sales,x=>x.amount), sold=sum(sales,x=>sum(x.items,i=>i.qty));
  const caught=catches.filter(x=>x.outcome==="上鱼").length;
  const bait=sum(catches,x=>x.estimate||0), coverage=catches.every(x=>x.estimate!=null);
  const chum=sum(supplies,x=>x.estimate||0), paid=sum(supplies,x=>x.paid||0);
  const landed=catches.filter(x=>x.outcome==="提前收竿").length;
  stats([["工钱与小费",number(wage+tip),"贝"],["卖鱼进账",number(gross),"贝"],["两项合计",number(wage+tip+gross),"贝"]]);
  const cards=[
    ["fish","卖出鲜鱼",sold+" 条",sales.length+" 笔出货 · "+money(gross)],
    ["pin","上鱼 / 收竿",caught+" / "+catches.length,landed+" 次提前收竿"],
    ["shell","扣饵料后估算",coverage?money(gross-bait-chum):"待核对","鱼饵 "+(coverage?number(bait):"待核对")+" · 窝料 "+money(chum)],
    ["shop","已结班次",shifts.length+" 班","工钱 "+number(wage)+" · 小费 "+money(tip)]
  ];
  $("overview").innerHTML=cards.map(([ic,title,value,sub])=>'<article class="panel"><h3>'+icon(ic)+title+'</h3><b>'+value+'</b><small>'+sub+'</small></article>').join("");
  const grouping={sales,catches,pay:shifts,supplies};
  listing=grouping[kind];
  index=Math.max(0,Math.min(index,Math.ceil(listing.length/pageSize)-1));
  $("ledgerCsv").disabled=!listing.length;
  const headings={sales:["成交时间","出货明细","收购点","实收"],catches:["收竿时间","结果","地点 / 用饵","参考饵费"],pay:["结算时间","店铺 / 时段","完成","工钱 + 小费","到手"],supplies:["记录时间","品名","数量","实付或估值"]}[kind];
  const item=r=>{
    if(kind==="sales") return [[fishList(r)],[r.shop],[money(r.amount)]];
    if(kind==="catches") return [[r.fish || r.outcome],[r.site||"未确认",r.bait||"用饵未确认"],[r.estimate==null?"—":money(r.estimate)]];
    if(kind==="supplies") return [[r.item,r.paid!=null?"采购":"打窝"],[r.qty+" "+r.unit],[(r.paid!=null?"实付 ":"约 ")+money(r.paid??r.estimate)]];
    return [[r.shop,r.start+"–"+r.end],[r.done+" / "+(r.done+r.missed)],[r.wage+" + "+r.tip],[money(r.wage+r.tip)]];
  };
  const subset=listing.slice(index*pageSize,(index+1)*pageSize);
  const table=subset.map(r=>'<tr>'+[[r.date.slice(5),r.time],...item(r)].map(([v,s],i)=>
    '<td data-name="'+headings[i]+'">'+escapeHtml(v)+(s?'<small>'+escapeHtml(s)+'</small>':"")+'</td>').join("")+'</tr>').join("");
  $("history").innerHTML=listing.length?'<table class="events"><thead><tr>'+headings.map(h=>'<th>'+h+'</th>').join("")+'</tr></thead><tbody>'+table+'</tbody></table>':'<div class="empty">这段时间没有'+types[kind]+'记录。</div>';
  $("pager").replaceChildren();
  if(listing.length>pageSize){
    for(const [label,direction] of [["上一页",-1],[(index+1)+" / "+Math.ceil(listing.length/pageSize),0],["下一页",1]]) {
      const b=document.createElement(direction?"button":"span");
      b.textContent=label;
      if(direction) {
        b.disabled=direction<0?!index:(index+1)*pageSize>=listing.length;
        b.onclick=()=>{index+=direction;showLedger();document.querySelector(".lists").scrollIntoView({block:"start"});};
      }
      $("pager").appendChild(b);
    }
  }
  const note={sales:"合并出售的鱼只计整笔成交价。",catches:"钓点按附近时段的海边到达记录推定，未确认的饵不估价。海草不计入上鱼数。",pay:"每笔工钱已计任务奖扣，小费另加。",supplies:"采购实付 "+money(paid)+"。打窝按用量估算 "+money(chum)+"，鱼饵消耗见逐竿鱼获。采购不重复计入消耗。"}[kind];
  $("bookFoot").textContent="统计自 "+(start<d.since?d.since:start)+"，共 "+listing.length+" 条。"+note;
  const family=new Map();
  for(const c of catches) if(c.fish) family.set(c.fish,(family.get(c.fish)||0)+1);
  const tally=Array.from(family).sort((a,b)=>b[1]-a[1]).map(([name,n])=>'<li>'+escapeHtml(name)+'<meter min="0" max="'+caught+'" value="'+n+'"></meter><b>'+n+' 条</b></li>').join("");
  const recent=new Map();
  for(const sale of sales) {
    if(sale.items.length!==1) continue;
    const {name,qty}=sale.items[0];
    if(qty && !recent.has(name)) recent.set(name,sale.amount/qty);
  }
  const rates=Array.from(recent).sort((a,b)=>b[1]-a[1]).map(([name,v])=>'<li>'+escapeHtml(name)+'<b>'+money(v)+' / 条</b></li>').join("");
  const baits=Object.entries(d.baits).sort((a,b)=>a[1]-b[1]).map(([name,v])=>'<li>'+escapeHtml(name)+'<b>'+money(v)+' / 竿</b></li>').join("");
  $("insights").innerHTML=(rates?'<div class="panel tips"><h3>'+icon("shop")+'最近成交单价</h3><ul class="tally">'+rates+'</ul><p>按所选日期内每种鱼最后一笔单独成交计算。混合出货只看总价。</p></div>':'')+
    '<div class="panel tips"><h3>'+icon("fish")+'鱼获分布</h3><ul class="tally">'+(tally||'<li>暂无已确认鱼获</li>')+'</ul></div>'+
    '<div class="panel tips"><h3>'+icon("shell")+'潮信渔具参考价</h3><ul class="tally">'+baits+'</ul><p>采价于 '+escapeHtml(d.priceDate)+'。按卖鱼收入减同期鱼饵和窝料消耗估算，未计路费、竿损。跨期出货会影响结果。账本每 5 分钟按需更新。</p></div>';
}
buttons("period",periods,period,key=>{period=key;index=0;toggleGroup("period",key,periods);showLedger();});
buttons("types",types,kind,key=>{kind=key;index=0;toggleGroup("types",key,types);showLedger();});
$("ledgerCsv").onclick=()=>{
  if(!active||!listing.length) return;
  const keys={
    sales:[["日期","时间","鱼获","收购点","成交贝"],r=>[fishList(r),r.shop,r.amount]],
    catches:[["日期","收竿时间","结果","鱼种","推定钓点","鱼饵","参考饵费"],r=>[r.outcome,r.fish,r.site,r.bait,r.estimate]],
    supplies:[["日期","时间","品名","数量","单位","采购实付","打窝估算"],r=>[r.item,r.qty,r.unit,r.paid,r.estimate]],
    pay:[["日期","时间","店铺","开始","结束","完成","漏单","工钱","小费","到手"],r=>[r.shop,r.start,r.end,r.done,r.missed,r.wage,r.tip,r.wage+r.tip]]
  };
  const [header,row]=keys[kind];
  download("听澜-"+periods[period]+"-"+types[kind],[header,...listing.map(r=>[r.date,r.time,...row(r)])]);
};
function clearPrivate() {
  active=false;
  listing=[];
  delete data.ledger;
  for(const id of ["overview","history","pager","insights","bookFoot"]) $(id).replaceChildren();
  $("ledger").hidden=true;
  $("access").value="";
  $("padlock").classList.remove("invisible");
}
function renderPage(){
  requestId++;
  requestInFlight=false;
  drawer(false);
  clearTimeout(timer);
  notice();
  calendar();
  page=location.hash==="#ledger"?"ledger":"jobs";
  const priv=page==="ledger";
  document.title="海湾手账 · "+(priv?"听澜账本":"全城工价");
  $("jobs").hidden=priv;
  $("private").hidden=!priv;
  $("ledger").hidden=!priv||!active;
  $("locked").hidden=!priv||active;
  $("padlock").classList.toggle("invisible",active);
  $("jobsLink").setAttribute("aria-current",priv?"false":"page");
  $("bookLink").setAttribute("aria-current",priv?"page":"false");
  $("title").textContent=priv?"听澜的账本":"全城零工价目表";
  $("stats").replaceChildren();
  $("status").textContent=priv&&!active?"私人账本":"正在同步";
  $("reload").classList.remove("turn");
  $("reload").hidden=priv&&!active;
  if(!priv&&data.jobs) showJobs();
  if(priv&&!active) $("stats").textContent="工资、小费与出货记录仅本人可见";
  if(priv&&active&&data.ledger) showLedger();
  refresh();
  window.scrollTo(0,0);
}
async function unlock(key) {
  $("loginError").textContent="";
  const submit=$("login").querySelector("button");
  submit.disabled=true;
  try {
    active=(await api("login",key.trim())).active;
    $("access").value="";
  } catch(e) {
    $("loginError").textContent=e.status===429?"尝试次数过多，请五分钟后再试。":e.status===403?"访问码不正确。":"暂时无法访问，请稍后重试。";
  } finally {
    submit.disabled=false;
  }
}
$("login").onsubmit=async e=>{e.preventDefault();await unlock($("access").value);if(active) renderPage();};
$("logout").onclick=async()=>{
  clearPrivate();
  renderPage();
  try {
    await api("logout","");
    if("BroadcastChannel" in window){
      const bus=new BroadcastChannel("tinglan-logout");
      bus.postMessage("logout");bus.close();
    }
    toast("已退出私人账本");
  } catch {notice("未能确认退出，请联网后重试或清除此站点的 Cookie。");}
};
if("BroadcastChannel" in window) {
  const exits=new BroadcastChannel("tinglan-logout");
  exits.onmessage=()=>{clearPrivate();if(page==="ledger") renderPage();};
}
$("reload").onclick=()=>refresh(true);
async function route() {
  const frag=location.hash;
  if(frag.startsWith("#entry=")){
    history.replaceState(null,"",location.pathname+"#ledger");
    await unlock(frag.slice(7));
  } else if(frag==="#ledger"){
    $("status").textContent="正在验证访问权限";
    try{if(!(await api("session")).active) clearPrivate(); else active=true;}
    catch {clearPrivate();}
  }
  renderPage();
}
window.addEventListener("hashchange",route);
window.addEventListener("pageshow",e=>{if(e.persisted) route();});
document.addEventListener("visibilitychange",()=>{if(!document.hidden) refresh();});
setInterval(()=>{
  const old=$("clock").value;
  calendar();
  if(page==="jobs" && liveClock && old!==$("clock").value) filterJobs();
},15000);
route();
