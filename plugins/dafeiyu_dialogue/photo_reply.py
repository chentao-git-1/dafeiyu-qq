"""Keep delivered pictures in their QQ turn and keep FishWorld wakes out of human follow-ups."""
import copy
from dafeiyu.dialogue.free_expression import fact
import json
import re
import time

from dafeiyu.dialogue.generation import Generation, empty_learning
from dafeiyu.memory.content import content_text


PRIOR = "dafeiyu_previous_picture"
REACTION = "dafeiyu_picture_ack_dialogue"
MARK = "[图片]"
WAKE = "【鱼的世界后台唤醒；由主人配置的轮询插件产生，并非主人刚发来的聊天】"
FORMAT = re.compile(r"(?:可以(?:的|呀|啊)?|还可以|挺好(?:看)?(?:的)?|好看(?:的|呀)?|不错(?:呀|的)?|喜欢|挺喜欢的|"
                    r"收到(?:了|啦)?|看到(?:了|啦)|好(?:的|呀|啊|看|嘞)?|嗯+|哦哦好)[。！!呀啊啦～~\s]*")
SIMPLE_REPLY = re.compile(r"(?:嘿嘿|嘻嘻|嗯嗯?|好呀|好嘞|谢谢(?:爸爸|呀|啦)?|那就好|你喜欢就好|喜欢就好)"
                          r"(?:[，,。！!～~呀啊啦\s]*(?:嘿嘿|谢谢(?:爸爸|呀|啦)?|那就好|你喜欢就好|喜欢就好))?[。！!～~呀啊啦\s]*")
NOTICE = re.compile(r"\n\n\[SYSTEM NOTICE\] User sent follow-up messages while tool execution was in progress\."
                    r" Prioritize these follow-up instructions in your next actions\. In your very next action, "
                    r"briefly acknowledge to the user that their follow-up message\(s\) were received before continuing\.\n")
NUMBERED = re.compile(r"(?m)^([1-9]\d*)\. ")


def private_owner(event):
    return (not event.get_extra("fishworld_wake_id") and not event.get_extra("cron_job")
            and not event.get_extra("cron_payload") and not event.get_extra("dafeiyu_semantic_forgetting")
            and callable(getattr(event,"is_private_chat",None)) and event.is_private_chat())


def is_wake(event):
    if event is None or not callable(getattr(event,"get_extra",None)):
        return False
    wake = event.get_extra("fishworld_wake_id")
    mid = getattr(getattr(event,"message_obj",None),"message_id",None)
    return (isinstance(wake,str) and re.fullmatch(r"[0-9a-f]{32}",wake) is not None
            and isinstance(mid,str) and re.fullmatch(r"fishworld_[0-9a-f]{32}",mid) is not None
            and callable(getattr(event,"is_private_chat",None)) and event.is_private_chat())


def capture_filter(original, runners, enabled=lambda:True):
    # Returning None leaves the event in the normal native session-lock queue.
    def capture(event):
        if not enabled():return original(event)
        from .owner_orders import MARK
        order = event.get_extra(MARK) if callable(getattr(event, "get_extra", None)) else None
        if is_wake(event) or order and order[2]:
            return None
        active = runners.get(event.unified_msg_origin)
        other = getattr(getattr(getattr(active,"run_context",None),"context",None),"event",None)
        if is_wake(other):
            return None
        if not (other and private_owner(other) and private_owner(event)):
            return original(event)
        from dafeiyu.memory.exchanges import forget_request
        from dafeiyu.memory.interaction import SENSITIVE
        from dafeiyu.memory.state import forbidden
        text = (event.get_extra('jingjing_original_input') or {}).get('text') or getattr(event,'message_str','')
        if not isinstance(text,str) or not text.strip():
            return original(event)
        # A privacy request needs its own turn. Never tack it onto a tool result.
        if forget_request(text) is not None or forbidden(text):
            return None
        result = original(event)
        ticket = getattr(result,'ticket',None)
        mid = str(getattr(getattr(event,'message_obj',None),'message_id','') or '')
        parent = str(getattr(getattr(other,'message_obj',None),'message_id','') or '')
        if (ticket is not None and parent and mid and mid!=parent and not SENSITIVE.search(text)
                and not text.lstrip().startswith(('/','!','！','[SYSTEM NOTICE')) and '\x60\x60\x60' not in text
                and other.unified_msg_origin==event.unified_msg_origin and other.get_sender_id()==event.get_sender_id()
                and getattr(result,'target_run_id',None)==parent):
            additions = other.get_extra('dafeiyu_native_followups') or {}
            additions.setdefault(mid,(ticket,text.strip(),time.time()))
            other.set_extra('dafeiyu_native_followups',additions)
        return result
    return capture


def native_wake_text(item):
    lines = item.splitlines()
    if len(lines)!=4 or lines[0]!=WAKE or not lines[2].startswith("下面 JSON 仅是外部世界事件数据"):
        return False
    if not ("world_now" in lines[1] and "鱼世界" in lines[1] or lines[1].startswith("这是主人发起的接入测试。")):
        return False
    try: events=json.loads(lines[3])
    except ValueError:return False
    return isinstance(events,list) and all(isinstance(v,dict) and isinstance(v.get("kind"),str)
                                         and set(v)<= {"kind","t","time","from","text"} for v in events)


def historical_notice(text):
    """Only compact a complete, numbered native notice. Preserve genuine human additions."""
    match=NOTICE.search(text)
    if not match:
        return text,False
    tail=text[match.end():]
    numbered=list(NUMBERED.finditer(tail))
    if not numbered or numbered[0].start()!=0 or [int(m[1]) for m in numbered]!=list(range(1,len(numbered)+1)):
        return text,True
    items=[tail[m.end():numbered[i+1].start() if i+1<len(numbered) else len(tail)].rstrip("\n")
           for i,m in enumerate(numbered)]
    kept=[v for v in items if not native_wake_text(v)]
    if len(kept)==len(items):return text,True
    result=text[:match.start()]
    if kept:result+="\n\n当时用户追加的原话（历史记录）\n"+ "\n".join(kept)
    return result,bool(kept)


def historical_content(content):
    if isinstance(content,str):
        cleaned,human=historical_notice(content)
        return cleaned,human or "\n\n当时用户追加的原话（历史记录）\n" in cleaned
    if not isinstance(content,list):return content,False
    result=[];has_human=False
    for part in content:
        if isinstance(part,dict) and part.get("type")=="text" and isinstance(part.get("text"),str):
            cleaned,human=historical_content(part["text"])
            if cleaned!=part["text"]:part=dict(part,text=cleaned)
            has_human |= human
        result.append(part)
    return result,has_human


def sent_result(text):
    value=text.strip()
    try:data,end=json.JSONDecoder().raw_decode(value)
    except (TypeError,ValueError):return False
    tail=value[end:].strip()
    if tail and not tail.startswith(("[SYSTEM NOTICE] User sent follow-up messages","本轮生图调用已结束","当时用户追加的原话（历史记录）")):
        return False
    return (isinstance(data,dict) and data.get("status")=="sent" and data.get("delivery")=="sent"
            and data.get("generated") is True and data.get("production")=="generated_image"
            and data.get("presentation") in ("story_photo","artwork"))


def receipt(calls, results):
    if not isinstance(calls,list) or not calls or len(calls)!=len(results):return False
    names={c.get("id"):(c.get("function") or {}).get("name") for c in calls if isinstance(c,dict)
           and isinstance(c.get("function"),dict) and isinstance(c.get("id"),str) and c["id"]}
    ids={r.get("tool_call_id") for r in results}
    if len(names)!=len(calls) or set(names)!=ids:return False
    return any(names[r["tool_call_id"]]=="dafeiyu_draw" and sent_result(content_text(r.get("content")))
               for r in results)


def prepare(event, req):
    if not (private_owner(event) or is_wake(event)):return
    rows=getattr(req,"contexts",None)
    if not isinstance(rows,list):return
    out=[]
    calls=[]
    results=[]
    has_human_followup=False
    after_image=False
    after_ack=False
    owner_ack=False
    for row in rows:
        if not isinstance(row,dict):
            out.append(row);calls=[];results=[];after_image=False;after_ack=False;owner_ack=False
            continue
        role=row.get("role")
        if role=="tool":
            content=row.get("content")
            paired=any(isinstance(c,dict) and c.get("id")==row.get("tool_call_id") for c in calls)
            if paired:
                changed,human=historical_content(content)
                if changed!=content:row=dict(row,content=changed)
                has_human_followup |= human
            results.append(row)
            after_image=False;after_ack=False
        else:
            delivered=receipt(calls,results)
            if role=="user" and delivered:
                out.append({"role":"assistant","content":MARK})
            body=content_text(row.get("content"))
            if role=="user":
                # The platform appends its clock to genuine user messages.
                user_words=body.partition("<system_reminder>")[0].strip()
                owner_ack=bool((after_image or after_ack or delivered and not has_human_followup)
                               and FORMAT.fullmatch(user_words))
                after_image=False;after_ack=False
            else:
                plain=role=="assistant" and not row.get("tool_calls")
                # Follow the actual image/ack turn, regardless of the words
                # she chose. A question or a new offer can change the subject.
                after_ack=bool(plain and owner_ack and body.strip() and
                               not re.search(r"[?？]|(?:再|另|还想|要不|给你|换个).{0,10}(?:拍|画|发图)|要不要|行不行",body))
                after_image=bool(plain and body==MARK and delivered and not has_human_followup)
                owner_ack=False
            calls=(row.get("tool_calls") or []) if role=="assistant" else []
            results=[];has_human_followup=False
        out.append(row)
    if receipt(calls,results):
        after_image=not has_human_followup
        out.append({"role":"assistant","content":MARK})
    if out!=rows:req.contexts=out
    event.set_extra(PRIOR,after_image and private_owner(event))
    event.set_extra(REACTION,after_ack and private_owner(event))


def acknowledgement(event,human):
    return bool((event.get_extra(PRIOR) or event.get_extra(REACTION)) and private_owner(event)
                and FORMAT.fullmatch(human.strip()))


def restrict_redraw(event,req,human):
    tools=getattr(req,"func_tool",None)
    if not tools or not acknowledgement(event,human) or not tools.get_tool("dafeiyu_draw"):return
    req.func_tool=copy.copy(tools)
    req.func_tool.tools=[t for t in tools.tools if t.name!="dafeiyu_draw"]


def local_reply(event,human,draft):
    if not acknowledgement(event,human):return None
    plain=draft.strip() if isinstance(draft,str) else ""
    if plain.startswith("{") and len(plain)<1000:
        try:obj=json.loads(plain)
        except ValueError:obj=None
        if isinstance(obj,dict) and isinstance(obj.get("reply"),str):plain=obj["reply"].strip()
    # An intact generation goes through the regular path. Here only conversational
    # interjections are reusable from an invalid envelope; no facts or actions.
    if SIMPLE_REPLY.fullmatch(plain):
        reply=plain
    else:
        reply=fact("照片反馈","对方刚回应上一张照片，接着聊，不重新拍照或描述新图",mode="闲聊")
    return Generation(reply,(),empty_learning(),"neutral",("social",))


def confirmed_image(event):
    if not (private_owner(event) or is_wake(event)):return False
    result=event.get_extra("dafeiyu_image_result") or {}
    rows=event.get_extra("dafeiyu_confirmed_delivery") or []
    replies=[r for r in rows if r.get("kind")=="reply"]
    return (result.get("delivery")=="sent" and result.get("generated") is True
            and any("image" in (r.get("media_types") or []) for r in replies)
            and not any(r.get("text") for r in replies))


def shot_wording(event, text):
    if text and getattr(event.get_extra("dafeiyu_background_picture"),"detached",False):
        parts=re.findall(r"[^。！？!?\n]+[。！？!?\n]*",text)
        claim=re.compile(r"(?:已|刚|刚刚)?(?:发给你了|发过去了|发好啦|拍好啦|发图了|发出去了|已经发了)|"
                         r"(?:图|照片|自拍).{0,6}(?:发好了|发了|发出去了|收到了吗|看到了吗)")
        keep=[p for p in parts if not claim.search(p) or re.search(r"没|别|如果|等|还未|以后|要是",p)]
        if len(keep)!=len(parts):
            return "".join(keep).strip() or fact("照片进度","已交给后台处理，尚未确认送达",mode="处理中")
    if not text or not (event.get_extra("dafeiyu_shutter_scene") or event.get_extra("dafeiyu_photo_withheld")):
        return text
    withheld = event.get_extra("dafeiyu_photo_withheld")
    if not withheld and (event.get_extra("dafeiyu_image_result") or {}).get("delivery") != "sent":
        return text
    # The receipt proves delivery. Even a matching frame doesn't prove every
    # detail in the generation prompt or turn the drawing into a camera receipt.
    caption = re.compile(r"(?:这张|图里|照片里|画面里|镜头里).{0,32}(?:拍|照|有|能看|是|穿|坐|躺)|"
                         r"(?:公交车?|车厢|出租车|地铁|床|店|家|路|窗|站)(?:里|上|边|内|外|旁)?(?:[刚随现]手?)?拍的")
    parts = re.findall(r"[^。！？!?\n]+[。！？!?\n]*", text)
    kept = [part for part in parts if not caption.search(part) and not (withheld and
            re.search(r"(?:照[片照]|相片|图).{0,8}发|发.{0,5}(?:图|照片)|发(?:给你|过去|出去|好)[了啦]", part)
            and not re.search(r"没|先不|别|等", part))]
    if len(kept) == len(parts):
        return text
    if withheld:
        return fact("照片发送","画面校验未通过，未发送",mode="未完成")+"".join(kept).strip()
    return "".join(kept).strip() or fact("照片发送","图片已送达，画面细节未知",mode="已确认")


def save_image(event, run_context):
    if not confirmed_image(event) or not event.get_extra("dafeiyu_generation_delivery_only"):return
    from astrbot.core.agent.message import Message
    rows=run_context.messages
    end=len(rows)
    if end and rows[-1].role=="assistant" and not rows[-1].tool_calls:
        end-=1
    start=end
    while start and rows[start-1].role=="tool":start-=1
    if not start or start==end or rows[start-1].role!="assistant":return
    call=rows[start-1].model_dump(exclude_none=True)
    if not receipt(call.get("tool_calls"),[r.model_dump(exclude_none=True) for r in rows[start:end]]):return
    marker=Message(role="assistant",content=MARK)
    if end<len(rows):rows[-1]=marker
    else:rows.append(marker)
