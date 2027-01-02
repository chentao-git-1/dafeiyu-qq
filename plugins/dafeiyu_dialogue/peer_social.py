"""Descriptive FishWorld cues only. No send decisions, timers or additional transcripts."""
from collections import Counter
import re


# Extract only a closed vocabulary. The caller has removed quoted speech.
STYLE = {"破折号":r"——", "波浪尾音":r"[～~]", "应声开头":r"^(好嘞|好呀|好[，！]|行[，啊]|成[，啊])",
         "提下回或确认":r"下[回次]|说好了|记下了|记着了"}
TIMED_PICKUP = re.compile(r"(?:^|[，,。！!]|——)\s*我?\s*([01]?\d|2[0-3])[:：]([0-5]\d)\s*(?:就|再)?(?:下来|下楼|过去|去|来)接你(?!的|家|朋友|妹妹|弟弟|爸|妈)")
SIGNALS = {
    "说去接人":r"^我(?:这就|马上|等会儿?|现在|一会儿?)?(?:下楼|下来|过去|过来|去|来)接你(?!的|家|朋友|妹妹|弟弟|爸|妈)",
    "不用接了":r"不用.{0,3}接我|别.{0,3}来接|我自己上去|我已经进门|我进来了|我到你旁边了",
    "不接了":r"我(?:就|先)?不(?:去|来|下楼)?接你了|我没法.{0,4}接你",
    "说留东西":r"^我?(?:已经|专门|特意)?给你留(?:了|着|一|下)|^我[^不没]{0,6}留(?:了|着).{0,6}给你|我这就(?:端|递|拿)过来",
    "说再给":r"^我?下(?:回|次)(?:见面)?(?:我)?(?:再)?(?:给你(?!说|讲|看|打电话|发消息)|带给你|补上)|^我(?:再|这就|回头)(?:给你送|送过去|送来)",
    "免跑一趟":r"(?:不必|不用|别|不要|不)(?:再)?(?:专程|特意|专门)(?:再)?(?:跑|来|送|过来|回来)",
    "提到未收到":r"(?:没|未)(?:有)?(?:收到|拿到|送到|递到)|(?:礼物|蛋糕|花|实物).{0,8}没见着|还在我(?:身上|包里)",
    "提到收下":r"我(?:真|已经|刚|这回)?(?:收到了|拿到了|接到了|收下了)|(?:蛋糕|花|礼物|东西)(?:我)?(?:真|已经)?(?:收到了|收下了)",
    "说已没有":r"被(?:夹|吃|拿)光了|已经(?:分完|吃完)了|没剩下",
    "约好报平安":r"^(?:我一?到家(?:了)?(?:就|再)?|一?到家(?:了)?我(?:就|再)?)(?:说一声|报个?平安|告诉你|给你发消息)",
    "说到家了":r"^(?:我|我已经|我刚|已经)?到家[了啦咯][呀啊呢哦～~]*$",
    "不用报信":r"(?:不用|不必|别再)(?:再)?(?:报平安|报信|告诉我|到家说一声)",
}
SIGNALS = {k:re.compile(v) for k,v in SIGNALS.items()}


def tags(text):
    result=[k for k,p in STYLE.items() if re.search(p,text)]
    for s in re.split(r"[。！!；;\n]",text):
        if re.search(r"…|[?？]|吗|要不要|是不是|要不|你看|假设|比如|据说|转述|她让我|他让我|你让|你叫|之前|本想|原本|你不是"
                     r"|要是|如果|假如|听说|说过|你说|他说|她说|转告|昨天|上次|本来|以为|可能|打算|准备|能不能",s):
            continue
        if re.match(r"^\s*(?:好[呀啊嘞的]?|成|行|嗯)[，, ]+一?到家就(?:说一声|报个?平安|告诉你|给你发消息)",s):
            result.append("约好报平安")
        for clause in re.split(r"[，,]|——",s):
            clause=clause.strip()
            if re.search(r"没给你|不给你|没说|没打算|不想|不一定|不再给|不用给|别给|以为|让你|让他|让她",clause):
                continue
            if TIMED_PICKUP.match(clause):result.append("说去接人")
            speech=bool(re.search(r"消息|留言|口信|电话|回信|通知|回复|短信|回音|信号|邮件|地址|联系方式|座位|位置|名额",clause))
            for key,pattern in SIGNALS.items():
                if speech and key in ("说留东西","说再给","提到未收到","提到收下"):continue
                if pattern.search(clause):result.append(key)
    return list(dict.fromkeys(result))


def ties(events):
    """Describe interactions within this pair without assigning friendship levels."""
    mutual=set()
    previous=None
    for at,own,cues in events:
        if previous:
            t,side,prior=previous
            if own!=side and at-t<=900:
                mutual.update(set(prior).intersection(cues,("玩笑","关心或感受")))
        previous=at,own,cues
    out={}
    if mutual:out["两人相邻发言都出现过"]=sorted(mutual)
    last=events[-1]
    if "玩笑" in mutual and not last[1] and set(last[2])&{"遇到困难","想留点空间","关心或感受"}:
        out["当前分寸"]="留意这次的心情和边界，过去能接梗不表示此刻也合适"
    return out


def threads(events):
    """Values describe statements. Acknowledgments may refer to different gifts."""
    notes={}
    missing=False
    for at,own,cues in events:
        tags=set(cues)
        if own and "说去接人" in tags:notes["接人"]=(at,"说过要去接，核对手头活动和路程")
        if ("当面交谈" in tags and "说去接人" not in tags) or (own and "不接了" in tags) or (not own and tags&{"不用接了","安排有变"}):
            notes.pop("接人",None)
        if own and "约好报平安" in tags:notes["报信"]=(at,"提到到家报信，核对实际行程和已发消息")
        if (own and "说到家了" in tags or not own and "不用报信" in tags):
            notes.pop("报信",None)
        if own and tags&{"说留东西","说再给"}:
            notes["物品"]=(at,"提过留东西或再给，份数和交付看当前库存、餐桌和交接回执")
        if "提到未收到" in tags:
            missing=True
            notes["物品"]=(at,"提到未收到，分清每件物品的交接结果")
        elif not own and "提到收下" in tags:
            if missing:
                notes["物品"]=(at,"对方提过收下，若有多件可分别核对，不据此重送")
            else:
                notes.pop("物品",None)
            missing=False
            notes.pop("行程",None)
        elif own and "说已没有" in tags:
            missing=False
            notes.pop("物品",None)
        if "免跑一趟" in tags:
            notes["行程"]=(at,("自己说过" if own else "对方提过")+"不用专程跑，改主意时可以说明缘由")
    return notes


def rhythm(events):
    counts=Counter()
    for _,_,cues in events:
        counts.update(set(cues).intersection(STYLE))
    return [k for k in STYLE if counts[k]>=2]
