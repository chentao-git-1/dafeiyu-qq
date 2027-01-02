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
    from .wire_prefix import record_shadow_tools
    removed=[t for t in tools.tools if t.name=="dafeiyu_draw"]
    record_shadow_tools(req,removed)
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


# Only a self-contained photo request can finish as text after the handoff.
# Retain the original short forms and their existing admission policy.
PHOTO_ONLY = re.compile(
    r"(?:听澜[，, ]*)?(?:麻烦你|请你?|能不能|可以)?(?:给我|让我|我想|想要?)?"
    r"(?:(?:来|发|拍|照)?(?:一?张|个)?(?:你(?:现在|今天|此刻)?的)?"
    r"(?:自拍(?:照)?|生活照|全身照|近照|照片)(?:给我)?(?:看看)?|"
    r"(?:看看|看一下|看一眼)你(?:自己|那边|现在|今天|此刻|在家|在上班|上班|工作)?"
    r"(?:的?(?:样子|模样|穿搭|穿着|照片|自拍))?)"
    r"(?:可以吗|好吗|行吗|嘛|吗|吧|呀|啦|呗|呢|啊)?[。！!？?~～]*"
)
# Only use these additional forms with the full local handoff evidence.
_DIRECT_PHOTO = re.compile(
    r"(?:我?想看(?:一?张)?你的(?:照片|自拍照?)|(?:给我)?(?:来|拍|发)一?张"
    r"(?:你的半身照|你那边的照片|你们的合照))吧?[。！!]?"
)
# One complete request, optionally with one known interjection OR a framing
# instruction for the same view. Never drop an arbitrary clause to find a match.
_TONE = r"[呢嘛哦啊吧呗呀啦哈哇喔噢]{0,2}"
_REACTION = (r"哇?(?:好|挺|还有|还挺|很|真是?|太|也太|可真|实在是|特别|这么|那么|有点|这也太)"
             r"(?:漂亮|好看|可爱|浪漫|美好|温馨|舒服|有爱|幸福|甜蜜|感人|有意思|好玩|温暖|和谐|悠闲|"
             r"舒适|有趣|厉害|享受|惬意|美|好)[了的]?")
_OPENING = (r"(?:(?:听澜|你好|嗨|嗯嗯?|哦哦?|噢|哎呀?|唉|哇哦?|哈哈哈?|嘿嘿|好[的呀嘞]?|行了?|这样子?|"
            r"原来如此|我?(?:知道|明白|懂)了|真不错|没事|可以的?|厉害了|辛苦了|那就好|挺好|那行|"
            r"听起来不错|太棒了|你说得对|确实|是[的嘛啊]?|没错|恭喜|好主意|我也是|是这样|理解了|挺不错的|这么好)"
            r"[呀吧啊哇呢的嘛哈啦呗哦耶了噢嘿诶哟喔]{0,3}|"
            rf"{_REACTION}{_TONE})")
_LOOK = r"(?:(?:给我|让我|我想|想|我)?(?:看看|看一下|看一眼)|我?想看|(?:给我)?展示(?:一下)?)"
_SCENE = (r"(?:你那边|画面|场景|风景|景色|景象|景观|"
          r"(?:[这那](?:一?[个张幅种]|一?幕的|一)?|整个|个|一[个张幅]|"
          r"(?:这里|这边|那里|那边|你那边(?:现在|此刻)?|周围|眼前|现在|此刻|当下|当前|这时|此时|此处|"
          r"周边|身边|附近|外面|里面|边上|身前|在这里|在那边)的?)"
          r"(?:环境|画面|场景|风景|景色|景象|景观|样子|模样|现场))")
# A group alone can also be a request for live information. Require a view or shot.
_GROUP = r"(?:你们(?:俩|两个|两人)?|你俩)"
_PERSON = (r"(?:你(?:现在|今天|此刻|在上班|上班|工作|(?:现在|此刻)?在(?:家里?|客厅|厨房|店里))的(?:样子|模样)"
           rf"|{_GROUP}(?:现在|今天|这会儿|此刻)?的(?:样子|模样|长相|样貌)"
           r"|(?:你(?:现在|今天|此刻)?|现在|今天)的(?:穿搭|穿着))")
_PORTRAIT = r"(?:照片|自拍照?|生活照|单人照|半身照|全身照|近照|侧脸照|正脸照)"
_TOGETHER = r"(?:(?:全身)?(?:合照|合影|双人照)|同框照)"
_YOUR = r"你(?:自己|现在|今天|此刻)?的"
_PHOTO_OF = rf"(?:{_YOUR}{_PORTRAIT}|{_GROUP}的(?:{_TOGETHER}|照片))"
_SUBJECT = rf"(?:{_PHOTO_OF}|{_PORTRAIT}|{_TOGETHER}|(?:{_YOUR})?(?:侧颜|背影))"
_RETAKE = rf"(?:(?:再拍|重拍|重新拍)一?张|再来一张)(?:{_SUBJECT})?"
_SHOT = (rf"(?:给我)?(?:(?:拍|来|发)一?张{_SUBJECT}|{_RETAKE}|随手拍一?张(?:{_SUBJECT})?"
         rf"|拍{_GROUP}(?:的合照|的合影|同框)|{_GROUP}(?:合个影|(?:拍|来)一?张{_TOGETHER})"
         r"|拍一张|拍个照|拍一?张照|拍一?张(?:你的)?(?:侧脸|正脸|脸部特写)"
         r"|只拍(?:风景|眼前的景色)|拍一?张(?:你那边的|窗外的|眼前的)?(?:风景|夜景|夕阳|街景)(?:照|的照片)?)")
_FRAME = r"(?:不露脸|(?:要|用)?(?:近景|中景|远景|特写|横版|竖版))"
# These conversational leads are valid only before a single explicit camera action.
_CAMERA = (rf"(?:(?:好的|那(?:你就?|就|么|好)?|现在|那?{_GROUP}|可以|请你?|给我|帮我|这个角度|你自己)(?:[，,] ?)?)?"
           rf"(?:再|一起)?(?:拍(?:一?张(?:{_TOGETHER}|照片?)?|个照|一个|一下)|合个影|自拍一张)"
           r"(?:(?:给我)?看看)?")
_SINGLE_VIEW = re.compile(
    rf"(?:(?:{_OPENING}[，,] ?)?(?:{_LOOK}(?:{_SCENE}|{_PERSON}|(?:一?张)?{_PHOTO_OF}|{_GROUP}同框)"
    rf"|(?:给我)?来一?个画面|{_SHOT})"
    rf"|{_CAMERA}"
    rf"|换个(?:角度|机位|视角)(?:[，,] ?)?{_RETAKE}|(?:再拍|重拍|重新拍)一张[，,] ?只拍你自己"
    r"|(?:对镜|背对镜头|从头到脚|笑着|眨个眼|比个耶)(?:[，,] ?)?拍(?:一张|(?:一?张)?(?:自拍照?|照片?|全身照|半身照))"
    rf"|{_LOOK}{_SCENE}[，,] ?(?:{_FRAME}|只看风景|只看景色|只露手|空镜|第一视角)"
    rf"|{_LOOK}{_PERSON}[，,] ?(?:{_FRAME}|(?:只看|想看|要看|只要|要)?(?:你的)?(?:全身|上?半身|侧脸|正脸|背影)"
    r"|只露上半身|(?:全身|半身)入镜|按你(?:现在|今天|此刻)的穿搭|拍一?张(?:全身照|半身照))"
    rf"|{_SHOT}[，,] ?{_FRAME}){_TONE}[。！!~～]?"
)


def standalone_photo_request(human) -> bool:
    """Classify the complete utterance only. Admission still requires a live handoff."""
    if not isinstance(human, str):
        return False
    text = human.strip()
    return bool(PHOTO_ONLY.fullmatch(text) or _DIRECT_PHOTO.fullmatch(text) or _SINGLE_VIEW.fullmatch(text))


# Fail closed if the native render receipt or either completion hook changes.
_PENDING_RECEIPT = json.dumps(dict(status="rendering", delivery="pending", generated=False,
    note="后台生成中，图片还没有发送。现在可以自然回应本次聊天，完成后单独核对并发图。无需等待或重复调用。"), ensure_ascii=False)
_HANDOFF_NOTE = "这轮已交给后台处理，只有独立照片回执能证明送达。现在直接接话，不要等待或重复画。"
_SPOKEN_NOTE = "本轮已经向当前聊天发送的过渡语（仅证明说过，工具成败另看返回，结尾不用重复）："


def _complete_handoff(event, raw, content):
    """Match the recorded draw result and only the opening projected for this turn."""
    rows = event.get_extra('dafeiyu_interim_receipts', [])
    if not isinstance(rows, list) or any(not isinstance(t, str) or not t.strip() for t in rows):
        return False
    notes = [_SPOKEN_NOTE + json.dumps(rows, ensure_ascii=False)] if rows else []
    joined = raw + '\n\n' + _HANDOFF_NOTE
    if isinstance(content, str):
        # The native runner snapshots the JSON before on_tool_end adds the note.
        # Adapters that snapshot afterwards include it. Both must match in full.
        return content in ('\n'.join([raw, *notes]), '\n'.join([joined, *notes]))
    if not isinstance(content, list) or not all(
            isinstance(part, dict) and set(part) == {'type', 'text'} and part['type'] == 'text'
            and isinstance(part['text'], str) for part in content):
        return False
    return [part['text'] for part in content] in ([raw, _HANDOFF_NOTE, *notes], [joined, *notes])


def _current_handoff(request, event, job, human):
    # job.live() already checked the owner, authorization, message identity,
    # active plugin, epoch and cancellation. Never call current_epoch() here:
    # the SDK hook is synchronous and must not touch storage.
    if (event.get_extra('dafeiyu_generation_contract') is not True
            or event.get_extra('dafeiyu_background_picture') is not job or job.plugin.pending is not job
            or job.admitted is not True or job.detached is not True or job.cancelled is not False
            or type(job.work_epoch) is not int or type(job.epoch) is not int
            or type(event.get_extra('dafeiyu_context_epoch')) is not int or job.epoch != event.get_extra('dafeiyu_context_epoch')
            or not job.ready.done() or job.ready.cancelled() or job.ready.result() is not True
            or request.func_tool.get_tool('dafeiyu_draw') is not None
            or event.message_str.strip() != human.strip() or event.is_stopped()
            or event.get_extra('agent_stop_requested') or event.get_extra('dafeiyu_picture_stop')
            or event.get_extra('dafeiyu_image_result') or event.get_extra('dafeiyu_photo_withheld')
            or event.get_extra('dafeiyu_privacy_action') not in (None, 'none')
            or event.get_extra('dafeiyu_resuming_private_chat') or event.get_extra('dafeiyu_reference_attachments')
            or getattr(request, '_dafeiyu_interrupted_followups', None)):
        return False
    delivery = event.get_extra('dafeiyu_reply_delivery', {})
    flow = event.get_extra('dafeiyu_world_activity', {})
    if (delivery.get('expired') or ('deadline' in delivery and not time.monotonic() < delivery['deadline'])
            or flow.get('cancelled') or flow.get('resume') or flow.get('intent') == 'change'
            or (flow.get('offer') or {}).get('change')):
        return False
    source = event.get_extra('jingjing_original_input')
    if source is not None and (source.get('text') != human.strip() or source.get('image') or source.get('directed')):
        return False
    ticket = event.get_extra('dafeiyu_incoming_ticket')
    key = event.get_extra('dafeiyu_flow_key')
    if ticket is not None or key:
        runtime = job.plugin.context.get_registered_star('dafeiyu_runtime')
        if not runtime.activated or (key and not runtime.star_cls.flow.fresh(key, event.get_extra('dafeiyu_flow_epoch'))):
            return False
    if ticket is not None:
        inbox = runtime.star_cls.inbox
        mid = str(event.message_obj.message_id)
        if (inbox.closed or ticket != (mid,) or mid not in inbox.live or mid in inbox.withdrawn
                or inbox.captures.get(mid)):
            return False
    return True


def pending_photo_reply(request, human, content):
    """Require a live, local reservation as well as the tool's actual receipt."""
    return _photo_handoff(request, human, content, cache=False)


def cacheable_photo_handoff(request, human, content):
    """Only for SDK description reuse. Never authorizes drawing or proves delivery."""
    return _photo_handoff(request, human, content, cache=True)


def cacheable_draw_receipt(request, human, content=None):
    """Strict admission for non-standalone background draw receipt schema reuse.

    Never disables remaining live tools and never restores dafeiyu_draw to req.func_tool.
    """
    try:
        return _check_handoff(request, human, content, cache=True, require_standalone=False)
    except Exception:
        return False


def _photo_handoff(request, human, content, *, cache):
    try:
        return _check_handoff(request, human, content, cache=cache)
    except Exception:
        # An unavailable tool registry, job or runtime is not proof of admission.
        return False


def _check_handoff(request, human, content, *, cache, require_standalone=True):
    event = getattr(request, '_dafeiyu_progress_event', None)
    if (not event or not private_owner(event)
            or (require_standalone and not standalone_photo_request(human))
            or event.get_extra('dafeiyu_native_followups')
            or event.get_extra('dafeiyu_native_request') is not request
            or event.get_extra('dafeiyu_draw_request') is not request
            or event.get_extra('dafeiyu_draw_tool_called') is not True
            or not event.get_extra('dafeiyu_generation_contract')):
        return False
    job = event.get_extra('dafeiyu_background_picture')
    raw = event.get_extra('dafeiyu_draw_outcome')
    if (getattr(job, 'event', None) is not event or not getattr(job, 'admitted', False)
            or not getattr(job, 'detached', False) or getattr(job, 'state', None) != 'rendering'
            or getattr(job, 'mid', '') or not isinstance(raw, str) or not raw
            or (content is not None and not content_text(content).lstrip().startswith(raw))):
        return False
    try:
        status = json.loads(raw)
    except ValueError:
        return False
    if (not isinstance(status, dict) or status.get('status') != 'rendering'
            or status.get('delivery') != 'pending' or status.get('generated') is not False
            or not callable(getattr(job, 'live', None)) or job.live() is not True):
        return False
    if not cache and require_standalone and PHOTO_ONLY.fullmatch(human.strip()):
        return True
    receipt_ok = True if content is None else _complete_handoff(event, raw, content)
    return raw == _PENDING_RECEIPT and receipt_ok and _current_handoff(request, event, job, human)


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
