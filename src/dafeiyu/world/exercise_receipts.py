"""Evidence for voluntary exercise and rest. Never request or launch an action."""
import re

from .current_activity import HEADER, clock_at
from .observation import personal_fields


SPORTS = ("做运动", "拉伸", "跑步", "游泳")
LABELS = (*SPORTS, "休息")
FINISH = {"做运动":"做完了", "拉伸":"拉伸完了", "跑步":"跑完了", "游泳":"游完了"}
SENSORY_FINISH = {"做运动":"一身汗，感觉不错", "拉伸":"身体舒展开了"}
TIRED = re.compile(r"(?:有点|很|非常)?[累困]了?|[累困][坏死]了?|(?:体力|精力)不足")
READY = {"精神不错", "精力充沛"}
UNSURE = re.compile(r"预计|开始|准备|正在|计划|打算|如果|假如|假设|要是|可能|想要|尚未|明天|下次|"
                    r"差点|差一点|险些|还要|朋友|别人|别的鱼|[说问听「」“”<>@#？?\r\n]")


def outcome(text):
    """Only the named activity's own terminal result is proof of finishing it."""
    if not isinstance(text,str) or len(text)>320 or UNSURE.search(text):
        return None
    text = text.strip().rstrip("。！")
    match = re.fullmatch(r"(做运动|拉伸|跑步|游泳|休息)(.+)",text)
    if not match:
        return None
    label, tail = match.groups()
    if tail in ("结束了","完成了"):
        return label,"done"
    colon = tail.startswith(("：",":"))
    body = tail[1:].strip() if colon else tail
    if not colon and not re.fullmatch(r"(?:已经|已)(?:完成|结束)了?|没做完就停了|被打断了|提前结束了|中断了|失败了|没成功",body):
        return None
    if re.fullmatch(rf"(?:你)?(?:主动|决定)(?:取消|放弃|不再继续)了?(?:{label})?",body):
        return label,"abandoned"
    if re.search(r"提前结束|中断|中止|打断|中途(?:停|退出)|停下了|就停了|没(?:有|能)?(?:跑|游|拉伸|休息)完",body):
        return label,"interrupted"
    if re.search(r"失败|未(?:能?完成|成功)|没(?:有|能)?(?:完成|成功|做完|做成)|(?:精力|体力)不(?:足|够|支)|没休息好",body):
        return label,"failed"
    if label=="休息":
        return (label,"done") if colon and body in ("休息好了","歇好了") else None
    body = body.removeprefix("你")
    already = re.match(r"已经|已",body)
    if already:
        body = body[already.end():]
    if (body in ("完成了","结束了",label+"完成了",label+"结束了","完成了"+label,FINISH[label])
            or already and body in ("完成","结束","完成"+label)):
        return label,"done"
    # A native done event may report a wait or refusal. Match the whole known result.
    if colon and body==SENSORY_FINISH.get(label):
        return label,"done"
    return None


def native(item):
    return (isinstance(item,dict) and item.get("kind")=="done" and item.get("from") is None
            and not item.keys()-{"kind","text","t","from","time","wake"}
            and type(item.get("t")) is int and ("wake" not in item or type(item["wake"]) is bool))


def energy(part):
    return part in READY or bool(TIRED.fullmatch(part))


def fresh(raw, observed, now):
    header = HEADER.match(raw)
    stamp = clock_at(header[2],now) if header else None
    return (stamp is not None and stamp.strftime("%m-%d")==header[1]
            and -5<=now-stamp.timestamp()<=95 and type(observed) in (int,float) and 0<=now-observed<=90)


def latest_result(signals, now, step, place):
    latest = None
    if (step and step.label in LABELS and step.in_place(place) and step.finished
            and 0<=now-step.finished<=90):
        latest = (step.finished*1000,step.label,"done")
    for row in signals:
        if not native(row) or not (now-90)*1000<=row["t"]<=now*1000:
            continue
        result = outcome(row.get("text"))
        if result and (not latest or row["t"]>latest[0]):
            latest = (row["t"], *result)
    return latest


def choices(raw, view, menu, signals, observed, now, step=None):
    """The same freshness verdict applies to the body field and to exercise options."""
    if not fresh(raw,observed,now):
        return False,{}
    latest = latest_result(signals,now,step,view.place)
    current = not latest or latest[0]<=observed*1000
    if not menu or not view.fresh(now):
        return current,{}
    fields = personal_fields(raw)
    if fields.get("你在")!=view.place:
        return False,{}
    active = [label for label,end in view.running.items() if end is None or now<end]
    running = [label for label in active if label in LABELS]
    shown = [name for code,name in view.menu.items() if name in LABELS and name not in running
             and menu.names.get(name,{}).get(code)==""]
    parts = [p.strip() for p in fields.get("身体","").split("·")]
    state = [p for p in parts if current and energy(p)]
    if not running and not latest and (active or not state or not any(s in SPORTS for s in shown)):
        return current,{}
    facts = {}
    if latest:
        _,label,result = latest
        facts["最近回执"] = label+{"done":"已完成","failed":"未完成","interrupted":"中断","abandoned":"已放弃"}[result]
    if state:
        facts["当前体感"] = "、".join(state)
    if running:
        facts["正在进行"] = running
    elif latest and not state:
        facts["当前体感"] = "恢复情况未核实"
    elif active:
        return current,facts
    elif any(TIRED.fullmatch(p) for p in state):
        if not latest or latest[1:]!=("休息","done"):
            facts["可考虑"] = "休息" if "休息" in shown else "先缓一缓"
    elif state:
        options = [name for name in shown if name in SPORTS and
                   not (latest and latest[1:]==(name,"done"))]
        if options:
            facts["菜单里的其他选择"] = list(dict.fromkeys(options))
    return current,facts
