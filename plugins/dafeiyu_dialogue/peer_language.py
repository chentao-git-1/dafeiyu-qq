"""FishWorld text rendering and advisory progress on a shared topic."""
from collections import Counter
import re

from dafeiyu.initiative.stickers import MARK


def render(words):
    """Carry the selected expression as a stage direction on a text-only channel."""
    if not isinstance(words,str) or "〔" not in words:return words
    def direction(m):
        name=m[2].strip().removeprefix("QQ_").strip()
        return "（"+(name or m[2])+"）"
    return MARK.sub(direction,words)


def prepare(tool,args):
    if (getattr(tool,"mcp_server_name",None)=="fish-world" and getattr(tool,"name",None)=="world_say"
            and isinstance(args,dict) and isinstance(args.get("text"),str)):
        args["text"]=render(args["text"])


DETAILS={
    "进门方式":re.compile(r"敲.{0,5}门|敲(?:一|两|三|四|\d)下|门铃|喊.{0,4}保安|让.{0,6}放行|门留.{0,3}缝"),
    "途中关照":re.compile(r"慢慢(?:走|来|骑|晃|挪)|慢点(?:走|骑|来)|路上(?:小心|当心|慢点|别急)|不催|别赶|不用赶|不用急|别着急"),
    "到达联络":re.compile(r"(?:到|下车|上楼).{0,10}(?:喊|说一声|发消息|打电话|告诉|报平安|吱一声)|到了.{0,6}接你"),
    "留菜":re.compile(r"菜罩|菜.{0,5}(?:温着|热着|留着)|给你.{0,5}留.{0,4}(?:盘|碗|菜|蛋糕|肉)|等你.{0,4}再热"),
    "见面时间":re.compile(r"(?:明晚|今晚|[点时](?:半|一刻|钟|\d+分)?|\d:\d\d).{0,6}(?:见[～~。！!，,]|见$|等你|准时到)"),
}
PROGRESS=re.compile(r"我(?:也|刚刚?|已经)?(?:到啦|到(?:了|家了|楼下了)|进门了|上车了|出发了|出门了|下车了)|已经(?:上车|进门|到了)|终于到|碰上了|见到你了")
DONE=re.compile(r"明白|知道啦|说定啦|那就说定|记住了|收到|就这么定|到时见|先这样|你忙你的|不打扰|回头见")
HOSPITALITY=re.compile(r"端过来|递过来|留给我|还剩|分完|留一(?:份|块|碗)|(?:菜|蛋糕|肉).{0,10}(?:还有|在哪|哪儿|吃|热)|给我.{0,6}(?:留|拿|夹|递)")
DRAMA=re.compile(r"到不了|没到|迷路|进不去|走错|卡住|找不到|打不开|还没来|受伤|不舒服|摔了|赶不上")


def tags(text):
    cues=["谈过"+label for label,pattern in DETAILS.items() if pattern.search(text)]
    if PROGRESS.search(text) and not re.search("要是|如果|没到|等我|等你|就到|快到|你说|[？?]",text):cues.append("行程有进展")
    if DRAMA.search(text):cues.append("遇到困难")
    if DONE.search(text):cues.append("回应过安排")
    if HOSPITALITY.search(text):cues.append("涉及招待")
    return cues


def continuity(events,now):
    """Reset background at changes. No text similarity filter and no veto."""
    if not events or now-events[-1][0]>3*3600:return {}
    counts=Counter()
    previous=None
    for at,own,cues in events:
        if now-at>3*3600:continue
        if (previous is not None and at-previous>1800) or set(cues)&{"行程有进展","自述已到","安排有变","遇到困难"}:
            counts.clear()
        previous=at
        if own:counts.update(c[2:] for c in set(cues) if c.startswith("谈过") and c[2:] in DETAILS)
    _,own,last=events[-1]
    result={}
    if "涉及招待" in last or "谈过留菜" in last:
        result["招待时的依据"]="答应留菜和实际还有几份分开看。递东西前可查看现在的餐桌、库存和交接结果。"
    repeated=sorted(label for label,n in counts.items() if n>=2)
    if not repeated:return result
    if set(last)&{"提问","请再说","关心或感受","玩笑","想听内容","遇到困难","安排有变","行程有进展","自述已到"}:return result
    if not (set(last)&{"简短回应","收尾","回应过安排"} or any("谈过"+k in last for k in repeated)):return result
    result["反复说过的细节"]=repeated
    result["接话选择"]="安排已经聊过几次，可以留给彼此一点空白，等有变化再接。也可以继续聊新鲜事、接梗或回应对方的需要。"
    return result
