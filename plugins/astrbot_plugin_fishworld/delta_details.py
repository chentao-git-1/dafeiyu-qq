"""Reconcile only dated, native city facts. Quoted mail and history never set a fact."""
import re

# Delta-only notices are visible on this turn and never stored as stable facts.
BULLETIN = re.compile(r"(?:城市|本地|市政|社区|广场|街区|附近|今日|节日|节庆|店铺|菜地|鱼塘|好友|市场|活动|交通|天气)"
                      r"(?:动态|消息|快讯|公告|提醒|通知|预告|新闻|见闻|提示|播报|预警|变化|近况|简讯|日程|情报)")
EXTRA = frozenset(("公告","城里","新鲜事","最近动态","本周活动","新活动","通知","近况","新见闻","未读留言",
                   "城里请的席","请的席","新好友","市集","新玩法","新地点","节气","日历","季节","节日","路上遇见",
                   "当前体感","店内通知","可参加的活动","地里","新动态","今日天气预报","已有消息","来信","新来信"))
RISK = re.compile(r"^[>·]|[<>\r\n]|(?:^|\s)after[:：]|——|#\d|(?:你在|在做|同时|钱包|身体|穿着|能做)[：:]")
MEASURE = re.compile(r"(?:体感)?(正合适|还好|舒适|舒服|闷热|暖和|凉快|凉爽|偏冷|偏热|(?:有点|很|非常|太)?[冷热冻暖凉](?:了)?)"
                     r"(?:（(?:屋里|室内|室外|外面)[^（）\n]{0,18}?(?:°C?|℃)）)?[。！]?")
END = re.compile(r"(?:你)?(.{1,24}?)(?:已经)?(?:结束了|完成了|做完了)[。！]?")
START = re.compile(r"(?:你)?(?:同时)?开始了?\s*(.{1,24}?)[。！]?")


def notice(line):
    key,sep,value=line.replace(':','：',1).partition("：") if '：' not in line else line.partition("：")
    key=key.strip()
    if not sep or not value.strip() or len(value)>400 or RISK.search(value):return False
    if "world_" in value and not (key in ("城里请的席","请的席") and "world_do" in value and "feast-signup" in value):
        return False
    return key in EXTRA or bool(BULLETIN.fullmatch(key))


def feeling(value):
    value=re.sub(r"^(?:体感[：:]?\s*)?(?:现在|变成了|变得|变为|变成)?\s*","",value.strip())
    m=MEASURE.fullmatch(value)
    return m[1] if m else ""


def reconcile_body(fields,statements,current):
    """Use the last dated feeling without discarding hunger, fatigue or sleep."""
    if not statements:return True
    last=statements[-1]
    if any(t>last[0] for t,_ in statements):return False
    value=feeling(last[1])
    body=fields.get("身体","")
    if not value:
        return (fields.get("体感",last[1])==last[1] and ("体感" not in body or last[1] in body))
    if "体感" in current and feeling(fields["体感"])!=value:return False
    parts=[s.strip() for s in body.split("·")]
    slots=[i for i,s in enumerate(parts) if s.startswith("体感")]
    if len(slots)>1 or not slots and "体感" in body:return False
    if slots:
        i=slots[0]
        if feeling(parts[i])!=value:
            if "身体" in current or not feeling(parts[i]):return False
            # The old temperature (if present) belongs to the prior observation.
            parts[i]="体感"+value
            fields["身体"]=" · ".join(parts)
    if "体感" not in current:
        fields["体感"]=value
    return True


def reconcile_timeline(entries,fields,footer,place,options,header):
    """A named start/end can be reconciled only with a current scene and options."""
    reset=False
    for body in entries:
        if RISK.search(body) or "world_" in body:return None
        if body.startswith(("体感：","体感:")):
            tag=feeling(body[3:])
            if not tag or tag!=feeling(fields.get("体感","")):return None
            continue
        if body.startswith(("天气：","天气:")):
            value=body[3:].strip()
            if not value or value not in header or value not in footer:return None
            continue
        if not place or len(options)!=1 or "同时" in fields or "同行" in fields:return None
        label=fields.get("在做","").partition("（")[0].strip()
        if (m:=END.fullmatch(body)) and m[1]==label and label and "在做：" not in footer:
            fields.pop("在做",None)
            reset=True
        elif (m:=START.fullmatch(body)) and label and label==m[1] and "在做："+label in footer:
            reset=True
        elif body.rstrip("。！") in ("到达"+place,"到达了"+place,"回到"+place,"到了"+place,"你到了"+place):
            # Validation of the footer location against the cached own location happens first.
            if label:return None
            reset=True
        else:
            return None
    return reset
