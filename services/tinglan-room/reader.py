#!/usr/bin/env python3
"""Read by a pinned SSH client over stdin. No HTTP port on the server."""
from pathlib import Path
from contextlib import closing
import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
import zlib

os.umask(0o077)
DATA=Path("/root/workspace/napcat/astrbot/data")
PD=DATA/"plugin_data"
DIAG=PD/"dafeiyu_dialogue"
BOOK=DIAG/"living.db"
NAT=PD/"dafeiyu_natural_chat/interaction.db"
GROWTH=DIAG/"personality_growth.db"
DRAW=PD/"astrbot_plugin_dafeiyu_draw"
ZONE=dt.timezone(dt.timedelta(hours=8))
OWNER_PIN="__BOUND_SESSION_SHA256__"
LABEL={"reading":"阅读","study":"自习","housework":"洗碗","exercise":"运动","visit_library":"到图书馆",
       "visit_bookstore":"逛书店","fishing":"钓鱼","shift":"下班","shift_task":"班上事件","cooking":"做饭",
       "meal":"吃饭","garden":"照料菜地","planting":"种植","harvest":"收获","purchase":"买东西","sale":"卖出物品",
       "visit":"到访","conversation":"与鱼友交流","invitation":"发出邀请","meeting":"和鱼友碰面","help":"帮忙",
       "gift":"送礼物","laundry":"洗衣服","cleaning":"打扫","yoga":"瑜伽","walk":"散步","journal":"写日记",
       "foot_tea":"喝茶","tea":"泡茶","foot_soak":"泡脚","hygiene":"洗漱","game":"玩游戏","rest":"休息",
       "art":"创作","work":"打工","fish":"鱼获","wear":"穿搭","peer":"鱼友","cast":"抛竿","read":"读书"}
TYPES={"wish":"心愿","goal":"长期目标","thread":"惦记的事","together":"共同计划","shared":"共同回忆",
       "thought":"念头","hunch":"猜想","hearsay":"听说","feeling":"感受",
       "joke":"默契","style":"穿搭心得","interest":"兴趣","explore":"想去的地方","friend":"鱼友印象","dream":"梦境"}
PROGRESS={"open":"进行中","idea":"想法","agreed":"已约定","paused":"暂停","done":"已完成","released":"放下","remember":"记下"}
def load(path,default=None):
    try:return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return default

def read(path,sql,*args):
    if not path.is_file() or path.resolve()!=path:return []
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1.6))as con:
        con.row_factory=sqlite3.Row
        con.execute("pragma busy_timeout=1600")
        con.execute("pragma query_only=on")
        return [dict(row)for row in con.execute(sql,args)]

def first(path,sql,*args):
    a=read(path,sql,*args)
    return a[0] if a else {}

def safe(s,n=175):
    if not isinstance(s,str):return ""
    if re.search(r"(?i)https?://|收件|手机号|银行卡|支付密码|验证[码链]|身份证|密钥|访问码|门牌|[A-Z0-9_\-+/]{28,}|微信号|token\b|\[CQ:|<system|authorization",s):
        return "涉及隐私，内容已隐藏"
    return re.sub(r"#\d+|(?<!\d)\d{6,}(?!\d)","…"," ".join(s.split()))[:n]

def clock(at,fmt="%Y-%m-%d %H:%M"):
    return dt.datetime.fromtimestamp(at,ZONE).strftime(fmt)if type(at)in (float,int)and 1e9<=at<4e9 else ""

def number(obj,k):
    v=obj.get(k) if isinstance(obj,dict) else None
    return v if type(v) in (float,int)else None

def key(*values):
    return hashlib.sha256(json.dumps(values,ensure_ascii=False,default=str).encode()).hexdigest()[:20]

def binding():
    wf=load(PD/"astrbot_plugin_fishworld/state.json",{})
    b=wf.get("binding")or{}
    who=str(b.get('sender_id') or '')
    origin=b.get("umo")
    if (not re.fullmatch(r"\d{5,13}",who) or origin!="dafeiyu-qq:FriendMessage:"+who or b.get('group_id')
            or hashlib.sha256(origin.encode()).hexdigest()!=OWNER_PIN):
        raise PermissionError('owner binding changed')
    return who,origin,wf

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a):return None

def scene():
    cfg=load(DATA/"config/astrbot_plugin_fishworld_config.json",{})
    token=cfg.get("watch_key","")
    if not token.startswith("fwr_"):return {}
    url="https://api.yuyuworld.com/v1/state"
    req=urllib.request.Request(url,headers={"Authorization":"Bearer "+token})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect).open(req,timeout=3) as reply:
            state=json.loads(reply.read(140000))
        date=dt.datetime.fromisoformat(state['time'])
        if date.tzinfo is None or not -10<=time.time()-date.timestamp()<130:return {}
        doing=[state.get("doing"),*(state.get("side") or [])]
        active=[dict(name=safe(x.get('name'),44),until=safe(x.get('until'),30))for x in doing if isinstance(x,dict)]
        outfit=state.get('outfit') or {}
        return dict(at=clock(date.timestamp()),where=safe((state.get('where')or{}).get('text'),84),
                    outfit=safe(outfit.get('name')or outfit.get('look'),100),look=safe(outfit.get('look'),180),
                    sky=safe((state.get('weather')or{}).get('sky'),20),temp=number(state.get('weather'),'temp'),
                    activity=active,money=number(state,"money"),body=safe((state.get('body')or{}).get('text'),96),
                    phase=safe(state.get("phase"),16),presence=safe(state.get("presence"),24))
    except Exception:return {}

def mood(wf,origin,now):
    viewer=hashlib.sha256(origin.encode()).hexdigest()[:24]
    ledger=wf.get("mood_journal")or{}
    current=wf.get("self_mood")or{}
    score=round(50+(current.get("score",50)-50)*(.5**(max(0,now-current.get('at',0))/21600)))
    points=[]
    cutoff=first(DIAG/"learning.db","SELECT at FROM privacy_barriers WHERE platform='dafeiyu-qq'").get("at",0)
    bind=hashlib.sha256(repr((origin,wf["key_hash"])).encode()).hexdigest()[:24]
    if ledger.get('binding')==bind:
        for p in ledger.get('points',[]):
            if p.get('at',0)<max(cutoff,now-7*86400):continue
            refs=[ledger.get('refs',{}).get(x,{}) for x in p.get('refs',[])]
            names=[safe(x.get('tone'),18)for x in refs if x.get('scope')==viewer and x.get('at',0)>=cutoff]
            if names:points.append([int(p["at"]),round(p["after"],1),"、".join(names[:3])])
    feelings=[]
    for x in (wf.get("self_mood_details")or{}).get("entries",[]):
        if x.get('scope')!=viewer or x.get("at",0)<cutoff:continue
        magnitude=x.get("strength",0)*(.5**(max(0,now-x.get("at",0))/(3600*{"短":2,"长":12}.get(x.get("span"),6))))
        if magnitude>=.5:feelings.append((magnitude,safe(x.get("tone"),18)))
    return dict(current=score,tone=max(feelings)[1]if feelings else "平静",points=points)

def labels():
    return {r['ref'] for r in read(BOOK,"SELECT ref FROM bookmarks")}

def shared_path(snapshot):
    """The owner sees only revisions the author has left open in her notebook."""
    path=snapshot.get("path",{})
    if not isinstance(path,dict) or path.get("share","open")!="open":return None
    result={k:safe(path[k],320) for k in ("why","focus","progress","setback","instead","change","tell","domain")
            if isinstance(path.get(k),str) and path[k]}
    if isinstance(path.get("steps"),list):
        result["steps"]=[safe(x,180)for x in path["steps"] if isinstance(x,str) and x]
    if isinstance(path.get("via"),str) and re.fullmatch("[0-9a-f]{20}",path["via"]):
        result["receipt"]="m"+path["via"]
    return result


def pages(origin):
    result=[]
    for p in read(BOOK,"""SELECT p.*,e.snapshot FROM pages p JOIN edits e ON e.page=p.id AND
                   e.rev=p.revision WHERE p.origin=? ORDER BY p.updated DESC""",origin):
        path=shared_path(json.loads(p["snapshot"]))
        if path is None:continue
        result.append(dict(ref=p['id'],kind=p["kind"],path=path,label=TYPES.get(p["kind"],"随记"),title=safe(p["title"]),
                      text=safe(p["step"]),state=PROGRESS.get(p["state"],""),date=clock(p["updated"]),
                      due=clock(p["due"]),evidence=safe(p["evidence"]),rev=p["revision"]))
    return result


def changes(who,origin):
    """Chronology of growth and creative work. World receipts stay in the original collection."""
    versions=[]
    past,_=growth(who,origin,versions)
    result=[dict(date=v['date'],title=v['action'],label='性格成长',state='第 '+str(v['rev'])+' 版',
                 text=v['reason'],source=v['label']) for v in versions]
    for item in past:
        if item.get("source")=="数字作品" or item['label']=='私人关系':
            result.append(dict(item,label='创作与阅读' if item['label']!='私人关系' else '相处与变化'))
    return result

def life_list(origin):
    moments=read(BOOK,"SELECT id,kind,label,detail,place,at FROM moments WHERE origin=? ORDER BY at DESC",origin)
    result=[]
    peers={}
    for x in moments:
        if x["kind"]=="peer":
            p=peers.setdefault((x["label"],x["place"]),dict(label="鱼友",title=safe(x["label"]),text=safe(x["detail"]),
               ref="f"+x["id"],date=clock(x["at"]),count=0))
            p['count']+=1
        elif x["kind"]!="cast" and not x["kind"].startswith("peer_"):
            result.append(dict(ref="m"+x["id"],label=LABEL.get(x["kind"],"生活"),title=safe(x["label"]),text=safe(x["detail"]),date=clock(x['at'])))
    return result,list(peers.values())


def friend_network(who,origin,wf):
    """Read only this owner's materialized, ID-free daily summaries."""
    epoch=first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")
    if epoch is None or not wf.get("key_hash"):raise PermissionError("missing scope")
    scope=hashlib.sha256("\n".join(map(str,(origin,wf["key_hash"],who,epoch))).encode()).hexdigest()[:20]
    row=first(BOOK,"SELECT payload,updated FROM friend_view WHERE origin=? AND epoch=? AND scope=?",origin,epoch,scope)
    if not row:return dict(nodes=[],legacy=[],ready=False)
    graph=json.loads(row["payload"])
    nodes=[]
    def history_fields(entry):
        speaker=entry.get("firstSpeaker")
        return dict(firstSpeaker=speaker if speaker in ("听澜","对方","同分钟") else "",
                    restored=number(entry,"restored"),added=number(entry,"added"))
    for p in graph["nodes"]:
        if not re.fullmatch("F[0-9a-f]{20}",p["ref"]):continue
        item={k:p[k] for k in ("ref","distinct","score","days","crew","mutual","met","sent","received","last","first","parts")}
        item.update(history_fields(p))
        item.update(name=safe(p["name"],20),level=safe(p["level"],10),impression=safe(p["impression"],16),
                    aliases=[safe(n,20)for n in p["aliases"]],timeline=[])
        for day in p["timeline"]:
            entry={k:day[k] for k in ("day","at","score","change","sent","received","crew","gift","invite","parts")}
            entry.update(history_fields(day))
            entry.update(channels=[v for v in day["channels"]if v in ("消息","留言","当面")],
                         feeling=safe(day["feeling"],16),note=safe(day["note"],54))
            item["timeline"].append(entry)
        nodes.append(item)
    legacy=[dict(name=safe(x["name"],20),count=x["count"],first=x["first"],last=x["last"],
                 reason=safe(x.get("reason",""),50)) for x in graph["legacy"]]
    review={k:number(graph["review"],k) for k in ("checked","matched","remaining","added","peers")} if "review" in graph else None
    if (binding()[2].get("key_hash")!=wf["key_hash"] or
            first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")!=epoch):
        raise PermissionError("changed scope")
    return dict(nodes=nodes,legacy=legacy,review=review,ready=True,now=int(time.time()),updated=clock(row["updated"]))

def growth(who,origin,editions=None):
    scopes=read(GROWTH,"select scope from growth_scopes where scope='global' or (origin=? and owner=?)",origin,who)
    timeline=[]
    traits=[]
    outcome={"completed":"已完成","interrupted":"被打断","failed":"未成功","not_completed":"未完成","abandoned":"主动放下"}
    for entry in scopes:
        scope=entry["scope"]
        group="全局成长"if scope=="global"else "私人关系"
        matches={}
        for row in read(GROWTH,"SELECT id,payload,at,reference FROM growth_experiences WHERE scope=? ORDER BY at DESC",scope):
            d=json.loads(row["payload"])
            what=LABEL.get(d.get("activity"),"相处" if scope!="global"else "生活")
            title=safe(d.get("summary") or d.get("activity_context")or d.get("nature") or what,220)
            desc=safe(d.get("condition")or d.get("nature"),210)
            item=dict(ref="g"+key(row["id"]),label=group,tag=what,title=title,
                      text=desc if desc!=title else "",date=clock(row["at"]),state=outcome.get(d.get("outcome"),""))
            if d.get('nature')=='verified_digital_work_not_physical_experience' or d.get('outcome')=='not_completed':
                kind={'reading':'阅读','exploring':'查阅资料','writing':'写作','drawing':'绘画'}.get(d.get('activity'),'作品')
                item.update(tag=kind,source='数字作品',title=safe(d.get('note'),175) or kind+'尝试',
                            text=safe(d.get('thought'),180),reflection=safe((d.get('reflection') or {}).get('insight'),180))
            elif d.get('nature')=='verified_fishworld_action':
                item.update(source='鱼世界历史' if json.loads(row['reference']).get('source')=='world_history' else '鱼世界回执',text='')
            elif scope!='global':
                item.update(source='当时的主观看法' if d.get('kind')=='subjective_relationship_view' else '已确认的相处偏好')
            matches[row["id"]]=item
            timeline.append(item)
        current=True
        for version in read(GROWTH,"select * from growth_versions where scope=? order by version desc",scope):
            if not set(json.loads(version["sources"])).issubset(matches):continue
            revision=[]
            for trait in json.loads(version["traits"]):
                sources=[matches[k]for k in trait["evidence_ids"]if k in matches]
                counter=[matches[k] for k in trait.get('counter_ids',()) if k in matches]
                row=dict(ref="t"+key(scope,trait["id"]),title=safe(trait["tendency"],400),text=safe(trait["when"],270),
                  balance=safe(trait.get("counterweight"),245),label=group,date=clock(version["at"]),sources=sources,
                  rev=version['version'],counter=counter,tag=safe(trait.get('area'),20) or ('私人相处' if scope!='global' else '个人倾向'))
                if current:traits.append(row)
                revision.append(dict(title=row['title'],text=row['text'],balance=row['balance'],tag=row['tag'],
                                     refs=[r['ref'] for r in sources],counter=[r['ref'] for r in counter]))
            if editions is None:break
            action={'rollback':'回到旧版','retired':'停止沿用','source_removed':'依据变化','growth':'成长复核'}.get(version['action'],'记录')
            editions.append(dict(label=group,rev=version['version'],date=clock(version['at']),active=current,
                reason=safe(version['reason'],240) if version['action']!='rollback' else '按指定版本恢复',action=action,items=revision))
            current=False
    return sorted(timeline,key=lambda t:t['date'],reverse=True),traits

def growth_private(who,origin):
    """Read current, attributed facts and corrections only. Do not expose a stale version as current."""
    db=DIAG/'learning.db'
    items={}
    anchors={}
    phase={'active':'当前记录','planned':'曾有计划','ongoing':'进行中','cancelled':'已取消','resolved':'已结束'}
    raw=read(db,'''SELECT l.id,l.kind,l.payload,l.version,l.updated,l.source_id,s.human_hash
        FROM learned l JOIN learning_sources s ON l.source_id=s.id AND l.owner=s.owner AND l.origin=s.origin
        WHERE l.owner=? AND l.origin=? AND s.revoked=0 AND l.status='current' AND s.mid NOT GLOB 'fishworld_*' ''',who,origin)
    for r in raw:
        d=json.loads(r['payload'])
        label={'preference':'偏好','event':'事件','fact':'事实'}.get(r['kind'],'相处')
        ident='l'+key(r['id'])
        items[ident]=dict(ref=ident,title=safe(d.get('summary'),160),text=safe(d.get('condition'),135),
            label=label,date=clock(r['updated']),rev=r['version'],state=phase.get(d.get('status'),'已记录'),earlier=[])
        anchors[(r['id'],r['version'],r['source_id'],r['human_hash'])]=ident
    for r in read(db,'''SELECT v.entity_id,v.version,v.updated,v.payload FROM learned_versions v
            JOIN learning_sources s ON s.id=v.source_id JOIN learned l ON l.id=v.entity_id
            WHERE s.owner=? AND s.origin=? AND l.owner=s.owner AND l.origin=s.origin AND s.revoked=0
            AND v.version<l.version AND s.mid NOT GLOB 'fishworld_*' ORDER BY v.version''',who,origin):
        ident='l'+key(r['entity_id'])
        if ident not in items:continue
        d=json.loads(r['payload'])
        items[ident]['earlier'].append(dict(date=clock(r['updated']),rev=r['version'],title=safe(d.get('summary'),155),
            text=safe(d.get('condition'),120),state=phase.get(d.get('status'),'当时记录')))
    for r in read(db,'''SELECT n.id,n.version,n.source_id,s.human_hash FROM relationship_notes n
            JOIN learning_sources s ON s.id=n.source_id AND s.owner=n.owner AND s.origin=n.origin
            WHERE n.owner=? AND n.origin=? AND n.status='active' AND s.revoked=0 ''',who,origin):
        anchors[(r['id'],r['version'],r['source_id'],r['human_hash'])]='view'
    return items,anchors


def recall_rows(who,origin,scope,privacy,items,excerpts):
    """Resolve receipts at read time. A trace alone never authorizes a private excerpt."""
    after=first(DIAG/'learning.db',"SELECT at FROM privacy_barriers WHERE platform='dafeiyu-qq'").get('at',0)
    now=time.time()
    traces=read(GROWTH,'''SELECT turn,at,offered,cited FROM growth_recalls WHERE scope=? AND privacy=?
            AND at>? ORDER BY at DESC LIMIT 40''',scope,privacy,after)
    proof={}
    if first(GROWTH,"SELECT 1 AS ok FROM sqlite_master WHERE type='table' AND name='growth_recall_sources'"):
        proof={(r['turn'],r['handle']):r for r in read(GROWTH,'''SELECT turn,handle,recorded,revision,signature
            FROM growth_recall_sources WHERE scope=? AND privacy=? AND turn IN
            (SELECT turn FROM growth_recalls WHERE scope=? AND privacy=? AND at>? ORDER BY at DESC LIMIT 40)''',
            scope,privacy,scope,privacy,after)}
    records=[];details={};available=set(excerpts)|set(items)
    aliases={};dates={}
    kinds={'long_term':'长期记忆','exchange':'私信','learned':'认知','episode':'往事',
           'life':'鱼世界经历','sent_world':'她分享过的经历','sent_work':'已送达的作品'}
    needed={h for t in traces for h,_ in json.loads(t['offered'])}
    for r in read(NAT,'''SELECT id,at FROM exchanges WHERE qq=? AND origin=? AND confirmed=1
            AND at>? AND message_id NOT GLOB 'fishworld_*' ''',who,origin,after):
        handle='memory-'+key(r['id'])
        if handle in needed:dates[handle]=clock(r['at'],'%Y-%m-%d')
    for r in read(PD/'astrbot_plugin_memory_system/memory_system.db',
            '''SELECT id,created_at,content FROM memories WHERE user_id=? AND session_id=? AND merged_into IS NULL
            AND created_at>? AND visibility IN ('private','session','shared','')''',who,origin,after):
        handle='r'+key(str(r['id']))
        if handle in needed and safe(r['content']):
            aliases[handle]='r'+key(r['id'])
            available.add(aliases[handle])
            dates[handle]=clock(r['created_at'],'%Y-%m-%d')
    def stamp(text):
        return hashlib.sha256(json.dumps(text,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    verified={}
    if any(h.startswith('s') for h in needed):
        path=PD/'dafeiyu_runtime/outgoing.db'
        for r in read(path,'''SELECT o.message_id,o.body,o.sent_at FROM outgoing o JOIN wire_share_receipts s
                ON o.qq=s.qq AND o.message_id=s.message_id WHERE o.qq=? AND o.source='fishworld'
                AND s.tag LIKE 'world:%' AND o.sent_at>? AND o.sent_at<=?''',who,after,now):
            h='s'+key('sent_world:'+str(r['message_id']))
            if h in needed and safe(r['body']):
                verified[h]=(r['sent_at'],stamp(r['body']),dict(ref=h,label='她当时分享的话',
                    title=safe(r['body'],450),date=clock(r['sent_at']),source='QQ 已送达 · 当时的说法'))
    if any(h.startswith('a') for h in needed):
        wf=binding()[2]
        ledger=wf.get('growth_actions') or {}
        world_scope=hashlib.sha256(json.dumps([wf['binding'],wf['key_hash']],sort_keys=True,
                                             separators=(',',':')).encode()).hexdigest()
        if ledger.get('scope')==world_scope:
            names={'reading':'看书','study':'自习','housework':'洗碗','exercise':'做运动',
                   'visit_library':'到了图书馆','visit_bookstore':'到了书店'}
            events=[(v,names[k]) for day in ledger.get('days',{}).values() for k,v in day.items() if k in names]
            for src in ('private_days','daily_notes'):
                events.extend(tuple(x) for x in ledger.get(src,[]) if isinstance(x,list) and len(x)==2)
            for when,what in events:
                if not (type(when)is int and after<when/1000<=now and when>=ledger.get('since',0)
                        and isinstance(what,str) and len(what)<=80 and safe(what)):continue
                ident='life:'+hashlib.sha256(f'{world_scope}|{when}|{what}'.encode()).hexdigest()[:24]
                h='a'+key(ident)
                if h in needed:
                    verified[h]=(when/1000,stamp(what),dict(ref=h,label='鱼世界经历',title=safe(what),
                        date=clock(when/1000),source='已核对当时的活动记录'))
    if any(h.startswith('p') for h in needed):
        pictures={x['ref'] for x,_,_ in photos(who,origin)}
        for r in read(DRAW/'works.db','''SELECT id,completed,description,presentation FROM works
                WHERE actor=? AND origin=? AND completed>? AND completed<=?''',who,origin,after,now):
            h='p'+key(str(r['id']))
            if h not in needed or h not in pictures:continue
            label='发过照片' if r['presentation']=='story_photo' else '发过画作'
            text=label+'，当时的创作要求（不证明画面细节）：'+(r['description'] or '')[:130]
            verified[h]=(r['completed'],stamp(text),None)
    for t in traces:
        cited=set(json.loads(t['cited']))
        offered=[]
        for h,kind in json.loads(t['offered']):
            data=proof.get((t['turn'],h),{})
            ident=aliases.get(h,h)
            visible=ident in available
            date=dates.get(h) or clock(data.get('recorded'),'%Y-%m-%d')
            if kind=='learned' and visible:
                item=items[ident]
                current=item.get('rev')
                visible=(data['revision']==current if data.get('revision') else item['date']<=clock(t['at']))
                if visible and not date:date=item['date'][:10]
            if h in verified:
                when,signature,detail=verified[h]
                visible=when==data.get('recorded') and signature==data.get('signature')
                if visible and detail:details[h]=detail
            offered.append([ident if visible else '',kinds.get(kind,'往事'),h in cited,date,visible])
        records.append(dict(date=clock(t['at']),offered=offered,used=len(cited)))
    return records,details


def growth_page(who,origin):
    def clock_version():
        return first(DIAG/'learning.db','SELECT epoch FROM context_privacy_clock WHERE id=1').get('epoch')
    privacy=clock_version()
    if type(privacy)is not int:raise PermissionError('privacy clock unavailable')
    scope='relationship:'+hashlib.sha256(json.dumps([who,origin],ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:32]
    versions=[]
    history,traits=growth(who,origin,versions)
    result=dict(history=history,traits=traits,versions=sorted(versions,key=lambda r:r['date'],reverse=True),
                themes=[],moments=[],reflections=[],recalls=[],topics={},styles={},knowledge={},updates=[],stats={})
    if not first(GROWTH,"SELECT 1 as ok FROM sqlite_master WHERE type='table' AND name='growth_network'"):
        if privacy!=clock_version():raise PermissionError('privacy changed')
        return result
    items,anchors=growth_private(who,origin)
    # A dated association need not be an excerpt admitted by the private memory page.
    excerpts={item['ref'] for item in links(who,origin)}
    result['excerpts']=sorted(excerpts)
    result['knowledge']=items
    result['updates']=sorted((r for r in items.values() if r['earlier']),key=lambda r:r['date'],reverse=True)
    by_ref={r['ref']:r for r in history}
    for code,label in [('global','全局成长'),(scope,'私人关系')]:
        valid={};source={}
        for row in read(GROWTH,'SELECT id,reference FROM growth_experiences WHERE scope=?',code):
            ref='g'+key(row['id'])
            if ref not in by_ref:continue
            valid[row['id']]=ref
            if code!=scope:continue
            r=json.loads(row['reference'])
            k=tuple(r.get(field) for field in ('entity_id','version','source_id','human_hash'))
            if k in anchors:
                source[ref]=anchors[k]
                by_ref[ref]['knowledge']=anchors[k]
        def ids(values):return [valid[k] for k in values if k in valid]
        row=first(GROWTH,'''SELECT g.body,g.updated FROM growth_network g JOIN growth_scopes s ON g.scope=s.scope
            WHERE g.scope=? AND g.epoch=s.epoch AND g.revision=s.revision
            AND (g.scope='global' OR (s.owner=? AND s.origin=? AND g.privacy=?))''',code,who,origin,privacy)
        if not row:continue
        view=json.loads(row['body'])
        result.setdefault('checked',[]).append(clock(row['updated']))
        for event in view['nodes']:
            ref=valid.get(event['id'])
            if not ref:continue
            item=by_ref[ref]
            item['area']=safe(event['area'],18)
            item['topic']=safe(event['topic'],18)
            item['angles']=[safe(k,12) for k in event.get('angles',[]) if isinstance(k,str)]
            if code==scope and ref in source and event.get('conversation'):
                item['verifiedChat']=True
                if event['conversation'] in excerpts:item['chatRef']=event['conversation']
            tones=[safe(t,14) for t in event.get('tones',())]
            notes=list(dict.fromkeys(safe(note.get(k),18) for note in event.get('reflections',())
                        for k in ('motive','outlook') if note.get(k)))
            if tones:item['feelings']='、'.join(tones)
            if notes:item['ideas']='、'.join(notes)
            if item.get('reflection') or tones or notes:
                result['moments'].append(ref)
        for t in view['themes']:
            refs=ids(t['ids'])
            if not refs:continue
            result['themes'].append(dict(label=label,topic=safe(t['topic'],18),area=safe(t['area'],18),
                stage=safe(t['phase'],16),days=t['days'],cases=t['cases'],first=t['first'],last=t['last'],
                refs=refs,supports=ids(t['supports']),contrasts=ids(t['contrasts']),pauses=ids(t['pauses'])))
        if code==scope:
            private=view.get('private',{})
            result['stats']=private.get('statistics',{})
            result['styles']=private.get('styles',{})
            for title,groups in private.get('topics',{}).items():
                result['topics'][safe(title,18)]={kind:[[ref,date] for ref,date in reversed(rows) if re.fullmatch(
                    r'(?:[lrp]|memory-)[0-9a-f]{20}',ref)] for kind,rows in groups.items() if kind in ('对话','记忆','认知','影像')}
        for r in read(GROWTH,'SELECT at,decision,note,links FROM growth_insights WHERE scope=? ORDER BY at DESC',code):
            linked=json.loads(r['links'])
            if not linked or not set(linked)<=valid.keys():continue
            info=json.loads(r['note'])
            result['reflections'].append(dict(label=label,date=clock(r['at']),refs=ids(linked),
                action={'hold':'保留看法','update':'有了变化','retire':'改变想法'}.get(r['decision'],'回顾'),
                details=[[txt,safe(info[k],210)]for k,txt in (('situation','情境'),('finding','发现'),('feeling','当时感受'),
                    ('alternative','另一种选择'),
                    ('changed_mind','改变想法'),('next_time','下次想试'),('reason','依据')) if info.get(k)]))
    result['moments'].sort(key=lambda ref:by_ref[ref]['date'],reverse=True)
    result['reflections'].sort(key=lambda r:r['date'],reverse=True)
    result['recalls'],result['recallDetails']=recall_rows(who,origin,scope,privacy,items,excerpts)
    if privacy!=clock_version():raise PermissionError('privacy changed')
    return result


def memories(who,origin):
    data=[]
    names={"user_fact":"本人事实","relationship":"相处","daily":"日常记忆","preference":"偏好"}
    methods={"auto":"对话整理","nightly":"每日归纳","manual":"本人指定"}
    for r in read(PD/"astrbot_plugin_memory_system/memory_system.db",
            "select id,content,type,source,created_at,importance,merged_into from memories where user_id=? and session_id=? order by created_at desc",who,origin):
        text=safe(r["content"],800)
        if not text:continue
        data.append(dict(ref="r"+key(r['id']),title=text,label=names.get(r["type"],"记忆"),
                    state="已合并" if r["merged_into"] else "",date=clock(r['created_at']),
                    source=methods.get(r["source"],"记忆系统")))
    return data

def links(who,origin):
    answer=[]
    for r in read(NAT,"""SELECT x.id,x.at,x.human,x.reply,h.facet FROM exchanges x JOIN owner_highlights h
         ON h.exchange_id=x.id WHERE x.qq=? AND x.origin=? AND x.confirmed=1 AND x.message_id NOT GLOB 'fishworld_*'
         AND h.importance>=7 AND x.at>?
         ORDER BY x.at DESC""",who,origin,first(DIAG/"learning.db","SELECT at FROM privacy_barriers WHERE platform='dafeiyu-qq'").get("at",0)):
        a=safe(r['human'],210)
        b=safe(r['reply'],320)
        if not a or not b or re.search("忘掉|删掉|删除|别记|不许记|忘记这个|隐私",a+b):continue
        answer.append(dict(ref="memory-"+key(r['id']),date=clock(r["at"]),label=safe(r["facet"],26),
                      title=a,text=b,source="已确认私聊"))
    return answer

def photo_source():
    if first(DRAW/"works.db","SELECT 1 AS ok FROM sqlite_master WHERE type='view' AND name='work_gallery'"):
        return "work_gallery"
    return "works"


def photos(who,origin):
    source=photo_source()
    variant="media_kind" if source=="work_gallery" else "'original' AS media_kind"
    for r in read(DRAW/"works.db",f"SELECT id,artifact,sha,description,completed,presentation,{variant} FROM {source} WHERE actor=? AND origin=? ORDER BY completed DESC",who,origin):
        name=r["artifact"]
        if not isinstance(name,str)or not re.fullmatch(r"drawing-[a-z0-9_-]{8,155}\.(?:png|jpg|webp)",name):continue
        folder=next((s for s in ("delivered","images")if (DRAW/s/name).is_file() and (DRAW/s/name).resolve()==DRAW/s/name),None)
        if not folder:continue
        yield dict(ref="p"+key(r['id']),date=clock(r["completed"]),label="生活照" if r["presentation"]=="story_photo" else "画作",
                   tag={"original":"原图","qq":"QQ 发送版","preview":"QQ 预览版"}[r["media_kind"]],
                   title=safe(r["description"],180)),(DRAW/folder/name),r['sha']

def command(*argv):
    return subprocess.run(argv,text=True,capture_output=True,timeout=8).stdout.strip()


def qq_contacts():
    """Read display names on this page only. No account IDs or API addresses leave the server."""
    config=DATA/"site-packages/dafeiyu/runtime/outbound.py"
    if not config.is_file() or config.resolve()!=config:raise ValueError("missing identity")
    account=re.search(r"""(?m)^BOT\s*=\s*['"]([1-9]\d{4,11})['"]""",config.read_text(encoding="utf8"))
    if not account:raise ValueError("unknown identity")
    bot=account[1]
    networks=json.loads(command("docker","inspect","-f","{{json .NetworkSettings.Networks}}","napcat-qq-"+bot))
    ips={str(x["IPAddress"])for x in networks.values()if x.get("IPAddress")}
    if len(ips)!=1:raise ValueError("ambiguous network")
    addr=ipaddress.IPv4Address(ips.pop())
    if not addr.is_private or addr.is_loopback or addr.is_link_local:raise ValueError("invalid network")
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect)
    def call(action):
        req=urllib.request.Request("http://"+str(addr)+":3000/"+action,b"{}",{"Content-Type":"application/json"})
        with client.open(req,timeout=3) as resp:
            data=json.loads(resp.read(2097152))
            if data.get("retcode")!=0:raise ValueError("unavailable")
            return data["data"]
    if str(call("get_login_info")["user_id"])!=bot:raise PermissionError("account changed")
    names={}
    for row in call("get_friend_list"):
        uid=str(row.get("user_id",""))
        if not re.fullmatch(r"[1-9]\d{4,11}",uid) or uid==bot:continue
        name=safe(row.get("remark") or row.get("nickname") or "",30).strip()
        if name in ("爸爸","听澜","陈听澜","涉及隐私，内容已隐藏") or re.search(r'\d{5}|[\u202a-\u202e\u2066-\u2069]',name):name=""
        names[uid]=name
    return names


REVIEW_KEY="private_replay_v1"


def bond_review_sets(con,cutoff):
    """Bind the one-time review to existing bond sources, without contact IDs in the marker."""
    rows=con.execute("""SELECT b.owner,b.source,b.exchange_id,b.at,b.day,b.adjustments,
              s.mid,s.human_hash,s.epoch,s.revoked
        FROM qq_bond_events b LEFT JOIN learning_sources s
        ON s.id=b.source AND s.owner=b.owner AND s.origin=b.origin
        WHERE b.origin='dafeiyu-qq:FriendMessage:'||b.owner AND b.at<=?
        ORDER BY b.owner,b.at,b.source""",(cutoff,))
    groups={}
    for row in rows:
        groups.setdefault(row[0],[]).append(tuple(row)[1:])
    for uid,entries in groups.items():
        if any(e[-1]!=0 for e in entries) or len({e[0] for e in entries})!=len(entries):continue
        mark=hashlib.sha256(json.dumps(entries,separators=(',',':')).encode()).hexdigest()
        yield uid,mark,len(entries),sum(bool(e[4]) for e in entries)


def bond_reviews(con):
    """A missing or obsolete marker must never hide a current score or infer a new review."""
    try:
        meta=dict(con.execute("SELECT k,v FROM qq_bond_meta WHERE k IN ('v1',?)",(REVIEW_KEY,)))
        if REVIEW_KEY not in meta:return {}
        cutoff=float(meta["v1"])
        stamps=json.loads(meta[REVIEW_KEY])
        if not clock(cutoff) or not isinstance(stamps,dict):return {}
        reviews={}
        for uid,mark,turns,changes in bond_review_sets(con,cutoff):
            counters=stamps.get(mark)
            if (not isinstance(counters,list) or len(counters)!=2 or
                    not all(type(n)is int for n in counters)):continue
            used,events=counters
            if 0<=events<=changes<=used<=turns and bool(events)==bool(changes):
                reviews[uid]=dict(turns=turns,used=used,events=events,changes=changes,through=clock(cutoff))
        # Keep the review usable with an older archive. Only aggregate counts
        # may leave this process, even for the owner's own corrections.
        if reviews and NAT.is_file() and NAT.resolve()==NAT:
            try:
                con.execute("ATTACH DATABASE ? AS transcript_store",(NAT.as_uri()+'?mode=ro',))
                corrections=con.execute("""SELECT x.qq,COUNT(*),SUM(t.complete<>t.observed)
                    FROM transcript_store.qq_transcripts t
                    JOIN transcript_store.exchanges x ON x.id=t.exchange_id
                    JOIN main.qq_bond_events b ON b.source=t.source AND b.owner=x.qq AND b.origin=x.origin
                         AND b.exchange_id=x.id AND b.at=x.at
                    JOIN main.learning_sources s ON s.id=t.source AND s.owner=x.qq AND s.origin=x.origin
                         AND s.mid=x.message_id AND s.human_hash=t.input_hash AND s.revoked=0
                    WHERE x.confirmed=1 AND x.origin='dafeiyu-qq:FriendMessage:'||x.qq AND x.at<=?
                    GROUP BY x.qq""",(cutoff,)).fetchall()
                for uid,count,extended in corrections:
                    if uid in reviews and 0<=extended<=count<=reviews[uid]['turns']:
                        reviews[uid].update(restored=count,extended=extended)
            except sqlite3.Error:
                pass
        return reviews
    except (KeyError,TypeError,ValueError,sqlite3.Error):
        return {}


def private_bonds(who):
    db=DIAG/"learning.db"
    try:
        names=qq_contacts()
        live=True
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
        names={}
        live=False
    def revision():
        return first(db,"SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")
    epoch=revision()
    if epoch is None:raise PermissionError("no privacy version")
    # Read the profiles and the small review counts in one consistent snapshot.
    if not db.is_file() or db.resolve()!=db:raise PermissionError("invalid learning database")
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=1.6)) as con:
        con.row_factory=sqlite3.Row
        con.execute("PRAGMA busy_timeout=1600")
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        profiles=con.execute("SELECT owner,summary,timeline FROM qq_bond_profiles "
                             "WHERE origin='dafeiyu-qq:FriendMessage:'||owner").fetchall()
        reviews=bond_reviews(con)
    people={}
    for item in profiles:
        uid=item["owner"]
        if not re.fullmatch(r'[1-9]\d{4,11}',uid):continue
        summary=json.loads(item["summary"])
        history=[]
        for t in json.loads(item["timeline"]):
            clean={k:t[k] for k in ("day","count","scores","step","change")}
            clean["reasons"]=[safe(x,48) for x in t.get("reasons",[])] if uid==who else []
            history.append(clean)
        people[uid]={k:summary[k]for k in ("days","turns","signals","scores","known","first","last")}
        people[uid]["history"]=history
        if uid in reviews and reviews[uid]["turns"]<=summary["turns"] and reviews[uid]["changes"]<=summary["signals"]:
            people[uid]["review"]=reviews[uid]
    entries=[]
    for uid in sorted(set(people)|set(names)|{who}):
        ref="Q"+key("private",OWNER_PIN,uid)
        name="爸爸" if uid==who else names.get(uid) or ("QQ 好友 " if uid in names or not live else "历史会话 ")+ref[-4:].upper()
        entries.append(dict(people.get(uid,{}),ref=ref,name=name,owner=uid==who,listed=uid in names))
    entries.sort(key=lambda p:(not p["owner"],-p.get("days",0),-p.get("turns",0),p["name"]))
    if revision()!=epoch:raise PermissionError("privacy version changed")
    return dict(people=entries,roster=live,total=len(names) if live else None)


def observe_health(now,origin):
    summary=first(BOOK,"select v from meta where k='checked'")
    review=json.loads(summary['v'])if summary else {}
    agg=read(BOOK,"SELECT kind,result,COUNT(*) n FROM signals WHERE at>? AND at<=? GROUP BY kind,result",now-86400,now)
    totals={r["kind"]+"_"+r["result"]:r["n"] for r in agg}
    # Keep the live counts and the timeline in the same 24-hour window, even
    # between background samples or during the first minutes after a restart.
    review["format"]=totals.get("format_invalid",0)
    review["format_local"]=totals.get("format_recovered_local",0)
    review["format_retry"]=totals.get("format_recovered_retry",0)
    review["format_recovered"]=review["format_local"]+review["format_retry"]
    trends=read(BOOK,"SELECT at,detail FROM signals WHERE kind='heartbeat' AND result='checked' ORDER BY at DESC LIMIT 64")
    recent=read(BOOK,"""SELECT kind,result,at,detail FROM signals WHERE at>? AND at<=?
            AND result IN ('invalid','rejected','prevented','not_sent','unconfirmed','failed',
                           'recovered_local','recovered_retry','reconsider') ORDER BY at DESC LIMIT 40""",now-86400,now)
    def issue(row):
        item=dict(kind=row["kind"],result=row["result"],at=clock(row["at"],"%m-%d %H:%M:%S"))
        if row["kind"]=="format":
            detail=json.loads(row["detail"])
            if detail.get("reason") in ("missing_reply","fields","json","reply","learning","duplicate","conflict","schema"):
                item["reason"]=detail["reason"]
            if type(detail.get("world"))is bool:item["channel"]="world" if detail["world"] else "private"
            elapsed=number(detail,"elapsed_ms")
            if elapsed is not None and 0<=elapsed<3600000:item["elapsed_ms"]=elapsed
        return item
    config=command('docker','inspect','--format','{{.State.Health.Status}}','dafeiyu-astrbot')
    timer=command('systemctl','show','--value','-p','ActiveState','dafeiyu-backup.timer')
    last=command('systemctl','show','--value','-p','Result','dafeiyu-backup.service')
    files=sorted(p for p in Path('/root/backups/dafeiyu').glob("dafeiyu-*.tar.gz") if re.fullmatch(r'dafeiyu-\d{8}-\d{6}\.tar\.gz',p.name)and p.is_file()and not p.is_symlink())
    fresh=files[-1].stat().st_mtime if files else 0
    return dict(server=config=="healthy",timer=timer=="active",backup=clock(fresh),copies=len(files),
        backup_ok=bool(fresh and 0<=now-fresh<26*3600 and last=="success"),free=round(shutil.disk_usage(DATA).free/(1024**3),2),
        summary=review,totals=totals,
        history=[dict(at=clock(r['at']),**json.loads(r['detail'])) for r in trends],
        issues=[issue(r) for r in recent])

def day_counts(origin,world,names,now):
    """The city's value is the first completion timestamp, not a count."""
    fields=lambda obj:obj if isinstance(obj,dict)else {}
    binding=fields(world.get("binding"))
    ledger=fields(world.get("growth_actions"))
    if binding.get("umo")!=origin or binding.get("group_id") or not world.get("key_hash"):return {}
    scope=hashlib.sha256(json.dumps([binding,world["key_hash"]],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if ledger.get("scope")!=scope:return {}
    active={}
    for source in ("history_days","days"):
        for day,events in fields(ledger.get(source)).items():
            for k,stamp in fields(events).items():
                if k not in names or type(stamp)is not int or not 0<ledger.get("since",0)<=stamp<=(now+5)*1000:continue
                if str(dt.datetime.fromtimestamp(stamp/1000,ZONE).date())==day:
                    active.setdefault(names[k],set()).add(day)
    return {name:len(days)for name,days in active.items()}


def activities(origin,wf):
    return sorted(day_counts(origin,wf,LABEL,time.time()).items(),key=lambda p:(-p[1],p[0]))

def kitchen(who,origin,wf):
    """Project the bound kitchen, without forwarding identifiers or raw city output."""
    def epoch():
        return first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")
    version=epoch()
    if type(version)is not int or not wf.get("key_hash"):raise PermissionError("missing scope")
    scope=hashlib.sha256(repr((origin,wf["key_hash"],version)).encode()).hexdigest()
    path=PD/"astrbot_plugin_fishworld/kitchen.db"
    if not path.is_file() or path.resolve()!=path:return {"ready":False}
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1.6))as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA busy_timeout=1600")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        row=db.execute("SELECT payload,updated FROM kitchen_home WHERE scope=? AND epoch=?",(scope,version)).fetchone()
        if not row:return {"ready":False}
        home=json.loads(row["payload"])
        entries=[]
        for event in db.execute("SELECT at,kind,name,qty,unit,amount,detail FROM kitchen_events WHERE scope=? AND kind NOT IN ('非食材','重复摘要') ORDER BY at DESC,rowid DESC",(scope,)):
            details=json.loads(event["detail"])
            entries.append(dict(date=clock(event["at"]),kind=safe(event["kind"]),name=safe(event["name"]),qty=event["qty"],
                unit=safe(event["unit"]),amount=event["amount"],detail=" · ".join(safe(details[k],32) for k in
                ("dish","guest","rating","skill","bundle") if details.get(k))))
    book=home["book"]
    pantry=book.get("pantry",{})
    seen=pantry.get("at")
    storage=home.get("storage",{})
    availability=book.get("available",{})
    recipes=[]
    for name,r in book.get("recipes",{}).items():
        stats=home["cooked"].get(name,{})
        status=availability.get("items",{}).get(name,{})
        recipes.append(dict(name=name,needs=r.get("needs"),season=r.get("season"),tool=r.get("tool"),minutes=r.get("minutes"),
            source=r.get("source") or ("厨房菜单" if r.get("code") or status else "做饭记录"),
            batch=r.get("batch"),learning=clock(r.get("learned")),last=clock(stats.get("last")),runs=stats.get("runs",0),
            good=stats.get("good",0),servings=stats.get("servings",0),skill=stats.get("skill"),milestone=stats.get("milestone"),
            taste=home["taste"].get(name),**dict(can=status.get("can"),missing=status.get("missing"),vessel=status.get("tool"))))
    images=[info for info,_,_ in photos(who,origin) if re.search(
        r"做饭|下厨|买菜|炒菜|做菜|煮面|盛饭|灶台|厨房|菜市场|食材|端菜|餐桌|饺子|饭菜|鱼汤|红烧|做晚饭|煎蛋|菜篮|厨艺|捧着碗|吃饭|晚餐|早饭",info["title"])]
    guests=[dict(name=safe(peer.split("#")[0],18),dish=safe(dish),taste=safe(fact[0]),date=clock(fact[1]))
            for peer,prefs in home["guests"].items()for dish,fact in prefs.items()]
    if epoch()!=version or binding()[2].get("key_hash")!=wf["key_hash"]:raise PermissionError("kitchen changed")
    return dict(ready=True,updated=clock(row["updated"]),checked=clock(seen),changed=bool(book.get("dirty")),
        storage=storage.get("rows",[]),stored=clock(storage.get("at")),free=storage.get("free"),stock=pantry.get("stock",{}),
        plates=pantry.get("plates",{}),unknown=pantry.get("unknown",[]),recipes=recipes,available=clock(availability.get("at")),
        events=entries,guests=guests,pictures=images,menu=home["menu"],buy=home["buy"],fish=home["fish"],tastes=home["taste"],
        offers=home["offers"],shops=book.get("hours",{}),estimate=home["estimate"],fishDishes=home["use_for"],
        cash=book.get("wallet",{}).get("amount"),cashAt=clock(book.get("wallet",{}).get("at")),
        regular=home.get("eaten",{}),catch=home["catch"])


def index(section,who,origin,wf):
    now=time.time()
    if section=="kitchen":return kitchen(who,origin,wf)
    if section=="friends":return friend_network(who,origin,wf)
    if section=="bonds":return private_bonds(who)
    if section=="home":
        thoughts=pages(origin)
        timeline,traits=growth(who,origin)
        media=sum(1 for _ in photos(who,origin))
        memories_total=first(PD/"astrbot_plugin_memory_system/memory_system.db",
             "SELECT count(*) n FROM memories WHERE user_id=? AND session_id=?",who,origin).get("n",0)
        plans=[{"title":safe(p.get("title"),76),"due":clock(p.get("due"))}for p in wf.get("world_plans",[]) if type(p.get("until"))in(float,int) and p['until']>now]
        return dict(at=clock(now),mood=mood(wf,origin,now),world=scene(),activity=activities(origin,wf),
            plans=plans,notes=[t for t in thoughts if t["kind"] in ("wish","goal","together","explore","thread","thought","interest") and t["state"] in ("已约定","进行中","想法","记下")],
            inner=[t for t in thoughts if t["kind"] in ("feeling","hearsay","hunch") and t["state"] not in ("放下","已完成","暂停")],
            recent=[dict(date=clock(m['at']),label=LABEL.get(m['kind'],'生活'),title=safe(m['label']),text=safe(m['detail']))
                    for m in read(BOOK,"SELECT at,kind,label,detail FROM moments WHERE origin=? AND kind NOT LIKE 'peer%' ORDER BY at DESC LIMIT 4",origin)],
            up=len(traits),growth=len(timeline),memories=memories_total,photos=media,
            newest=timeline[:4],day=clock(now,"%Y-%m-%d"),disabled=bool(wf.get("paused")),
            last_wake=clock(wf.get("last_wake")),heartbeat=clock((wf.get("heartbeat")or{}).get("at")))
    if section=="growth":
        return growth_page(who,origin)
    if section=="memory":return dict(memories=memories(who,origin),highlights=links(who,origin))
    if section=="album":
        cards=read(BOOK,"SELECT id,at,body FROM cards WHERE state='delivered' ORDER BY at DESC")
        entries=[m for m,p,sha in photos(who,origin)]
        count=first(DRAW/"works.db","SELECT count(*) n FROM works WHERE actor=? AND origin=?",who,origin).get("n",0)
        return dict(photos=entries,unavailable=max(0,count-len(entries)),cards=[dict(ref=c["id"],date=clock(c["at"]),
          label="来信",title=safe(json.loads(c["body"]).get("title"),35) or "听澜的来信",text=safe(json.loads(c["body"]).get("body")))for c in cards])
    if section=="life":
        collection,peers=life_list(origin)
        pages1=pages(origin)
        visible={p['ref'] for p in pages1}
        editions={}
        receipts={x['ref']:x for x in collection}
        selected=set()
        for r in read(BOOK,"select e.page,e.rev,e.at,e.snapshot from edits e join pages p on p.id=e.page where p.origin=? order by e.rev desc",origin):
            if r["page"] not in visible:continue
            obj=json.loads(r["snapshot"])
            path=shared_path(obj)
            if path is None:continue
            if path.get('receipt'):selected.add(path['receipt'])
            editions.setdefault(r["page"],[]).append(dict(rev=r["rev"],path=path,date=clock(r["at"]),title=safe(obj.get("title")),
                        text=safe(obj.get("step")),state=PROGRESS.get(obj.get("state"),"")))
        if selected-receipts.keys():
            for record in read(BOOK,"SELECT id,kind,label,detail,at FROM moments WHERE origin=? AND kind IN ('peer','cast')",origin):
                ref='m'+record['id']
                if ref in selected:
                    receipts[ref]=dict(ref=ref,date=clock(record['at']),label=LABEL[record['kind']],
                        title=safe(record['label']),text=safe(record['detail']))
        play=first(BOOK,"select title,round,score,updated from play where origin=?",origin)
        return dict(pages=pages1,collection=collection,peers=peers,editions=editions,activity=activities(origin,wf),
            changes=changes(who,origin),mood=mood(wf,origin,now),
            receipts={ref:receipts[ref] for ref in selected if ref in receipts},
            playing=dict(title=safe(play.get("title")),round=play.get("round"),score=play.get("score"),date=clock(play.get("updated")))if play else None)
    if section=="health":return observe_health(now,origin)
    raise ValueError("unknown section")


def portrait(who,origin,wf):
    """The authenticated owner sees only the active portrait. No public asset selector."""
    base=PD/"meme_manager"
    pack=base/"packs/tinglan-fishworld-chibi"
    epoch=first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")
    def read_image(path):
        if not path.is_file() or path.resolve()!=path or path.stat().st_size>1048576:raise ValueError()
        raw=path.read_bytes()
        if (not raw.startswith(b'\x89PNG\r\n\x1a\n') or raw[12:16]!=b'IHDR'
                or raw[16:24]!=b'\x00\x00\x01@\x00\x00\x01@'):raise ValueError()
        return raw
    if epoch is not None and wf.get('key_hash'):
        scope=hashlib.sha256("\n".join(map(str,(origin,wf['key_hash'],who,epoch))).encode()).hexdigest()[:20]
        try:
            row=first(BOOK,"SELECT title,slot,sha,at FROM room_avatars WHERE scope=? "
                      "ORDER BY at DESC,source DESC LIMIT 1",scope)
            if row:
                name,slot=row['title'],row['slot']
                if type(slot)is not int or not 1<=slot<=96 or not re.fullmatch(r'[\u3400-\u9fff]{1,16}',name):raise ValueError()
                file=base/'keyword_catalog.json'
                if not file.is_file() or file.resolve()!=file or file.stat().st_size>1048576:raise ValueError()
                entries=load(file,{})['images']
                paths=[k for k,info in entries.items() if info.get('title')==name and
                       re.fullmatch(r'memes/[a-z_]+/tinglan_'+f'{slot:03}'+r'\.png',k)]
                if len(paths)!=1:raise ValueError()
                blob=read_image(pack/paths[0])
                if hashlib.sha256(blob).hexdigest()!=row['sha']:raise ValueError()
                if first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")!=epoch:
                    raise PermissionError()
                return dict(title=name,slot=slot,chosen=True,at=clock(row['at'])),blob
        except (OSError,sqlite3.Error,KeyError,TypeError,ValueError,AttributeError):
            pass
    path=next((pack/'memes').glob('*/tinglan_087.png'))
    return dict(title="小骄傲",slot=87,chosen=False,at=""),read_image(path)


def photo_bytes(ref,who,origin):
    if ref=="cover":
        a,b,wf=binding()
        if (who,origin)!=(a,b):raise PermissionError()
        return portrait(who,origin,wf)[1]
    for info,where,sha in photos(who,origin):
        if ref!=info["ref"]:continue
        if not 0<where.stat().st_size<=20*1024**2:raise ValueError()
        raw=where.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=sha:raise ValueError()
        match=first(DRAW/"works.db",f"SELECT id FROM {photo_source()} WHERE actor=? AND origin=? AND artifact=? AND sha=?",who,origin,where.name,sha)
        if not match or "p"+key(match["id"])!=ref:raise ValueError()
        if binding()[:2]!=(who,origin):raise PermissionError()
        return raw
    raise ValueError()


def bookmarks(section,ref,enabled,who,origin):
    if type(enabled)is not bool or not re.fullmatch(r"[Lgrtmfp][0-9a-f]{14,20}|memory-[0-9a-f]{20}|card-[0-9a-f]{20}",ref):
        raise ValueError("invalid ref")
    if section=="memory":valid=memories(who,origin)+links(who,origin)
    elif section=="life":
        a,b=life_list(origin)
        valid=pages(origin)+a+b
    elif section=="album":valid=[m for m,_,_ in photos(who,origin)]
    elif section=="growth":
        a,b=growth(who,origin)
        valid=a+b
    else:raise ValueError("unknown source")
    if not any(r["ref"]==ref for r in valid):raise ValueError("unknown id")
    if not BOOK.is_file() or BOOK.resolve()!=BOOK:raise ValueError("not ready")
    with closing(sqlite3.connect(BOOK.as_uri()+"?mode=rw",uri=True,timeout=2)) as con,con:
        con.execute("PRAGMA busy_timeout=2000")
        row=con.execute("PRAGMA journal_mode").fetchone()
        if not row or str(row[0]).lower()!="wal":
            try:con.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:pass
        if enabled:con.execute("INSERT OR REPLACE INTO bookmarks VALUES(?,?,?)",(ref,section,time.time()))
        else:con.execute("DELETE FROM bookmarks WHERE ref=?",(ref,))
    return {"pinned":sorted(labels())}


def handle(req):
    who,origin,wf=binding()
    page=req["page"]
    if page in ("photo","thumb"):
        picture=photo_bytes(req.get("ref",""),who,origin)
        if (page=="photo" and req.get("ref")=="cover" and
                req.get("cover_sha256")==hashlib.sha256(picture).hexdigest()):
            # A zero-length picture acknowledges the caller's identical local cover.
            return b""
        if page=="thumb":
            # Only for on-demand private thumbnails. Do not publish or retain
            # derivatives. Process one at a time, at idle CPU priority.
            code=("import os,sys,io; os.nice(18); from PIL import Image; "
                  "img=Image.open(io.BytesIO(sys.stdin.buffer.read(20971520))); "
                  "assert img.width*img.height<18000000; img.thumbnail((440,440)); "
                  "img.convert('RGB').save(sys.stdout.buffer,'JPEG',quality=81)")
            preview=subprocess.run(['docker','exec','-i','dafeiyu-astrbot','python','-B','-c',code],
                     timeout=10,input=picture,capture_output=True)
            if preview.returncode or not preview.stdout.startswith(b"\xff\xd8"):raise ValueError("image")
            binding()
            return preview.stdout
        return picture
    if page=="pin":return bookmarks(req["section"],req["ref"],req["enabled"],who,origin)
    privacy=first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch")
    summary=index(page,who,origin,wf)
    if page in ("home","friends","bonds"):
        summary["avatar"]=portrait(who,origin,wf)[0]
    summary['pinned']=sorted(labels())
    if page in ("life","home","growth"):
        if type(privacy)is not int or privacy!=first(DIAG/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1").get("epoch"):
            raise PermissionError("privacy changed")
    if binding()[:2]!=(who,origin):raise PermissionError("binding changed")
    return summary


def serve():
    # A fixed command, a short allowlisted request, and a length-delimited
    # binary response. No API tokens or database paths cross the boundary.
    for data in iter(lambda:sys.stdin.buffer.readline(1024),b""):
        try:
            if not data.endswith(b"\n"):break
            body=handle(json.loads(data))
            raw=b"P"+body if isinstance(body,bytes)else b"J"+zlib.compress(json.dumps(body,ensure_ascii=False,separators=(",",":")).encode(),4)
        except Exception as error:
            raw=b"E"+type(error).__name__.encode()
        sys.stdout.buffer.write(len(raw).to_bytes(4,"big")+raw)
        sys.stdout.buffer.flush()


if __name__=="__main__":serve()
