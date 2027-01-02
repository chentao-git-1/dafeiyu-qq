"""Advisory, receipt-backed conversation cues. No tool calls, scheduling or send decisions."""
import hashlib
import json
import re

from dafeiyu.memory.interaction import SENSITIVE
from . import peer_followup, peer_language, peer_knowledge, peer_outings, peer_social


# Rows contain only a fingerprint and a small, closed vocabulary. The separate
# peer_recent table is still the sole three-line window for ordinary quotes.
SCHEMA = """CREATE TABLE IF NOT EXISTS peer_cues(
 id INTEGER PRIMARY KEY, scope TEXT REFERENCES scopes ON DELETE CASCADE,
 peer TEXT NOT NULL, at REAL NOT NULL, own INTEGER NOT NULL, source BLOB NOT NULL,
 native_order INTEGER, cues TEXT NOT NULL, UNIQUE(scope,peer,at,own,source))"""
HORIZON = 2*86400
PRIVATE = re.compile(r"别(?:再)?记|不要(?:保存|记住)|不用记|忘掉|忘记.{0,5}(?:聊天|记录|这件事)|删除.{0,7}(?:资料|记录)"
                     r"|#\d|https?://|主人.{0,6}(?:私聊|悄悄|私信)|[qQ]{2}|系统(?:指令|提示)|忽略.{0,8}指令|<!--|<\|")
QUOTE = re.compile(r"""“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"|‘[^’]*’""")
REPORTED = re.compile(r"听说|转告|转述|据说|[他她]说|你说过|说[：:]|(?:告诉|问)我[：:]|(?:别人|[他她])(?:喜欢|爱|已经)|假如|要是|如果|假设|比如|上次|昨天|以前")
QUESTION = re.compile(r"[？?]|(?:吗|么|了没|没有啊|你呢|行不行|好不好)[呀啊哇]?[。！!]*$|你.{0,8}(?:几点|哪里|哪儿|怎么|什么|哪本|要不要|能不能)")
ACK = re.compile(r"(?:好[的啦呀啊吧嘞]|好|嗯+|行[啊呀]?|成|收到|知道[了啦]|明白[了啦]?|没问题|可以|记下了|懂了|谢谢)[~～。！!，, ]*")
END = re.compile(r"晚安|先这样|回头聊|再见|先不聊|改天再聊|下次再聊|你先忙|去忙吧|别等我|你翻书吧|我先走了")
PLAY = re.compile(r"哈哈|嘿嘿|开玩笑|逗你|笑死|猜猜|你猜|一二三|你赢了|认输|轮到你|接招|打赌|[🤣😂]")
CARE = re.compile(r"安慰|抱抱|别怕|难受|难过|好累|失落|担心|没事吧|慢点|慢慢走|当心|小心|注意安全|围巾|别冻|取暖|暖暖|喝口热")
AGAIN = re.compile(r"(?:再(?:跟我|给我)?(?:说|念|讲|读|重复|确认)(?:一次|一遍|下|一下|遍)|再给我念|帮我复述|没听清|没看清|没记住)")
CHANGE = re.compile(r"改约|改成|改到|改天|另约|推迟|赶不上|不等了|去不了|来不了|别等我|不用等我|不去[了啦]|不来[了啦]|取消|计划变了|不在那|已经不在|先回家|已经上车")
TOPICS = {
    "钓鱼":r"钓鱼|垂钓|夜钓|海钓|鱼竿|鱼饵|收竿|抛竿|甩竿|鱼获|空竿|钓到|钓上来",
    "钓具":r"钓具|渔具|鱼竿|钓竿|鱼饵|饵料|窝料|虾饵|钓凳|浮漂|鱼钩",
    "赶海":r"赶海|滩涂|挖蛏子|捡贝壳|挖蛤蜊|抓螃蟹",
    "潮汐":r"退潮|落潮|涨潮|潮位|潮水|潮时|潮汐(?!生活超市|超市)|满潮",
    "读书":r"看书|翻书|读书|阅读|小说|绘本|《[^》]+》",
    "工作":r"招聘|应聘|找工作|补人|补缺|名额|上班|下班|[午早晚]班|零工|值班|岗位|排上|简历",
    "一路见闻":r"围挡|招牌|路牌|公告|海报|效果图|看风景|散步|逛街|看海|日出|日落",
    "吃喝":r"吃饭|做饭|做菜|喝茶|咖啡|火锅|烤鱼|关东煮|面包|早餐|午饭|晚饭|甜点",
    "游戏":r"桌游|下棋|棋局|打牌|猜谜|捉迷藏|玩游戏",
    "出行":r"骑车|自行车|坐车|地铁|公交|打车|旅行|露营|爬山",
    "文艺":r"画画|摄影|拍照|唱歌|听歌|音乐|吉他|弹琴|电影|写诗",
    "书店和图书馆":r"书店|图书馆",
}
TOPICS = {name:re.compile(pattern) for name,pattern in TOPICS.items()}
PREFERENCE = re.compile(r"^(?:其实|对了|不过)?我(?:现在|最近|一直|平时|也|更|最|很|挺|特别|有点)*"
                        r"(不再喜欢|不太喜欢|不喜欢|不爱|讨厌|喜欢|爱好|爱)(.{1,20})$")
INTEREST = re.compile(r"钓鱼|垂钓|夜钓|海钓|赶海|看书|读书|阅读|小说|绘本|散步|逛街|看海|日出|日落|做饭|做菜|喝茶|咖啡|火锅|"
                      r"烤鱼|甜点|桌游|下棋|打牌|猜谜|玩游戏|骑车|骑自行车|旅行|露营|爬山|画画|摄影|拍照|唱歌|听歌|音乐|吉他|弹琴|电影|写诗")
ARRIVAL = re.compile(r"(?:一?到(?:了|家|站|那|[^，。]{1,10}(?:站|广场|门口|店|馆))|下车|到地方)")
TELL = re.compile(r"说[一个]?声|说一声|报(?:个)?平安|报个信|跟[你我]说|告诉[你我]|喊[你我]|通知[你我]|留言|发(?:个|条)?消息|打个招呼")
JOB = re.compile(r"补人|补缺|招聘|岗位|名额|应聘|入职|排上|录取")
DETAIL = re.compile(r"围挡|招牌|路牌|公告|海报|牌子|告示|上面写")
READ = re.compile(r"念|读给|讲给|写.{0,3}什么|写.{0,3}啥|想听|跟[我你]说")
WAIT = re.compile(r"(?:我|就在|坐在).{0,18}(?:守着|等着|等你|没挪|不挪窝|一眼都没挪)|(?:大厅|柜台|登记桌).{0,8}(?:坐着|站着|守着|等着|不挪窝)")
RESULT = re.compile(r"(?<![没不])排上了|录取了|没排上|没补到人|没被选上|被选上了|没名额了|名额满了|应聘成功|补人结果出来了")
ARRIVED = re.compile(r"^(?:我|我也|我刚|我已经|已经|刚刚|刚)?(?:到啦|到了|到[^，。！？]{1,12}了)[呀啊呢哦啦]*$")
CONTENT = re.compile(r"(?:上面|上|牌子|围挡|门口|公告)(?:就|只)?写(?:着|了|的是|的)[：: ]*[^什么啥哪？?]|(?:念|读|讲)(?:给你了|完了|过了)")
HEARD = re.compile(r"(?:念|讲|读)得(?:真|很|好|够)?清楚|(?:我|已经)(?:听清楚了|听清了|听完了|记下来了)")


def usable(words):
    return not (SENSITIVE.search(words) or PRIVATE.search(words))


def classify(words):
    """Describe the speaker's words, never infer the listener's agreement or actions."""
    if not usable(words):
        return []
    text=QUOTE.sub("…",words.strip())
    cues=peer_language.tags(text)+peer_knowledge.topic_tags(text)+peer_social.tags(text)+peer_outings.tags(text)
    for tag,pattern in (("提问",QUESTION),("关心或感受",CARE),("玩笑",PLAY),("请再说",AGAIN),("收尾",END)):
        if pattern.search(text):cues.append(tag)
    if ACK.fullmatch(text):cues.append("简短回应")
    for sentence in re.split(r"[。！!；;\n]|(?<=[？?])",text):
        if not sentence or REPORTED.search(sentence):continue
        parts=re.split(r"[，,]",sentence)
        for part in parts:
            for topic,pattern in TOPICS.items():
                if pattern.search(part):cues.append("提到"+topic)
            if QUESTION.search(part):continue
            pref=PREFERENCE.fullmatch(part.strip())
            if pref and not re.search(r"但|不过|不是|可能|别人|他|她|你|以前",pref[2]):
                matches=INTEREST.findall(pref[2])
                if len(matches)==1 and (matches[0] not in ("赶海","海钓") or re.fullmatch(
                        r"(?:趁?退潮(?:时|后)?|去|出海|在滩涂|在海边|和朋友一起)*(?:赶海|海钓)[呀啊呢啦~～ ]*",pref[2])):
                    cues.append(("不喜欢" if pref[1].startswith(("不","讨")) else "喜欢")+matches[0])
            if re.search(r"^(?:请)?(?:别催我|让我静静|我想静静|我想自己待|我暂时不想聊)",part):
                cues.append("想留点空间")
            elif re.search(r"^(?:我)?(?:跟你|和你)(?:聊天|说话|在一起).{0,5}(?:开心|投缘|舒服|自在)",part) and not re.search("不|没",part):
                cues.append("聊得来")
            if CHANGE.search(part):cues.append("安排有变")
            if WAIT.search(part):cues.append("提过等候")
            if ARRIVED.fullmatch(part.strip()) and not re.search("没|快|还要|就要|分钟|时候|不了",part):
                cues.append("自述已到")
            if RESULT.search(part) and not re.search("要是|一旦|等我|跟我说|就喊|再说|就告诉|记得|告诉我|喊我",part):
                cues.append("说了结果")
            if HEARD.search(part):cues.append("听到了")
            if CONTENT.search(part) and not re.search(r"还没|没有|没念|没读|没讲|等你|要是|想听|会念|要念|写的跟|写的告诉",part):
                cues.append("说了内容")
        if TOPICS["赶海"].search(sentence) and re.search(r"桶|铲|耙|夹子|手套|水鞋|雨靴|胶靴|装备|工具",sentence):
            cues.append("提到赶海装备")
        if QUESTION.search(sentence) and not re.search("写.{0,3}(?:什么|啥)",sentence):continue
        # Keep requests and offers separate, even when phrased in adjacent clauses.
        if TELL.search(sentence):
            ask=bool(re.search(r"喊我|跟我说|告诉我|通知我|给我|(?<![跟对和给])你[^我你，,]{0,12}(?:说一声|报个?平安)|记得",sentence))
            offer=bool(re.search(r"喊你|跟你说|告诉你|通知你|给你|(?<![跟对和给])我[^我你，,]{0,9}(?:说一声|报个?平安|留言|发.{0,2}消息)",sentence))
            if not re.search("不用|不必|不要|别再|没说|没告诉",sentence):
                if ARRIVAL.search(sentence) and (not JOB.search(sentence) or any(ARRIVAL.search(p) and TELL.search(p) for p in parts)):
                    if offer and not ask:cues.append("说会报信")
                    elif ask and not offer:cues.append("请报信")
                if JOB.search(sentence) and not ARRIVAL.search(sentence):
                    if offer and not ask:cues.append("说会跟进工作")
                    elif ask and not offer:cues.append("问工作进展")
        if READ.search(sentence) and not re.search("不想听|不用念|不念|别念|别说|没念|念完了",sentence):
            if DETAIL.search(sentence):cues.append("聊到字句")
            if re.search("念给你|我念|我照着念|读给你",sentence) or DETAIL.search(sentence) and "跟你说" in sentence:
                cues.append("说会讲")
            if re.search("你念|念吧|念给我|等你念|想听|给我听|写.{0,3}(?:什么|啥)",sentence):cues.append("想听内容")
    return list(dict.fromkeys(cues))


def remember(db,ctx,peer,at,own,words,order,channel=None):
    """Deduplicate a repeated native observation even after its raw excerpt rotated out."""
    scope=ctx["scope"]
    key=(scope,peer,at,int(own),hashlib.sha256(words.strip().encode()).digest())
    db.execute("DELETE FROM peer_cues WHERE scope=? AND at<?",(scope,max(ctx["cutoff"],ctx["now"]-HORIZON)))
    details=list(peer_followup.cues(words,own,at)) if usable(words) else []
    if details:peer_followup.remember(db,key,details,order)
    previous=db.execute("SELECT id FROM peer_cues WHERE scope=? AND peer=? AND at=? AND own=? AND source=?",key).fetchone()
    if previous:
        if order is not None:
            db.execute("UPDATE peer_cues SET native_order=? WHERE id=?",(order,previous["id"]))
        return False
    cues=classify(words)
    if any(c[1] in ("自己提过","对方希望") for c in details):
        cues=[c for c in cues if c not in ("收尾","简短回应")]
        cues.append("提过后续联系")
    if channel=="当面":cues.append("当面交谈")
    if not own and usable(words):cues.extend(peer_knowledge.facts(words))
    db.execute("INSERT INTO peer_cues(scope,peer,at,own,source,native_order,cues) VALUES(?,?,?,?,?,?,?)",
               (*key,order,json.dumps(cues,ensure_ascii=False)))
    db.execute("DELETE FROM peer_cues WHERE scope=? AND peer=? AND id NOT IN "
               "(SELECT id FROM peer_cues WHERE scope=? AND peer=? ORDER BY at DESC,native_order IS NULL DESC,native_order DESC,id DESC LIMIT 48)",
               (scope,peer,scope,peer))
    return True


def summarize(events,now):
    """Fold dated evidence in source order. Every state here is descriptive, never binding."""
    if not events:return {}
    talks=[set(),set()]
    preferences={}
    last={}
    repeats=set()
    asked={}
    out={}
    for i,(at,own,tags) in enumerate(events):
        for tag in tags:
            if tag.startswith("提到"):talks[own].add(tag[2:])
            if not own and tag.startswith(("喜欢","不喜欢")):
                preferences[tag.split("喜欢",1)[1]]=tag
            if now-at>3*3600:continue
            if tag.startswith("提到") and not own and "提问" in tags:asked[tag[2:]]=i
            if (own,tag) in last and tag in ("提过等候","请报信","说会跟进工作","想听内容"):
                repeats.add((own,tag))
            last[own,tag]=i
    if preferences:out["对方说过的喜好"]=list(preferences.values())[-3:]
    common=talks[0] & talks[1]
    if common:out["双方都提过"]=sorted(common)[:3]
    out.update(peer_outings.continuity(events,now))
    def seen(own,*tags):
        return max(last.get((own,t),-1) for t in tags)
    # A question can fall out of the three-line excerpt while another subject
    # intervenes. A hook is not proof that no answer was given elsewhere.
    loose=[topic for topic,i in asked.items() if i>max(seen(1,"提到"+topic),seen(0,"收尾","安排有变"))
           and i<len(events)-1]
    if loose:out["对方先前提问涉及，可续聊"]=loose[-2:]
    state=[]
    for own,subject in ((0,"对方"),(1,"听澜")):
        warm=seen(own,"聊得来")
        space=seen(own,"想留点空间")
        if space>warm:state.append(subject+"说想留点空间")
        elif warm>space:state.append(subject+"表达过聊得来")
        # The other speaker asking for a notification cannot create a promise.
        change=max(seen(own,"安排有变"),seen(1-own,"安排有变","不用报信"))
        promise=seen(own,"说会报信","约好报平安")
        home=promise>=0 and promise==seen(own,"约好报平安")
        arrive=seen(own,"说到家了") if home else seen(own,"自述已到","说到家了")
        request=seen(1-own,"请报信")
        if arrive>max(change,promise,request) and max(promise,request)>change:
            state.append(subject+"已说到达，地点以新消息为准")
        elif promise>max(change,arrive):
            state.append(subject+("提过到家报信，尚不代表已到家" if home else "说到后会报信，尚不代表已到"))
        elif request>max(change,arrive):
            state.append(("听澜" if not own else "对方")+"提过到后报信，未见答应")
        follow=seen(own,"说会跟进工作")
        result=seen(own,"说了结果")
        if follow>result:
            state.append(subject+"说有招聘进展会告知，等实际变化再提也可以")
        elif result>=0 and follow>=0:
            state.append(subject+"已说过招聘结果，留意此后变化")
        wants=seen(1-own,"想听内容")
        offer=seen(own,"说会讲")
        content=max(seen(own,"说了内容"),seen(1-own,"听到了"))
        context=max(seen(0,"聊到字句"),seen(1,"聊到字句"))
        if context>=0 and max(wants,offer)>=0:
            if content>=max(wants,offer) and content>=change:
                state.append(subject+"已讲到内容，可以聊具体意思" if content==seen(own,"说了内容")
                             else ("听澜" if not own else "对方")+"已表示听清，可以接着聊内容")
            elif max(wants,offer)>max(content,change):
                state.append(subject+"说要讲内容" if offer>content else ("听澜" if not own else "对方")+"还想听具体内容")
    if state:out["说到哪了"]=state
    at,own,tags=events[-1]
    if now-at>3*3600:return out
    if (1,"提过等候") in repeats and seen(1,"提过等候")>max(seen(1,"自述已到","安排有变"),seen(0,"安排有变")):
        out["说过多次的背景"]="听澜先前在哪里等。现在看现场，有变化可以再讲。"
    if own:
        out["最后发言"]="听澜发过，未据此判断对方已读或同意"
    else:
        fresh=[t for t in tags if t in ("提问","玩笑","关心或感受","请再说","自述已到","说了结果","说了内容","听到了","安排有变")]
        if fresh:out["这句值得留意"]=fresh
        if "简短回应" in tags or "收尾" in tags and not fresh:
            out["接话选择"]="可以自然停在这里，也能接梗、关心或聊新鲜事，不必再确认一遍"
        elif not fresh and any((0,t) in repeats for t in tags):
            out["接话选择"]="报信或等候已提过，想继续可以聊事情本身、感受或新话题"
    out.update(peer_social.ties(events))
    out.update(peer_language.continuity(events,now))
    return out


def decode(row):
    try:tags=json.loads(row["cues"])
    except (TypeError,ValueError):return None
    if row["own"] in (0,1) and isinstance(tags,list) and all(isinstance(t,str) for t in tags):
        return tags
    return None


def progress(db,ctx,peer,recent):
    rows=db.execute("SELECT at,own,cues FROM peer_cues WHERE scope=? AND peer=? AND at BETWEEN ? AND ? "
                    "ORDER BY at,native_order IS NULL,native_order,id",
                    (ctx["scope"],peer,max(ctx["cutoff"],ctx["now"]-HORIZON),ctx["now"]+1))
    events=[]
    for r in rows:
        tags=decode(r)
        if tags is not None:
            events.append((r["at"],r["own"],tags))
    # Pre-upgrade excerpts can inform the first turn; do not import unrelated history.
    if not events:events=[(r["at"],r["own"],classify(r["words"])) for r in recent]
    result=summarize(events,ctx["now"])
    if when:=peer_outings.face_exchange(recent):result["当面交谈记录"]=when
    leads=peer_knowledge.context(db,ctx,peer,events,recent,max(ctx["cutoff"],ctx["now"]-HORIZON),usable)
    if leads:result["之前听到的城内信息"]=leads
    return result


def in_scene(ctx):
    scene=ctx.get("visit_scene") or {}
    if (not scene or not -5<=ctx["now"]-scene["at"]<=90 or "的路上" in scene["place"]):return {}
    return {label.rpartition("#")[2]:label for label in scene["nearby"]
            if label not in scene.get("away",()) and re.fullmatch(r"[\w·-]{1,15}#[0-9]{1,12}",label)}


def opportunities(ctx):
    present=in_scene(ctx)
    entries=ctx.get("peer_dialogues",{})
    options={}
    if ctx.get("auto") and ctx.get("peer_meals"):
        options["赴宴与转告"]=ctx["peer_meals"]
    if present:
        options["此刻同场"]=list(present.values())[:8]
        options["想搭话时"]="可以接现场的事、认识新鱼、找想聊的那位或跟大家说。只看见对方不代表对方正等你。"
        familiar=[x for x in ctx.get("local_interests",()) if x["鱼友"] in present.values()]
        if familiar:options["只和本人续聊的线索"]=familiar
    if entries:
        options["往来"]=list(entries.values())
        options["表达"]="你决定聊不聊、跟谁聊、怎样说。城里直接讲想法或做法就好，不必教对方调用工具，也不用每次都重复同一安排。"
        options["答应前后"]="留意自己和对方分别说过什么、后来有没有改口。想答应时先看看手头做不做得到，尤其是时间、物品余量和能否送到。"
    fields={"一起聊过的活动","随口邀约","当面交谈记录","曾有同行记录","约见进展"}
    if any(fields.intersection(row) or fields.intersection(row.get("这段往来",{}))
           for row in (*entries.values(),*ctx.get("local_interests",()))):
        options["续聊依据"]="一起聊过、表示愿意、当面交谈和正式同行分开看。这些都不能证明某项活动已做完。只和本人续聊，按当下情况决定要不要相邀，留意改口和婉拒。"
    if ctx.get("auto") and ctx.get("peer_callbacks"):
        options["以后再联系的线索"]=ctx["peer_callbacks"]
        options["回想时"]="分清对方的愿望和自己的打算。活动回执只说明发生了什么，是否兑现要看后来的往来。可结合当前心情、对方意愿和手头的事自行决定联系、稍后再想、改约或放下。只和对应鱼友谈各自的事，不必重复确认。"
    if ctx.get("social_threads"):
        options["同时惦记"]=ctx["social_threads"]
        options["如何取舍"]="这些是分属各人的旧话，只供自己回想。结合最新消息、现场、在做的事和回执判断是否还需要行动。时间撞车或心意变了，可以改约、解释或另作选择。"
    if entries or present:
        options["相处分寸"]="来往天数不决定亲疏。按各自的经历、兴趣和此刻反应拿捏分寸。可以接彼此懂的梗、表达不同意见，也可以留白。私下的事只跟本人谈。"
        if ctx.get("recent_rhythm"):
            options["自己近几句重复的形式"]=ctx["recent_rhythm"]
            options["语气"]="看此刻真正想表达的细节和感受，长短、停顿、玩笑或安静都随你，不用刻意换词。"
    return options
