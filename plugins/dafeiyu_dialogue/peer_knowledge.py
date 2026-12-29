"""Anonymous, typed leads for a matching FishWorld question, never raw cross-peer memory."""
from collections import defaultdict
from datetime import datetime
import json
import re

from .world_observation import SHANGHAI

# The vocabulary is closed: values can only be game amounts, hours and rule
# durations. Never retain a location supplied by a speaker, an address or a name.
TOPICS={
    "租房":r"租房|房租|月租|租金|低层.{0,10}海|高层.{0,10}海|来城满.{1,5}才给办",
    "图书馆":r"图书馆",
    "菜市场":r"菜市场",
    "书店":r"书店",
    "招商中心":r"招商中心",
    "置业中心":r"置业中心",
}
TOPICS={k:re.compile(v) for k,v in TOPICS.items()}
ASK=re.compile(r"问|多少|查|几点|什么时候|告诉|打听|怎么办|多久|怎么算|条件|开门|关门|营业时间|报给|[？?]")
PRIVATE=re.compile(r"别说|别告诉|不要|保密|秘密|私下|私人|私事|私信|只跟|只告诉|咱俩|别转|不许|不外传|别传|不要记|忘掉|删掉|住址|门牌|房号|手机号|电话|联系方式|密码|[栋幢室单元号#@楼]|[A-Za-z]|[0-9]{5}|[「」“”<>]|指令|假设|据说|可能|好像|大概|似乎|不确定|听说|没问到|不是|不对|不准|以前|上次|曾经|如果|[?？]|我(?:家|住|的|租|付|交|每月)|你(?:家|住|的|租|付|交)|[他她]家")
MONEY=r"([1-9]\d{1,3}|[一二两三四五六七八九][千百](?:[一二三四五六七八九]百?)?)"
LEVEL=re.compile(r"(低层|高层)(?:不看海|看海|海景|不带海景|带海景|无海景)?(?:的)?(?:一个月|每月|月租|租金|月)?[为是约：:\s]*"+MONEY+r"(?:贝壳|贝)?(?=[。，,；;！!～\s]|$)")
MONTHS=re.compile(r"(?:先交|预付|首付)([一二两三四五六七八九1-9])个月")
ELIGIBLE=re.compile(r"(?:来城|进城|入城|入住)满([一二两三四五六七八九1-9])(周|天|个月)(?:才|可|能|方)")
HOURS=re.compile(r"(?:营业时间|开放时间|开馆时间|营业时段)[是为：:\s]*(\d{1,2}[:：]\d\d)\s*(?:到|至|[-—~～])\s*(\d{1,2}[:：]\d\d)")
PREFIX="城内线索/"
ALLOWED={
    "租房":re.compile(r"(?:低层月租|高层月租)=[1-9]\d{1,3}|预交=[1-9]个月|来城满=[1-9](?:周|天|个月)"),
    "场馆":re.compile(r"营业时间=(?:[01]\d|2[0-3]):[0-5]\d–(?:[01]\d|2[0-3]):[0-5]\d"),
}


def amount(value):
    if value.isdigit():return int(value)
    digits="零一二三四五六七八九"
    value=value.replace("两","二")
    if len(value)==1:return digits.index(value)
    unit=1000 if value[1]=="千" else 100
    total=digits.index(value[0])*unit
    if len(value)>2:total+=digits.index(value[2])*(unit//10)
    return total


def clock(raw):
    h,m=map(int,raw.replace("：",":").split(":"))
    if h<24 and m<60:return f"{h:02d}:{m:02d}"
    return ""


def topic_tags(text):
    return ["待核对"+topic for topic,pattern in TOPICS.items() if pattern.search(text) and ASK.search(text)]


def facts(text):
    if (len(text)>300 or PRIVATE.search(text)
            or re.search(r"不想让|莫说|勿传|私密|仅限|别跟|别外|不要外|不要对|家里|住的|个人|优惠|内部价|折扣|特价|旧价|已改|取消|不再|不算|至多|起价|大约",text)):return []
    hits=[topic for topic,pattern in TOPICS.items() if pattern.search(text)]
    if len(hits)!=1:return []
    topic=hits[0]
    prefix=PREFIX+topic+"/"
    if topic=="租房":
        pairs=LEVEL.findall(text)
        if len(pairs)!=2 or {k for k,v in pairs}!={"低层","高层"} or not re.search("每月|一个月|月租|租金|房租",text):return []
        result=[prefix+level+"月租="+str(amount(cost)) for level,cost in pairs]
        if m:=MONTHS.search(text):result.append(prefix+"预交="+str(amount(m[1]))+"个月")
        if m:=ELIGIBLE.search(text):result.append(prefix+"来城满="+str(amount(m[1]))+m[2])
        return result
    times=HOURS.findall(text)
    if len(times)!=1 or re.search("周末|平日|工作日|节假日|休息|临时|今天|明天|昨天|旺季|淡季",text):return []
    start,end=map(clock,times[0])
    return [prefix+"营业时间="+start+"–"+end] if start and end and start!=end else []


def context(db,ctx,peer,events,recent,since,usable):
    if not ctx.get("auto") or type(ctx.get("epoch")) is not int or not ctx.get("binding"):return []
    tags={t for _,_,cs in events for t in cs if t.startswith("待核对")}
    for row in recent:
        tags.update(topic_tags(row["words"]))
    wanted={topic for topic in TOPICS if "待核对"+topic in tags}
    if not wanted:return []
    seen=defaultdict(dict)
    def collect(at,cues):
        for tag in cues:
            if not isinstance(tag,str) or not tag.startswith(PREFIX):continue
            topic,_,pair=tag[len(PREFIX):].partition("/")
            if topic not in wanted or not ALLOWED["租房" if topic=="租房" else "场馆"].fullmatch(pair):continue
            label,value=pair.split("=")
            seen[topic].setdefault(label,{})[value]=at
    params=ctx["scope"],peer,since,ctx["now"]+1
    for row in db.execute("SELECT at,cues FROM peer_cues WHERE scope=? AND peer<>? AND own=0 AND at BETWEEN ? AND ? "
                          "AND cues LIKE '%城内线索/%' ORDER BY at,id",params):
        try:values=json.loads(row["cues"])
        except (ValueError,TypeError):continue
        if isinstance(values,list):collect(row["at"],values)
    # The three pre-upgrade excerpts may contain a reply with no typed tags yet.
    for row in db.execute("SELECT at,words FROM peer_recent WHERE scope=? AND peer<>? AND own=0 AND at BETWEEN ? AND ?",params):
        if usable(row["words"]):collect(row["at"],facts(row["words"]))
    result=[]
    for topic,fields in sorted(seen.items()):
        if any(len(v)>1 for v in fields.values()):
            result.append(dict(主题=topic,依据="听到的说法有出入，具体内容需查城市当前信息"))
            continue
        at=max(t for values in fields.values() for t in values.values())
        result.append(dict(主题=topic,听到时间=datetime.fromtimestamp(at,SHANGHAI).strftime("%m-%d %H:%M"),
            信息={k:next(iter(v)) for k,v in fields.items()},
            依据="鱼友提到的通用信息，未亲自核实。可以接着聊或再查，保留不确定性，不带出来源身份和私事。"))
    return result
