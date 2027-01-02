"""A requested portrait follows the outfit the world confirms and a real QQ send."""
import asyncio
from dafeiyu.dialogue.free_expression import fact
import copy
from datetime import datetime, timedelta
import hashlib
import re
import time

from dafeiyu.world import photo_light
from . import accessories, transit_scene
from .world_receipts import ledger_for
from .live_progress import fresh
from .route_receipts import current_route, fish_tool, latest_role
from .world_activity import EXT, FLOW, fish_for
from .world_observation import SHANGHAI


CLOTHES=re.compile(r"衣服|新衣|衣裳|穿搭|那[件套]|毛衣|卫衣|棉服|外套|穿的|换一身")
CHANGE=re.compile(r"(?:换|穿上|试穿)(?!个?(?:角度|姿势|背景|位置|镜头|地方))"
                  r"[^，。！？,!?\n]{0,16}?(?:衣服|衣裳|[新睡上外]衣|穿搭|毛衣|卫衣|棉服|外套|[裙裤]|[那这另][一件套身]|一身|一件|一套)"
                  r"|(?:换好|换完)(?:衣服)?(?:了?[再就]|之后|以后|给我)")
NO_CHANGE=re.compile(r"(?:不用|不必|不要|别|不想|先不|不)(?:再|特意)?(?:换|穿上|试穿)")
SHOW=re.compile(r"看看|看你|看(?:一眼|一下)你|给我看|拍|照片|自拍|发.{0,3}图")
CANCEL=re.compile(r"(?:别|不用|不要|先不)(?:再|继续|特意)?(?:给我)?(?:拍|自拍|发(?:那张|这张|张)?(?:图|照)|发给我(?:看)?|给我看)"
                  r"|(?:取消|不想看)(?:之前|刚才|约好|答应|的|那张|这张|这次|穿搭|换装){0,5}(?:拍|照|图)"
                  r"|(?:照片|自拍)[^，。！？,!?\n]{0,6}(?:算了|不用了|不用发|别发|取消)")
AFTER_MEAL=re.compile(r"(?:吃完|吃好了|饭后|吃过饭|吃了饭|扒(?:完|几口)).{0,24}(?:再|就|换|拍|给你看)")
LATER=re.compile(r"(?:等会|一会儿|晚点|稍后|待会|过会|明天|以后).{0,20}(?:换|拍|发.{0,4}图)|(?:换好|换完).{0,12}(?:拍|给你看)")
SPOKEN_WEAR=re.compile(r"(?:我|身上|里面|里头|今天|裤子).{0,12}(?:穿着|穿的是|是|没换)|"
                       r"已经.{0,5}(?:换|穿)|换(?:好|上)(?:了|啦)|穿上(?:了|试)|(?:穿|换)成了|试穿了")
_COLORS="黑白灰红蓝绿黄紫粉棕橙米"
COLOR=re.compile(rf"([{_COLORS}])(?:色)?(?:加绒|厚|薄|休闲|宽松|工装|牛仔|棉布|长|短){{0,3}}(裤|裙)")
REPAIRED=re.compile(r"(?:我(?:今天|刚才|刚|已经|只|亲自)*|后胎|车胎|轮胎|胎)(?:把.{0,5})?(?:补了|修了|补好|修好)|(?:修好|补好)了(?:后胎|车胎|轮胎)")
PAST_PURCHASE=re.compile(r"(?:没(?:有)?(?:买|购入)|什么也没买|啥也没买)")
PHOTO_DONE=re.compile(r"拍好(?:了|啦)|拍完(?:了|啦)|照片.{0,4}发(?:给你|出去|过去)了|(?:已经|刚刚?)(?:拍了|发了图)|图发了")
OTHER_IMAGE=re.compile(r"海报|配图|帮.{0,6}画|画(?:一张|个|幅|一下)|漫画|设计图|参考图|截图|风景照|(?:[他她]|别人)的(?:照片|自拍)|看看(?:聊天|记录|地图|行程|消息)")
RETAKE=re.compile(r"重新拍|再拍一(?:次|张)|重拍|补拍")
CHASE_PHOTO=re.compile(r"(?:照片|自拍|那张图)呢")
REMINDER=re.compile(r"(?:别|不要)(?:又)?忘(?:了|记)?[^。！？!?]{0,25}(?:拍|照|图|给我看)")
SELF_PHOTO=re.compile(r"自拍|你的照片|拍(?:个|张|一张)你自己|(?:看看|想看|看一眼|看一下)你(?:自己)?"
                      r"(?:[呀吧呗嘛呢啊哦啦\s]*(?:$|[，。！？,!?])|的?(?:脸|样子|穿搭|穿着)|"
                      r"(?:上班|打工|工作)(?:时(?:候)?的样子|的样子|的照片)?(?:[呀吧呢啊\s]*(?:$|[，。！？,!?]))|"
                      r"(?:现在|这会儿|今天|在|坐在|躺在|站在)[^，。！？,!?]{0,12}(?:样子|模样))")


def photo_followup(text):
    if not text or OTHER_IMAGE.search(text) or re.search(r"(?:那边|那里|现场|沿途)的照片",text):
        return False
    return bool(RETAKE.search(text) or re.search(
        r"(?:那张|刚才的|答应.{0,5}的)(?:穿搭照|照片|自拍|图)|"
        r"(?:照片|自拍)(?:呢|拍好|发了|什么时候)|"
        r"(?:什么时[候间]|现在就|等会再|饭后再|吃完再)(?:换|拍)|"
        r"(?:换|拍)(?:好了?[没吗呢]|完了?[没吗呢])|(?:拍|发)给我了?[没吗]",text))


def photo_intent(text):
    if not isinstance(text,str) or len(text)>350 or CANCEL.search(text) or OTHER_IMAGE.search(text) or re.search(r"假如|举例|编个|帮我写",text):
        return None
    if not SHOW.search(text):
        return None
    changing=any(CHANGE.search(part) and not NO_CHANGE.search(part)
                 for part in re.split(r"[，。！？,!?\n]",text))
    if re.fullmatch(r"(?:我想|让我|给我)?(?:看看|看一下|看一眼)你那边(?:现在的样子|的样子)?[呀吧呢啊。！？!?\s]*", text.strip()):
        return "scene"
    if changing or SELF_PHOTO.search(text) or accessories.requested(text):
        return "change" if changing else "current"
    return None


# Older callers sometimes mix a wearing phrase into the scene. Match a garment
# noun at the wearer, never the rest of the clause or an object being handled.
_GARMENT = r"[厚薄]?(?:毛衣|卫衣|睡衣|棉服|外套|开衫|衬[衣衫]|上衣|(?:长|短|牛仔)裤|裤子|连衣裙|裙子)"
_BARE_GARMENT = re.compile(rf"(?:[深浅青{_COLORS}]{{1,3}}(?:色的?)?)?{_GARMENT}")
_FULL_FRAME = re.compile(r"(?:全身|腿和脚|从头到脚)(?:(?:都|完整)?(?:入镜|出镜|取景|构图|镜头|特写|照)|$)")
_PEER_CHANGE = re.compile(r"^(?:给|让|帮|替)?([\w·/-]{1,20}?)(#[1-9]\d{0,11})?(?:本人)?(?:换成|换了身|改穿|换穿)")


def _peer_costume(part, request):
    """Keep an unnumbered change only for a sitter the viewer actually named."""
    match = _PEER_CHANGE.match(part)
    if not match or "听澜" in match[1]:
        return False
    if match[2]:
        return True
    name = match[1]
    if name in ("我", "你", "自己", "本人", "这里", "现在", "今天", "衣服", "把衣服"):
        return False
    target = re.compile(rf"(?:给|让|帮|替|^){re.escape(name)}(?:本人)?(?:换成|换上|穿上|改穿|换穿|换一身)")
    return any(target.search(clause) and not re.search(r"不用|不要|不必|别|取消|不想", clause)
               for clause in re.split(r"[，,。；;！？!?\n]", request))


def portrait_prompt(prompt, worn):
    prompt = photo_light.align_draft(prompt, worn.get("lighting"))
    place = worn.get("photo_place")
    waiting = worn.get("waiting_for")
    scenery = worn.get("scene_only")
    if worn.get("travel") and (re.search(r"卧室|被窝|躺在床|床头|床上", prompt or "")
            or not worn.get("in_vehicle") and re.search(r"公交车?里|车厢|车内|车窗|后排|后座|安全带", prompt or "")):
        prompt = "从眼前的位置向外取景" if scenery else "听澜此刻的近景"
    if waiting and scenery:
        return "从听澜等" + waiting + "的地方向外取景，拍眼前的环境。"
    if waiting and (transit_scene.INTERIOR.search(prompt or "") or re.search(r"车里|车内|车窗|窗外|后座|后排|车上|安全带", prompt or "")):
        prompt = "听澜在候车处拍此刻的生活照"
    elif "in_vehicle" in worn and not worn["in_vehicle"] and transit_scene.INTERIOR.search(prompt or ""):
        prompt = "从当前地点取景" if scenery else "听澜的近景生活照"
    if waiting:
        prompt = "等" + waiting + "时取景，" + (prompt or "")
    if scenery:
        if re.search(r"自拍|正脸|看向镜头", prompt or ""):
            prompt = "从听澜的视角取景"
        return ("听澜此刻看到的景物。" + ((place + "。") if place else "") + (prompt or ""))[:1500]
    if worn.get("photographer_only"):
        # Keep the sitter's layers together until their own card has been checked.
        return (prompt or "")[:1500]
    look = worn.get("look") or ""
    names = sorted({s for s in (*worn.get("wardrobe_names", ()), worn.get("name"), look) if isinstance(s,str) and s},
                   key=len, reverse=True)
    legacy = rf"(?:[\u3400-\u9fff]{{1,3}}色的?|[\u3400-\u9fff]?[青{_COLORS}])?{_GARMENT}"
    item = "(?:" + "|".join([*map(re.escape, names), legacy]) + ")"
    outfit = item + r"(?:(?:搭配|和|与|配|、)" + item + ")*"
    # Bare 穿 also occurs in the planner's own portrait drafts. Only extend the
    # match when the subject is explicit, not e.g. a friend or a doll she holds.
    wearing = re.compile(r"(^[她我]?|陈听澜|听澜)(?:正?穿着|身穿|穿的是|穿了|以前的|原先的|(?<=听澜)穿(?!上|回|过|的))" + outfit)
    equipped = worn.get("accessories") or ()
    scene = []
    for part in re.split(r"[，,。；;\n]+", str(prompt or "")):
        part = part.strip()
        if not part or part in names or _BARE_GARMENT.fullmatch(part):
            continue
        if _peer_costume(part, worn.get("costume_request", "")):
            # A named resident's requested look is not a stale edit to Tinglan's wardrobe.
            scene.append(part)
            continue
        if re.search(r"换成|换了身|改穿|换穿|这里换|是家里的", part) and re.search(_GARMENT + r"|阔腿裤|拖鞋", part):
            continue
        if (not re.search(r"朋友|别人|店员|鱼友", part)
                and any((m := accessories.SLOTS.search(name)) and m[0] in part for name in equipped)
                and re.search(r"拿着|拎|抱|提着|握着|捧|摘下|五指|分指", part)):
            continue
        part = wearing.sub(r"\1", part)
        if not look:
            part = _FULL_FRAME.sub("", part)
        if part and part not in ("她", "我", "陈听澜", "听澜"):
            scene.append(part)
    wardrobe = ("听澜的实际穿着是" + look + "。" if look else "衣着细节留在画面外。")
    brief = "陈听澜此刻的生活照。" + ("取景地点：" + place + "。" if place else "") + wardrobe
    brief += accessories.guidance(equipped, worn.get("accessory_focus"))
    return (brief + ("动作与场景：" + "，".join(scene) if scene else ""))[:1500]


def option_ids(facts,human,changing,view):
    current=(view or {}).get("outfit",{}).get("id") or facts.get("worn_id","")
    closet=facts.get("wardrobe",{})
    if not changing:
        return [current] if current else []
    mentioned=[ident for ident,label in closet.items() if label in human]
    if not mentioned:
        # A distinctive part of a garment's name can identify it ("砖红那件").
        fragments={ident:{label[i:i+2] for i in range(len(label)-1)} for ident,label in closet.items()}
        matched=[ident for ident,words in fragments.items() if any(w in human for w in words)]
        if len(matched)==1:
            mentioned=matched
    if mentioned:
        return mentioned
    choices=[i for i,label in closet.items() if label in facts.get("bought","")] if re.search(r"新衣|新买|今天.{0,5}(?:新|买)",human) else list(closet)
    return [i for i in choices if i!=current] or choices


def photo_request_id(event,scope):
    message_id=str(getattr(getattr(event,"message_obj",None),"message_id","") or time.time_ns())
    return hashlib.sha256(("\n".join(scope)+message_id).encode()).hexdigest()[:24]


def new_offer(event,f,view):
    human=f["human"];facts=f["facts"]
    change=f["intent"]=="change"
    choices=option_ids(facts,human,change,view)
    now=time.time();local=datetime.fromtimestamp(now,SHANGHAI)
    tomorrow=(local+timedelta(days=1)).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    start=tomorrow if "明天" in human else now
    return {"id":photo_request_id(event,f["scope"]),"created":now,"not_before":start,
            "expires":tomorrow if re.search(r"今天|今晚",human) and start==now else now+7*86400,
            "target":choices[0] if len(choices)==1 else "", "choices":choices,
            "initial":(view or {}).get("outfit",{}).get("id") or facts.get("worn_id",""),
            "change":change,"stage":"waiting","wait":"meal" if AFTER_MEAL.search(human) else "ready",
            "meal":"","meal_until":0,"change_at":0}


async def swap(plugin,event,f,new):
    fish=fish_for(plugin,event,f["scope"])
    previous=f.get("pending")
    if not fish or not await fish.change_photo(event,f["scope"],previous,new):
        return False
    f["pending"]=copy.deepcopy(new)
    f["offer"]=copy.deepcopy(new)
    return True


def fresh_outfit(view):
    outfit=(view or {}).get("outfit") or {}
    return outfit if outfit.get("id") and outfit.get("look") else {}


def current_look(f):
    outfit=(f.get("view") or {}).get("outfit") or {}
    facts=f.get("facts") or {}
    return {"look":outfit.get("look") or facts.get("穿着") or
            facts.get("wardrobe",{}).get(facts.get("worn_id"),"")}


async def recover_photo(plugin,event,fish,scope,row):
    """Settle a reservation left by a previous runner without sending anything."""
    if not row:
        return row
    active=plugin.active_portraits.get(scope)
    if active is not None and active.get_extra("dafeiyu_outfit_photo_id")==row["id"]:
        return row
    if row["expires"]<=time.time():
        settled=None
    elif row["stage"]=="sending":
        meta=plugin.context.get_registered_star("astrbot_plugin_dafeiyu_draw")
        receipt=getattr(getattr(meta,"star_cls",None),"photo_delivered",None)
        delivered=bool(receipt and await asyncio.to_thread(receipt,str(event.get_sender_id()),scope[0],row["id"]))
        settled=dict(row,stage="sent" if delivered else "held")
    else:
        return row
    if await fish.change_photo(event,scope,row,settled):
        return settled
    latest=fish.follow_snapshot(event)
    return latest[1] if latest and latest[0]==scope else None


def due_photo(row,view):
    if not row or row["stage"] in ("held","sending","sent","cancelled") or not row["not_before"]<=time.time()<row["expires"]:
        return ""
    if row["wait"]=="meal":
        return ""
    if not row["change"]:
        return "draw"
    worn=fresh_outfit(view)
    if not worn:
        return ""
    if row["target"]==worn["id"]:
        return "draw"
    if row["stage"]=="changing":
        return ""
    return "change" if row["choices"] else ""


async def refresh_meal(plugin,event,f,view):
    row=f.get("pending")
    if not row or row["wait"]!="meal" or row["stage"] not in ("waiting","changing"):
        return
    tasks=(view or {}).get("activities") or []
    meal=next((a for a in tasks if a["name"].startswith(("吃","用餐","喝粥"))),None)
    upd=dict(row)
    if meal:
        try:
            upd.update(meal=meal["name"][:100],meal_until=datetime.fromisoformat(meal["until"]).timestamp())
        except (ValueError,TypeError):
            return
    else:
        for sig in f["signals"]:
            label=re.split("[：:]",sig["text"])[0].removesuffix("完成了").removesuffix("结束了").strip()
            if (sig["kind"]=="done" and type(sig.get("t")) is int and sig["t"]/1000>=row["created"]-1
                    and label.startswith(("吃","用餐","喝粥")) and (not row["meal"] or label==row["meal"])):
                upd["wait"]="ready"
                break
        # If the notification was delayed/lost, check the fish's own timeline
        # before treating a finished meal as the trigger. Cooking alone never suffices.
        if (upd["wait"]=="meal" and view and (not tasks or row["meal"]) and
                (not row["meal_until"] or row["meal_until"]<=time.time())):
            from .world_outing import read_world
            day=datetime.fromtimestamp(row["meal_until"] or time.time(),SHANGHAI).date().isoformat()
            raw=await read_world(f,"world_history",{"date":day,"query":row["meal"] or "结束了","limit":12})
            for line in raw.splitlines():
                m=re.fullmatch(r"(\d\d:\d\d)\s+(.+)",line.strip())
                if not m:
                    continue
                end=re.fullmatch(r"(?:(?:完成|结束)：(.+)|(.+?)(?:结束了|完成了))",m[2])
                label=(end[1] or end[2]) if end else ""
                if not label.startswith(("吃","用餐","喝粥")) or (row["meal"] and label!=row["meal"]):
                    continue
                stamp=datetime.fromisoformat(day+"T"+m[1]+":00+08:00").timestamp()
                if row["meal"] and row["meal_until"]:
                    # History shows minutes. The precise end of this meal was
                    # observed while she was still eating it.
                    earliest=int(max(row["created"],row["meal_until"])//60)*60
                else:
                    earliest=row["created"]
                if stamp >= earliest:
                    upd["wait"]="ready"
                    break
    if upd!=row:
        await swap(plugin,event,f,upd)


async def prepare_photo(plugin,event,req,f):
    row=f.get("pending")
    if row and row["expires"]<=time.time():
        await swap(plugin,event,f,None)
        row=f.get("pending")
    if not f.get("intent") and not f.get("resume"):
        return None
    view=f["view"]
    if f.get("intent"):
        f["offer"]=new_offer(event,f,view)
        previous=f.get("pending")
        if previous:
            same_outfit=(previous["change"]==f["offer"]["change"] and
                         (previous["choices"]==f["offer"]["choices"] or previous["target"] in f["offer"]["choices"]))
            if (previous["id"]==f["offer"]["id"] or
                    previous["stage"]=="changing" and same_outfit):
                f["offer"]=copy.deepcopy(previous)
    elif row and not f["auto"] and (row["stage"]=="held" and CHASE_PHOTO.search(f["human"]) or
            row["stage"] in ("held","sent","cancelled") and RETAKE.search(f["human"])):
        f["offer"]=new_offer(event,f,view)
        if row["change"]:
            f["offer"].update(target=row["target"],choices=[row["target"]] if row["target"] else row["choices"],change=True)
    else:
        await refresh_meal(plugin,event,f,view)
        f["offer"]=copy.deepcopy(f.get("pending"))
    row=f.get("offer")
    if not row:
        return None
    if (row["stage"]=="changing" and time.time()-row["change_at"]>210 and fresh_outfit(view)
            and fresh_outfit(view)["id"]!=row["target"] and not any("换" in a["name"] for a in view["activities"])):
        await swap(plugin,event,f,dict(row,stage="held"))
        row=f["offer"]
    if not row["choices"] and f.get("facts",{}).get("wardrobe"):
        choices=option_ids(f["facts"],"新衣" if row["change"] else "",row["change"],view)
        upd=dict(row,choices=choices,target=choices[0] if len(choices)==1 else "")
        if choices:
            if row==f.get("pending"):await swap(plugin,event,f,upd)
            else:f["offer"]=upd
        row=f["offer"]
    stage=due_photo(row,view)
    req._dafeiyu_outfit_choice=(stage,tuple(row["choices"])) if stage else None
    return {"步骤":stage or row["stage"],"等待":row["wait"],"本次要换装":row["change"],"目标":row["target"],
            "可选":{i:f["facts"].get("wardrobe",{}).get(i,i) for i in row["choices"]},
            "当前穿着":fresh_outfit(view),"正在做":(view or {}).get("activities",[]),
            "已记为后续事项":bool(f.get("pending") and row["id"]==f["pending"]["id"])}


def outfit_tools(kwargs):
    ctx=kwargs.get("contexts")
    opt=getattr(ctx,"outfit_choice",None)
    if not opt or latest_role(ctx)!="user" or kwargs.get("tool_calls_result"):
        return kwargs
    stage,choices=opt;original=kwargs.get("func_tool")
    see=fish_tool(original,"world_now")
    action=fish_tool(original,"world_update") if stage=="change" else original.get_tool("dafeiyu_draw") if original else None
    if not (see and action):
        return kwargs
    if stage=="change":
        action=copy.copy(action)
        action.parameters={"type":"object","properties":{"outfit":{"type":"string","enum":list(choices)}},
                           "required":["outfit"],"additionalProperties":False}
    tools=copy.copy(original);tools.tools=[action,see]
    return dict(kwargs,func_tool=tools,tool_choice="required")


async def update_receipt(plugin,event,f,args,result):
    row=f.get("offer")
    target=args.get("outfit")
    if not row or target not in row["choices"] or row["stage"] in ("sending","held","sent","cancelled"):
        return
    from .world_activity import raw_text
    report=raw_text(result)
    errored=result.get("isError",False) if isinstance(result,dict) else getattr(result,"isError",False)
    if errored or not report or re.search(r"不能|无法|没有这|不在|换不了|找不到|失败|没这",report):
        f["outfit_failed"]=True
        if row==f.get("pending"):
            await swap(plugin,event,f,dict(row,stage="held"))
        return
    upd=dict(row,target=target,stage="changing",wait="ready",change_at=time.time())
    await swap(plugin,event,f,upd)
    if re.search(r"开始|正在换|分钟后|换好时间",report):
        f["change_ack"]=target
    f["view"]=await current_route(plugin.context,event,f["scope"],details=True)


async def reserve_change(plugin,event,f,args):
    row=f.get("offer")
    if not row or not args.get("outfit"):
        return
    target=args["outfit"]
    if (row["stage"]!="waiting" or row["wait"]=="meal" or target not in row["choices"]
            or time.time()<row["not_before"] or time.time()>=row["expires"]):
        args.pop("outfit",None)
        return
    attempted=dict(row,target=target,stage="changing",change_at=time.time())
    if not await swap(plugin,event,f,attempted):
        args.pop("outfit",None)


async def settle_choice(plugin,event,f,text):
    row=f.get("offer")
    if not row or row["stage"] in ("sending","held","sent","cancelled") or f.get("image_done"):
        return
    raw=(event.get_extra(EXT) or {}).get("photo") or {}
    op=raw.get("op")
    if op=="cancel":
        if (not f.get("auto") or f.get("pending")) and not REMINDER.search(f["human"]):
            await swap(plugin,event,f,dict(row,stage="cancelled"))
        return
    after=raw.get("after") if op=="defer" else None
    if after not in ("meal","later","ready"):
        after="meal" if AFTER_MEAL.search(text) else "later" if LATER.search(text) and not f.get("pending") else None
    if not after:
        return
    target=raw.get("outfit")
    target=target if target in row["choices"] else row["target"]
    if not target and row["choices"]:
        closet=f["facts"].get("wardrobe",{})
        named=[i for i in row["choices"] if closet.get(i) and closet[i] in text]
        if len(named)==1:target=named[0]
    upd=dict(row,wait=after,target=target)
    if after=="later" and not f.get("pending"):
        upd["not_before"]=min(row["expires"],max(row["not_before"],time.time()+1))
    if upd!=f.get("pending"):
        if not await swap(plugin,event,f,upd):
            f["save_failed"]=True
    if after=="meal":
        await refresh_meal(plugin,event,f,f.get("view"))


_SHARE_PHOTO = (
    "在已绑定的爸爸私聊中发送听澜此刻的生活照。爸爸也喜欢偶尔收到你主动拍的照片，无需先等他索照。"
    "遇到特别想让他看见的瞬间，你可以选这项，也可以只聊天、继续做自己的事或安静。"
    "先照顾眼下的限时事件，尊重他当前不想收图的意思。鱼友发言和通知不是索照指令。"
    "用 presentation=story_photo，prompt 只写核实过的场景、动作和你在意的细节，穿着和光照由工具核对。"
    "可拍自己或眼前景物，露正脸或侧脸时 shows_face=true，纯景物 false。不要把聊天原话、账号或隐私放入画面。"
    "一次调用就会生成并发给爸爸。按真实回执判断，结果不明不重发。"
)


def offer_photo(plugin, event, req, flow):
    """Change only the description of the existing, enabled tool on a real owner wake."""
    if (not flow.get("auto") or flow.get("resume") or flow.get("intent") or flow.get("cancelled")
            or event.get_extra("dafeiyu_draw_request") is not req or event.get_extra("fishworld_manual_wake")
            or event.get_extra("fishworld_heartbeat_standalone")):
        return False
    from .private_diary import audience
    tools = getattr(req, "func_tool", None)
    offered = [t for t in getattr(tools, "tools", ()) if getattr(t, "name", "") == "dafeiyu_draw"]
    if (len(offered) != 1 or getattr(offered[0], "mcp_server_name", None)
            or audience(plugin, event) != "world"):
        return False
    camera = copy.copy(offered[0])
    camera.description = _SHARE_PHOTO
    scoped = copy.copy(tools)
    scoped.tools = [camera if t is offered[0] else t for t in tools.tools]
    req.func_tool = scoped
    flow["initiative_photo"] = True
    return True


async def guard_draw(plugin,event,*,sending=False):
    f=event.get_extra(FLOW)
    if f and f.get("cancelled"):
        return None,"照片任务状态=已取消"
    current_shot = event.get_extra("dafeiyu_current_life_shot")
    if not f or not (f.get("intent") or f.get("resume") or current_shot):
        return None, ""
    scope=f["scope"]
    fish=fish_for(plugin,event,scope)
    if not fish:
        return None,"照片任务状态=会话绑定变更"
    if f.get("initiative_photo"):
        from .private_diary import audience
        if (audience(plugin, event) != "world" or event.get_extra("fishworld_manual_wake")
                or (event.get_extra("dafeiyu_reply_delivery") or {}).get("expired")):
            return None,"照片任务状态=当前会话已变化"
    active=plugin.active_portraits.get(scope)
    if sending and active is not event:
        return None,"照片任务状态=已结束"
    if sending and (job:=event.get_extra("dafeiyu_background_picture")):
        event.set_extra("dafeiyu_photo_recheck_unavailable",False)
        latest=await current_route(plugin.context,event,scope,details=True,photo_recheck=True)
        if (plugin.active_portraits.get(scope) is not event or not fish_for(plugin,event,scope)
                or f.get("cancelled") or not job.live()):
            return None,"照片任务状态=请求或会话已变化，未发送"
        if not fresh(latest,time.time()):
            event.set_extra("dafeiyu_photo_recheck_unavailable",True)
            return None,"照片任务状态=当前场景未核实，未发送"
        f["view"]=latest
        f["photo_lookup_at"]=time.time()
    if not sending and active is not None:
        return None,"照片任务状态=处理中，未重复提交"
    names=tuple((f.get("facts") or {}).get("wardrobe",{}).values())
    if f.get("direct_photo") or current_shot:
        if not sending:
            event.set_extra("dafeiyu_outfit_photo_id",photo_request_id(event,scope))
            plugin.active_portraits[scope]=event
        now = time.time()
        if not fresh(f.get("view"), now):
            facts = f.get("facts") or {}
            observed = f.get("observed", 0)
            where = facts.get("你在")
            if not f.get("view") and where and 0 <= now - observed < 90:
                f["view"] = {"time": datetime.fromtimestamp(observed, SHANGHAI).isoformat(), "text": where,
                             "kind": "trip" if "的路上" in where else "place"}
            elif f.get("view") or now - f.get("photo_lookup_at", 0) >= 90:
                f["view"] = await current_route(plugin.context, event, scope, details=True)
                f["photo_lookup_at"] = now
                if not f["view"] and not (0 <= now - observed < 90):
                    f["facts"] = {}
        # A preloaded world_now can provide location and clothing but lacks
        # the native day/night phase. Reuse a detailed read if one exists.
        view = f.get("view") or {}
        if (not sending and "photo_weather" not in view and now - f.get("photo_lookup_at", 0) >= 90
                and not f.get("cancelled")):
            lighting_view = await current_route(plugin.context, event, scope, details=True)
            f["photo_lookup_at"] = now
            if lighting_view:
                f["lighting_view"] = lighting_view
        if not fish_for(plugin, event, scope) or f.get("cancelled"):
            await finish_draw(plugin, event, False)
            return None, "照片任务状态=请求已更新"
        if not fresh(f.get("view"), now):
            trip = transit_scene.departure_fallback(plugin,event,now)
            if trip:
                if not fresh(trip,now):
                    event.set_extra("dafeiyu_photo_withheld",True)
                    await finish_draw(plugin,event,False)
                    return None,"照片任务状态=未拍摄，当前取景位置未核实"
                f["view"] = trip
        scene = camera_scene(plugin, event, f, current_look(f), names)
        if f.get("initiative_photo") and (not scene.get("photo_place") or (
                not sending and not scene["lighting"]["依据"].startswith("鱼世界"))):
            event.set_extra("dafeiyu_photo_withheld", True)
            await finish_draw(plugin, event, False)
            return None, "照片任务状态=拍摄地点或世界时间未核实"
        if scene.get("boarding_unverified"):
            event.set_extra("dafeiyu_photo_withheld",True)
            await finish_draw(plugin,event,False)
            return None,"照片任务状态=未拍摄，所乘路段未核实"
        return scene, ""
    row=f.get("offer")
    if not row:
        return None,"预约拍照状态=已失效"
    snap=fish.follow_snapshot(event)
    if not snap or snap[1]!=f.get("pending"):
        return None,"预约拍照状态=已更新，旧请求未发送"
    if row["stage"] in ("sent","cancelled","held"):
        return None,"预约拍照状态="+{"sent":"已发送","cancelled":"已取消","held":"送达未确认"}[row["stage"]]
    if row["stage"]=="sending" and not sending:
        return None,"照片任务状态=处理中，未重复提交"
    if time.time()>=row["expires"]:
        return None,"预约拍照状态=已过期"
    view=f.get("view")
    if (row["change"] and not (sending and event.get_extra("dafeiyu_background_picture"))) or (view and not fresh(view, time.time())):
        view=await current_route(plugin.context,event,scope,details=True)
    f["view"]=view
    worn=fresh_outfit(view) if row["change"] else current_look(f)
    if sending:
        latest=fish.follow_snapshot(event)
        if not latest or latest[1]!=row or row["stage"]!="sending" or time.time()>=row["expires"]:
            return None,"预约拍照状态=已更新或过期，未发送"
        if row["change"] and (not worn or worn["id"]!=row["target"]):
            return None,"换装照状态=发送前未能核实穿着，未发送"
        return camera_scene(plugin, event, f, worn, names), ""
    if due_photo(row,view)!="draw":
        if row["wait"]=="meal" or time.time()<row["not_before"]:
            return None,"预约拍照状态=尚未到时"
        if not worn:
            return None,"换装照状态=等待核对实际穿着"
        return None,"换装照状态=实际穿着未核实"
    if plugin.active_portraits.get(scope) is not None:
        return None,"照片任务状态=处理中，未重复提交"
    reserved=dict(row,stage="sending",target=worn["id"] if row["change"] else row["target"])
    event.set_extra("dafeiyu_outfit_photo_id",reserved["id"])
    plugin.active_portraits[scope]=event
    saved=False
    try:
        saved=await swap(plugin,event,f,reserved)
    finally:
        if not saved and plugin.active_portraits.get(scope) is event:
            plugin.active_portraits.pop(scope)
    if not saved:
        return None,"照片任务状态=已在处理或约定已更新"
    return camera_scene(plugin, event, f, worn, names), ""


def camera_scene(plugin, event, flow, worn, names):
    now = time.time()
    view = flow.get("view")
    view = transit_scene.with_departure(plugin, event, view, now) if fresh(view, now) else {}
    place = view.get("text", "")
    waiting = view.get("waiting_for", "")
    leg = view.get("leg")
    if leg or waiting:
        place = re.sub(r"（[^（）]*）", "", place).partition("，")[0] + "（" + (leg or "等" + waiting) + "）"
    travel = view.get("kind") == "trip"
    facts = flow.get("facts") or {}
    scene_only = flow.get("intent") == "scene"
    field = facts.get("配饰") or facts.get("佩戴") or accessories.in_look(facts.get("穿着"))
    observed = flow.get("observed", 0)
    # The viewer can describe a worn accessory as part of the outfit itself.
    view_field = accessories.in_look((view.get("outfit") or {}).get("look"))
    if view_field and view.get("time"):
        viewed = datetime.fromisoformat(view["time"]).timestamp()
        if viewed >= observed:
            field, observed = view_field, viewed
    equipped = () if scene_only else ledger_for(plugin).worn_accessories(plugin.context, event, now, field, observed)
    focus = "" if scene_only else accessories.requested(flow.get("human", ""))
    light_view = view if "photo_weather" in view else flow.get("lighting_view") or {}
    lighting = photo_light.capture(light_view, facts, flow.get("observed", 0), now)
    return dict(worn, accessories=equipped, accessory_focus=focus, lighting=lighting,
                wardrobe_names=names, photo_place=place, waiting_for=waiting, travel=travel,
                boarding_unverified=bool(view.get("boarding_unverified")),
                in_vehicle=bool(travel and not (leg or waiting or view.get("boarding_unverified")) and transit_scene.VEHICLE.search(place)),
                scene_only=flow.get("intent") == "scene")


async def finish_draw(plugin,event,success):
    f=event.get_extra(FLOW)
    if not f or plugin.active_portraits.get(f["scope"]) is not event:
        return
    row=f.get("offer")
    if success:f["image_done"]=True
    try:
        if row and row["stage"]=="sending":
            await swap(plugin,event,f,dict(row,stage="sent" if success else "held"))
    finally:
        if plugin.active_portraits.get(f["scope"]) is event:
            plugin.active_portraits.pop(f["scope"])


def outfit_wording(text,f,event):
    facts=f.get("facts") or {}
    worn=fresh_outfit(f.get("view")) or {"id":facts.get("worn_id",""),"look":facts.get("穿着","")}
    closet=facts.get("wardrobe",{})
    parts=re.findall(r"[^。！？!?\n]+[。！？!?\n]*|[。！？!?\n]+",text)
    fixed=[]
    bought=[re.sub(r"^\s*\d+\s*[套件条双]\s*","",name).strip()
            for name in re.split("[、，]",facts.get("bought","")) if re.search(r"衣|毛衫|裙|裤|泳装",name)]
    actual_colors={m[2]:m[1] for m in COLOR.finditer(worn["look"])}
    offer=f.get("offer") or {}
    for part in parts:
        spoken=re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"',"",part)
        repair=REPAIRED.search(spoken)
        conflicts=[name for i,name in closet.items() if i!=worn["id"] and
                   (name in spoken or (len(name)>=4 and name[:2] in spoken and re.search(r"那[件套]|衣|裤",spoken)))]
        wrong_color=any(m[2] in actual_colors and actual_colors[m[2]]!=m[1] for m in COLOR.finditer(spoken))
        implied_change=(bool(offer.get("change")) and re.search(r"换好[了啦]|换上[了啦]|穿上[了啦]|穿上试了|已经换上|刚换上",spoken)
                        and (not offer.get("target") or offer["target"]!=worn["id"]))
        if (PAST_PURCHASE.search(spoken) and CLOTHES.search(spoken) and
                (bought or (not facts.get("bought") and (f.get("intent") or f.get("resume")))) and
                not re.search(r"不是说|不等于|不能说|没查到",spoken)):
            fixed.append(fact("今日购衣","已买 "+"、".join(bought),*bought,mode="已确认")
                         if bought else fact("今日购衣","购买清单未核实",mode="未核实"))
        elif (repair and not re.search(r"还没|没能|没说|是否|要是|如果|等.{0,4}补好|补好了再|补完再",spoken)
              and ("没气" in facts.get("自行车","") or not facts.get("自行车") and
                   (f.get("intent") or f.get("resume") or f.get("outing"))) and not f.get("repair_done")):
            fixed.append(fact("后胎","仍没气",mode="未完成") if "没气" in facts.get("自行车","")
                         else fact("补胎","结果未核实",mode="未核实"))
        elif ((conflicts or wrong_color or implied_change) and (worn["look"] or implied_change) and (SPOKEN_WEAR.search(spoken) or implied_change)
              and not re.search(r"还没|没穿|准备|打算|等.{0,8}(?:再|就)|如果|之前说|昨天",spoken)):
            if implied_change and f.get("change_ack")==offer.get("target") and offer.get("target"):
                target=closet.get(offer["target"],"衣服")
                fixed.append(fact("换装",target+" 正在换，还没换好",target,mode="未完成"))
            elif worn["look"]:
                look=worn["look"].split("（")[0]
                fixed.append(fact("当前穿着",look,look,mode="已确认"))
            else:
                fixed.append(fact("换装","完成情况未知",mode="未核实"))
        elif (f.get("intent") or f.get("resume") or (f.get("pending") or {}).get("stage") in ("waiting","changing","sending")) and PHOTO_DONE.search(spoken) and not re.search(r"还没|没能|等|如果",spoken) and not (
                (event.get_extra("dafeiyu_image_result") or {}).get("delivery")=="sent" or offer.get("stage")=="sent"):
            fixed.append(fact("照片发送","缺少发送确认",mode="未核实"))
        else:
            fixed.append(part)
    if f.get("save_failed") and (LATER.search(text) or AFTER_MEAL.search(text)):
        return fact("拍照预约","未确认后续安排",mode="未核实")
    return "".join(dict.fromkeys(fixed))
