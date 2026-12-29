"""Distinguish paying for a drink, opening it, and finishing it from native evidence."""
import re
from datetime import datetime

from dafeiyu.dialogue.free_expression import fact
from .observation import SHANGHAI
from .shared_actions import GOODS

LABELS={"drink_started":"开始喝","drink_finished":"喝完了","drink_interrupted":"没有喝完"}
NAME=r"([\u3400-\u9fff·]{1,26})"
START=re.compile(r"^(?:好的[，。]\s*)?你(?:又)?开始喝"+NAME+r"(?:[，,。！]|$)")
END=re.compile(r"^(?:你)?喝"+NAME+r"(?:结束了|完成了|喝完了)[。！]?$")
STOP=re.compile(r"^(?:你)?喝"+NAME+r"(?:[，,：:]\s*没喝完|没做完就停了|被打断了|中断了)[。！]?$")
DRINK=re.compile(r"咖啡|茶|奶|果汁|可乐|汽水|饮料|矿泉水|热可可|椰汁|柠檬水")
CLAIM=re.compile(r"(?:喝|灌|抿|尝|嘬|吸|啜)(?:完了?|光了?|到(?:了)?|下去|过了?|了|着|起来|上了|[一两几\d]+口)|"
                 r"(?:已经|刚才?|真|确实|正在|边走边)(?:喝|灌|抿|嘬|啜)|(?:第一口|入口|这口).{0,12}(?:苦|甜|酸|凉|烫|香|涩|冰)")
FINISHED=re.compile(r"喝(?:完|光|掉|干)|(?:瓶子|杯子|罐子).{0,4}空了|见底了")
SENSATION=re.compile(r"(?:苦得|甜得|酸得|凉得|冰得|.*(?:后劲|[几两一二\d]口|喝着|回甘|顺口|入口|醒神|灌了))")
OTHER=re.compile(r"[？?「」“”『』\"]|假如|如果|要是|比如|听说|昨天|前天|以前|上次|之前|曾经|那年|记得|想象|我猜|你说|他说|她说|别人|朋友|"
                 r"还没|没有喝|没喝|没来得及|没敢|没法|没(?:买|开|抿|尝)|不(?:喝|要|想|会|敢|能|准备)|(?:^|[，,])(?:你|他|她|爸爸|妈妈|店员|顾客)|"
                 r"等我|待会|回头|一会儿|到时|打算|准备|想喝|想尝|决定|估计|可能|也许|应该|等到|下次|以后|明天|喝完(?:后|再|就|了再)|喝了再")
PIECE=re.compile(r"[^，,。！？!?；;\n]+[，,。！？!?；;\n]*|[，,。！？!?；;\n]+")


def outcome(text):
    if not isinstance(text,str):return
    if m:=STOP.fullmatch(text):return "drink_interrupted",m[1]
    if m:=END.fullmatch(text):return "drink_finished",m[1]


def stages(expenses,rows,now):
    known={}
    for r in expenses:
        if not r.command or not (m:=GOODS.match(r.note)) or not DRINK.search(m[3]):continue
        try:at=datetime.fromisoformat(r.when).replace(tzinfo=SHANGHAI).timestamp()
        except ValueError:continue
        if 0<=now-at<=1800 and known.get(m[3],(-1,))[0]<at:known[m[3]]=(at,"paid")
    for r in rows:
        if (r.action in LABELS and r.status=="confirmed" and 0<=now-r.observed<=1800
                and r.observed>=known.get(r.item,(-1,))[0]):
            known[r.item]=(r.observed,r.action)
    return known


def context(expenses,rows,now,human):
    if not re.search(r"咖啡|茶|饮料|喝|口味|尝|什么味|好不好喝|苦不苦|甜不甜",human):return {}
    return {name:("付款已确认，尚未核实开始喝" if status=="paid" else LABELS[status])
            for name,(_,status) in stages(expenses,rows,now).items()}


def wording(text,human,expenses,rows,now):
    if not CLAIM.search(text) and not FINISHED.search(text):return text
    known=stages(expenses,rows,now)
    if not known:return text
    mentioned=set(DRINK.findall(human+"\n"+text))
    candidates=[name for name in known if any(w in name for w in mentioned)]
    if not mentioned and re.search(r"喝|口味|尝|那罐|那杯|第一口|灌",human+"\n"+text):
        candidates=list(known)
    if len(candidates)!=1:return text
    name=candidates[0]
    status=known[name][1]
    if status=="drink_finished":return text
    if not DRINK.search(name):return text
    if re.search(r"[“”「」『』\"]|^(?:假如|如果|要是|比如|昨天|上次|以前)",text.strip()):return text
    kept=[]
    unsupported=False
    for m in PIECE.finditer(text):
        piece=m[0]
        other=OTHER.search(piece)
        if not other and ((status=="paid" and CLAIM.search(piece)) or FINISHED.search(piece)
                          or (status=="paid" and unsupported and SENSATION.match(piece))):
            unsupported=True
            continue
        kept.append(piece)
    if not unsupported:return text
    body="".join(kept).strip("，,。；; \n")
    # Keep the speaker's own truthful sentence whenever it already answers.
    if body and status=="paid" and re.search("买到|买了|拿到|付了|还没喝",body) and not re.search("真喝|喝了没|喝完|喝了吗",human):
        return body
    phase={"paid":"确认已买到，尚无开始喝的回执，味道未知",
           "drink_started":"有开始喝的回执，还没有喝完的回执",
           "drink_interrupted":"中途停下，没有喝完"}[status]
    verified=fact("饮用进度",name+"，"+phase,name,mode="部分")
    return verified+("\n"+body if body and not re.search("买了|罐子|手里|味道|皱眉|一口",body) else "")
